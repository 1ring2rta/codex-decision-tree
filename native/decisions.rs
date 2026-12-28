//! Optional local projection of the already-normalized model request.
//! This adapter never mutates the session history, rollout or goal.
use std::collections::HashMap;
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
use sha1::Digest;
use sha1::Sha1;
use tokio::io::AsyncReadExt;
use tokio::io::AsyncWriteExt;
use tokio::net::UnixStream;

const MAX_ASSISTANT_TURNS: usize = 4096;

#[derive(Deserialize, Default)]
#[serde(default)]
struct Projection {
    protocol: u32,
    context: Value,
    omit: HashSet<String>,
    recalled: Vec<(String, String)>,
    reply_nodes: HashMap<String, Vec<String>>,
    replace_portable: Vec<usize>,
}

fn retained(entry: &ResponseItemEnvelope) -> bool {
    entry.is_always_retained()
        || entry.has_explicit_retention_pin()
        || entry.metadata.as_ref().is_some_and(|m| m.compaction_output)
}

fn assistant(entry: &ResponseItemEnvelope) -> bool {
    matches!(&entry.item, ResponseItem::Message { role, .. } if role == "assistant")
}

fn current_start(items: &[ResponseItemEnvelope], current: &str) -> usize {
    items
        .iter()
        .position(|e| e.item.turn_id() == Some(current))
        .unwrap_or(items.len())
}

// Codex can save both portable selections and temporary review data as
// named additional context. Only an exact delivery receipt can retire one.
fn snapshot_tag(entry: &ResponseItemEnvelope, current: &str) -> Option<String> {
    let ResponseItem::FunctionCallOutput {
        call_id: None,
        name: Some(name),
        namespace: Some(namespace),
        output,
        ..
    } = &entry.item
    else {
        return None;
    };
    if !matches!(
        name.as_str(),
        "decision_context" | "decision_event" | "decision_continuity"
    ) || namespace != "agent"
        || retained(entry)
        || !entry
            .metadata
            .as_ref()
            .is_some_and(|m| m.additional_context_tool_output)
    {
        return None;
    }
    let turn = entry.item.turn_id().filter(|id| *id != current)?;
    let text = output.text_content()?;
    // Match the exact serialized bytes and turn without retaining the text.
    let mut key = Sha1::new();
    key.update(turn.as_bytes());
    key.update([0]);
    // The original portable receipt format predates action snapshots.
    if name != "decision_context" {
        key.update(name.as_bytes());
        key.update([0]);
    }
    key.update(text.as_bytes());
    Some(format!("{:x}", key.finalize()))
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
    // Only ask about candidates in this window. Positions in the response
    // index these candidates, never arbitrary items in the transcript.
    let (positions, portable): (Vec<_>, Vec<_>) = items
        .iter()
        .enumerate()
        .rev()
        .filter_map(|(i, entry)| snapshot_tag(entry, current).map(|tag| (i, tag)))
        .take(4096)
        .unzip();
    // The adapter can label a suffix of the assistant messages that precede
    // the current turn. A protected or unowned message still occupies a slot.
    // Match the local reply index. Applying a shorter display limit here
    // would lose a quiet branch behind messages the adapter will omit.
    let boundary = current_start(&items, current);
    let assistant_turns: Vec<_> = items[..boundary]
        .iter()
        .rev()
        .filter(|entry| assistant(entry))
        .take(MAX_ASSISTANT_TURNS)
        .map(|entry| {
            if retained(entry) {
                None
            } else {
                entry.item.turn_id()
            }
        })
        .collect();
    // Only a complete window can narrow the omit list. An earlier answer
    // interleaved with this turn would otherwise sit outside the prefix.
    let assistant_turns_complete = assistant_turns.len() < MAX_ASSISTANT_TURNS
        && !items[boundary..].iter().any(|entry| {
            assistant(entry)
                && entry.item.turn_id().is_some_and(|id| id != current)
                && !retained(entry)
        });
    let Some(mut plan) = request(json!({
        "protocol": 1, "thread": thread, "turn": current, "window": window, "epoch": epoch,
        "portable": portable, "assistant_turns": assistant_turns,
        "assistant_turns_complete": assistant_turns_complete,
    }))
    .await
    else {
        return items;
    };
    if plan.protocol != 1 || !plan.context.is_object() {
        return items;
    }

    // Keep tool calls and results, instructions, user input and pinned history.
    let replaced: HashSet<usize> = plan
        .replace_portable
        .iter()
        .filter_map(|i| positions.get(*i).copied())
        .collect();
    let mut present = HashSet::new();
    let mut indices = 0..;
    items.retain(|entry| {
        if indices.next().is_some_and(|i| replaced.contains(&i)) {
            return false;
        }
        let Some(id) = entry.item.turn_id() else {
            return true;
        };
        if !assistant(entry) {
            return true;
        }
        if id != current && plan.omit.contains(id) && !retained(entry) {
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
        if plan.reply_nodes.is_empty() {
            // An older adapter only knows the original protocol-1 pairs.
            plan.context["prior_replies"] = json!(plan.recalled);
        } else {
            let replies: Vec<_> = plan
                .recalled
                .iter()
                .filter_map(|(id, text)| {
                    let nodes = plan.reply_nodes.get(id)?;
                    Some(json!({"turn": id, "nodes": nodes, "text": text}))
                })
                .collect();
            if !replies.is_empty() {
                plan.context["prior_replies"] = Value::Array(replies);
            }
        }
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
    let index = current_start(&items, current);
    items.insert(index, ResponseItemEnvelope::new(item));
    items
}
