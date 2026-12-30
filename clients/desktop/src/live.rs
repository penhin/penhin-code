// Typed requests for the retained workspace host. Ordinary chat messages
// share their existing wire contract, including all unknown-field checks.
use super::{Decision, Outcome, Request};
use serde::{Deserialize, Deserializer, Serialize};

#[derive(Deserialize, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum Mode {
    Solo,
    Coordinator,
}

#[derive(Serialize)]
#[serde(transparent)]
pub struct Chat(Box<Request>);

impl<'de> Deserialize<'de> for Chat {
    fn deserialize<D: Deserializer<'de>>(data: D) -> Result<Self, D::Error> {
        let action = Request::deserialize(data)?;
        match action {
            Request::Run { .. }
            | Request::Reply { .. }
            | Request::Continue { .. }
            | Request::Read { .. }
            | Request::Plan { .. }
            | Request::Rename { .. }
            | Request::Compact { .. }
            | Request::Resolve { .. } => Ok(Self(Box::new(action))),
            _ => Err(serde::de::Error::custom("Expected a conversation action")),
        }
    }
}

#[derive(Deserialize, Serialize)]
#[serde(tag = "op", rename_all = "snake_case", deny_unknown_fields)]
pub enum LiveCommand {
    Open {},
    Withdraw {
        session: String,
        expected_revision: u64,
        text: String,
    },
    Capability {
        mode: Mode,
        session: String,
        action: CapabilityAction,
        #[serde(skip_serializing_if = "Option::is_none")]
        name: Option<String>,
    },
    Plugin {
        mode: Mode,
        session: String,
        text: String,
        registration: String,
        draft: String,
        #[serde(skip_serializing_if = "Option::is_none")]
        record: Option<bool>,
    },
    Editor {
        session: String,
        mode: Mode,
        expected_revision: u64,
        follow_up: bool,
        reminders: bool,
        language: String,
        provider: String,
        model: String,
        #[serde(skip_serializing_if = "Option::is_none")]
        thinking: Option<String>,
    },
    Local(LocalAction),
    Solo {},
    Team {},
    Chat {
        mode: Mode,
        action: Chat,
        #[serde(skip_serializing_if = "Option::is_none")]
        for_session: Option<bool>,
    },
    Report {
        session: String,
        provider: String,
        model: String,
        #[serde(skip_serializing_if = "Option::is_none")]
        thinking: Option<String>,
    },
    Member {
        session: String,
        member: String,
    },
    ReplyMember {
        session: String,
        member: String,
        request: String,
        #[serde(skip_serializing_if = "Option::is_none")]
        decision: Option<Decision>,
        #[serde(skip_serializing_if = "Option::is_none")]
        text: Option<String>,
        #[serde(skip_serializing_if = "Option::is_none")]
        feedback: Option<String>,
        #[serde(skip_serializing_if = "Option::is_none")]
        for_session: Option<bool>,
        provider: String,
        model: String,
        #[serde(skip_serializing_if = "Option::is_none")]
        thinking: Option<String>,
    },
    PauseMember {
        #[serde(skip_serializing_if = "Option::is_none")]
        expected_revision: Option<u64>,
        session: String,
        member: String,
    },
    ResumeMember {
        #[serde(skip_serializing_if = "Option::is_none")]
        expected_revision: Option<u64>,
        session: String,
        member: String,
        provider: String,
        model: String,
        #[serde(skip_serializing_if = "Option::is_none")]
        thinking: Option<String>,
    },
    ResolveMember {
        session: String,
        member: String,
        expected_revision: u64,
        call: String,
        outcome: Outcome,
        text: String,
    },
    Decide {
        session: String,
        key: String,
        accept: bool,
    },
}

#[derive(Deserialize, Serialize)]
#[serde(untagged, deny_unknown_fields)]
pub enum LocalAction {
    Preview {
        session: String,
        mode: Mode,
        text: String,
        language: String,
    },
    Confirm {
        token: String,
    },
}

#[derive(Deserialize, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum CapabilityAction {
    List,
    Enable,
    Disable,
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::Value;

    #[test]
    fn live_operations_share_chat_validation_and_reject_unrelated_calls() {
        let cases: Value = serde_json::from_str(include_str!("../tests/live.json")).unwrap();
        for command in cases["valid"].as_array().unwrap() {
            let parsed: LiveCommand = serde_json::from_value(command.clone()).unwrap();
            assert_eq!(serde_json::to_value(parsed).unwrap(), *command);
        }
        for command in cases["invalid"].as_array().unwrap() {
            assert!(serde_json::from_value::<LiveCommand>(command.clone()).is_err());
        }
    }
}
