//! Optional local projection of the already-normalized model request.
//! This adapter never mutates the session history, rollout or goal.
use std::collections::HashSet;
use std::time::Duration;

use codex_context_fragments::AnnotatedContent;
use codex_context_fragments::RenderedFragment;
use codex_history::ResponseItemEnvelope;
use codex_protocol::ThreadId;
use codex_protocol::models::ContentItemKind;
use codex_protocol::models::ContentItemMetadata;
use codex_protocol::models::ResponseItem;
use serde::Deserialize;
use serde_json::Value;
use serde_json::json;
use tokio::io::AsyncReadExt;
use tokio::io::AsyncWriteExt;
use tokio::net::UnixStream;

#[derive(Deserialize, Default)]
#[serde(default)]
struct Projection {
    protocol: u32,
    context: Value,
    omit: HashSet<String>,
    recalled: Vec<(String, String)>,
}

async fn request(data: Value) -> Option<Projection> {
    let path = std::env::var_os("CODEX_DECISIONS_SOCKET")?;
    // An unavailable adapter must never strand a running turn.
    tokio::time::timeout(Duration::from_millis(350), async {
        let mut socket = UnixStream::connect(path).await.ok()?;
        let mut bytes = serde_json::to_vec(&data).ok()?;
        bytes.push(b'\n');
        socket.write_all(&bytes).await.ok()?;
        let mut result = Vec::new();
        socket
            .take(512 * 1024)
            .read_to_end(&mut result)
            .await
            .ok()?;
        serde_json::from_slice(&result).ok()
    })
    .await
    .ok()?
}

pub(super) async fn project(
    thread: ThreadId,
    current: &str,
    window: Option<i64>,
    epoch: u64,
    mut items: Vec<ResponseItemEnvelope>,
) -> Vec<ResponseItemEnvelope> {
    let Some(mut plan) = request(json!({
        "protocol": 1, "thread": thread, "turn": current, "window": window, "epoch": epoch
    }))
    .await
    else {
        return items;
    };
    if plan.protocol != 1 || !plan.context.is_object() {
        return items;
    }

    // Only ordinary assistant messages with a known owner can leave this view.
    // Keep tool calls and results, instructions, user input and pinned history.
    let mut present = HashSet::new();
    items.retain(|entry| {
        let Some(id) = entry.item.turn_id() else {
            return true;
        };
        if !matches!(&entry.item, ResponseItem::Message { role, .. } if role == "assistant") {
            return true;
        }
        if id != current
            && plan.omit.contains(id)
            && !entry.is_always_retained()
            && !entry.has_explicit_retention_pin()
            && !entry.metadata.as_ref().is_some_and(|m| m.compaction_output)
        {
            return false;
        }
        if !plan.recalled.is_empty() {
            present.insert(id.to_owned());
        }
        true
    });
    plan.recalled
        .retain(|(id, _)| !present.contains(id) && id != current);
    if !plan.recalled.is_empty() {
        plan.context["prior_replies"] = json!(plan.recalled);
    }
    // Use the native untrusted additional-context representation. Never
    // interpolate a decision or a note into an instruction or user draft.
    let data = plan
        .context
        .to_string()
        .replace('<', "\\u003c")
        .replace('>', "\\u003e");
    let content = AnnotatedContent::text(
        format!("<external_decision_context>{data}</external_decision_context>"),
        ContentItemKind("additional_content.decision_context".to_owned()),
        ContentItemMetadata::harness(),
    );
    let item: ResponseItem = RenderedFragment::new("user", content).into();
    let index = items
        .iter()
        .position(|e| e.item.turn_id() == Some(current))
        .unwrap_or(items.len());
    items.insert(index, ResponseItemEnvelope::new(item));
    items
}
