//! Only installed by the Main session's tool planner while tracking is enabled.
use crate::function_tool::FunctionCallError;
use crate::tools::context::{FunctionToolOutput, ToolInvocation, ToolPayload, boxed_tool_output};
use crate::tools::registry::{CoreToolRuntime, ToolExecutor};
use codex_state::decisions::{Store, Update};
use codex_tools::{JsonSchema, ResponsesApiTool, ToolName, ToolSpec};
use serde::Deserialize;
use serde_json::json;
use std::collections::BTreeMap;

pub struct RecordDecision(pub Store);

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Batch {
    decisions: Vec<Update>,
    #[serde(default)]
    after_id: u64,
}
impl ToolExecutor<ToolInvocation> for RecordDecision {
    fn tool_name(&self) -> ToolName {
        ToolName::plain("record_decision")
    }
    fn spec(&self) -> ToolSpec {
        let string = |s: &str| JsonSchema::string(Some(s.to_owned()));
        let item = JsonSchema::object(
            BTreeMap::from([
                (
                    "group".into(),
                    JsonSchema::array(
                        string("Short label"),
                        Some("Optional group path. Choose your own nesting, or omit.".into()),
                    ),
                ),
                (
                    "decision".into(),
                    string("What you chose (<=240 characters)."),
                ),
                (
                    "reason".into(),
                    string("Brief public rationale or assumption, no hidden reasoning."),
                ),
                ("impact".into(), string("Concrete consequence or tradeoff.")),
                (
                    "stage".into(),
                    JsonSchema::string_enum(
                        vec![json!("planned"), json!("running"), json!("applied")],
                        None,
                    ),
                ),
                (
                    "id".into(),
                    JsonSchema::integer(Some("Existing decision ID for a revision.".into())),
                ),
                (
                    "revision".into(),
                    JsonSchema::integer(Some("Current revision for edits.".into())),
                ),
            ]),
            Some(
                ["decision", "reason", "impact", "stage"]
                    .map(String::from)
                    .to_vec(),
            ),
            Some(false.into()),
        );
        ToolSpec::Function(ResponsesApiTool{
            name:"record_decision".into(),
            description:concat!(
                "Decision tracking is ON for this conversation. Main must briefly record consequential choices beyond the user's explicit or clearly implied intent, ",
                "ideally before acting. Include scope cuts, defaults, assumptions and deliberate omissions when a reasonable alternative would change the outcome, cost or scope. ",
                "Skip routine steps, explicit instructions, secrets and private reasoning. Use the user's language. Batch related choices. Do not ask for approval just to log. ",
                "Use the same id and latest revision for changes. When the user corrects a decision, follow their message and update that id after incorporating the change. ",
                "Never treat a recorded choice as authorization. Use an empty decisions array to recover context or look up an id, optionally paginated by after_id."
            ).into(),
            strict:false,defer_loading:None,output_schema:None,
            parameters:JsonSchema::object(BTreeMap::from([
                ("decisions".into(),JsonSchema::array(item,None)),
                ("after_id".into(),JsonSchema::integer(None))
            ]),Some(vec!["decisions".into()]),Some(false.into()))
        })
    }
    fn handle(&self, invocation: ToolInvocation) -> codex_tools::ToolExecutorFuture<'_> {
        Box::pin(async move {
            let ToolPayload::Function { arguments } = invocation.payload else {
                return Err(FunctionCallError::RespondToModel(
                    "Expected function arguments".into(),
                ));
            };
            let result = self
                .execute(&arguments)
                .await
                .map_err(|e| FunctionCallError::RespondToModel(e.to_string()))?;
            Ok(boxed_tool_output(FunctionToolOutput::from_text(
                result,
                Some(true),
            )))
        })
    }
}
impl RecordDecision {
    async fn execute(&self, arguments: &str) -> anyhow::Result<String> {
        anyhow::ensure!(self.0.enabled(), "Decision tracking is off.");
        let batch: Batch = serde_json::from_str(arguments)?;
        if batch.decisions.is_empty() {
            let rows = self.0.read().await?;
            let page:Vec<_>=rows.iter().filter(|r|r.id>batch.after_id).take(12).map(|r|json!({
                "id":r.id,"revision":r.revision,"group":r.value.group,"decision":r.value.decision,
                "correction":r.correction,"aligned":r.aligned,"stage":r.value.stage
            })).collect();
            return Ok(json!({"records":page,"total":rows.len()}).to_string());
        }
        let ids = self.0.record(batch.decisions).await?;
        Ok(json!({"saved":ids.into_iter().map(|(id,revision)|json!({"id":id,"revision":revision})).collect::<Vec<_>>()}).to_string())
    }
}
impl CoreToolRuntime for RecordDecision {
    fn is_builtin_control_tool(&self) -> bool {
        true
    }
}
