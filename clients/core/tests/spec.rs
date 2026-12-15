//! The Rust protocol against protocol/openskydive-protocol.v1.json: the same
//! events in each direction, client payloads with only spec keys and every
//! required key, and every brain example parses.

use std::collections::BTreeSet;
use std::path::PathBuf;

use openskydive_client_core::media::HEADER_BYTES;
use openskydive_client_core::privacy::{AxNode, CaptureScope, TargetBinding, element_table};
use openskydive_client_core::protocol::*;
use serde_json::{Value, json};

fn spec() -> Value {
    let mut dir = PathBuf::from(env!("CARGO_MANIFEST_DIR"));
    loop {
        let p = dir.join("protocol/openskydive-protocol.v1.json");
        if p.is_file() {
            return serde_json::from_str(&std::fs::read_to_string(p).unwrap()).unwrap();
        }
        assert!(dir.pop(), "protocol/openskydive-protocol.v1.json not found");
    }
}

fn events(spec: &Value, direction: &str) -> BTreeSet<String> {
    spec["$defs"]
        .as_object()
        .unwrap()
        .values()
        .filter(|d| d["x-direction"] == direction)
        .flat_map(|d| d["x-events"].as_array().cloned().unwrap_or_default())
        .map(|e| e.as_str().unwrap().to_string())
        .collect()
}

fn keys_fit(spec: &Value, def: &str, payload: &impl serde::Serialize) {
    let v = serde_json::to_value(payload).unwrap();
    let schema = &spec["$defs"][def];
    let props: BTreeSet<&str> = schema["properties"]
        .as_object()
        .unwrap()
        .keys()
        .map(String::as_str)
        .collect();
    let keys: BTreeSet<&str> = v.as_object().unwrap().keys().map(String::as_str).collect();
    assert!(
        keys.is_subset(&props),
        "{def}: {:?} not in the spec",
        keys.difference(&props).collect::<Vec<_>>()
    );
    for r in schema["required"].as_array().into_iter().flatten() {
        assert!(keys.contains(r.as_str().unwrap()), "{def}: missing required {r}");
    }
}

#[test]
fn same_events_media_header_and_modes() {
    let s = spec();
    let c2b: BTreeSet<String> = CLIENT_TO_BRAIN.iter().map(|e| e.to_string()).collect();
    let b2c: BTreeSet<String> = BRAIN_TO_CLIENT.iter().map(|e| e.to_string()).collect();
    assert_eq!(c2b, events(&s, "client-to-brain"));
    assert_eq!(b2c, events(&s, "brain-to-client"));
    assert_eq!(s["x-media"]["header_bytes"], json!(HEADER_BYTES));
    assert_eq!(s["x-default-mode"], json!(Mode::default().as_str()));
    // Every mode of the spec, guide included (the client refuses to act in guide).
    let modes: Vec<String> = [Mode::DryRun, Mode::Background, Mode::Drive, Mode::Guide]
        .iter()
        .map(|m| m.as_str().into())
        .collect();
    assert_eq!(s["x-modes"], json!(modes));
    assert_eq!(s["x-endpoint"]["default_url"], json!(DEFAULT_BRAIN_URL));
    for cap in CAPABILITIES {
        assert!(s["x-capabilities"].as_array().unwrap().contains(&json!(cap)));
    }
}

#[test]
fn client_payloads_fit_the_spec() {
    let s = spec();
    let display = DisplayInfo {
        id: 1,
        width_pt: 1280.0,
        height_pt: 800.0,
        scale: 1.0,
        origin: [0.0, 0.0],
    };
    keys_fit(&s, "Display", &display);
    keys_fit(
        &s,
        "SessionCreate",
        &SessionCreate {
            client: "openskydive-windows/0.1".into(),
            displays: vec![display],
            modes: vec![Mode::DryRun, Mode::Background],
            mode: Mode::Background,
            input_backend: "uia".into(),
            target_app: Some("FixtureApp".into()),
            capabilities: CAPABILITIES.iter().map(|c| c.to_string()).collect(),
            drive_consent: None,
            platform: Some("windows".into()),
        },
    );
    let platforms: Vec<&str> = s["$defs"]["SessionCreate"]["properties"]["platform"]["enum"]
        .as_array()
        .unwrap()
        .iter()
        .map(|p| p.as_str().unwrap())
        .collect();
    assert_eq!(platforms, PLATFORMS);
    keys_fit(
        &s,
        "FrameMeta",
        &FrameMeta {
            seq: 1,
            width: 2,
            height: 3,
            display: 1,
            scale: 1.0,
            changed_rect: Some(vec![]),
            region: Some([0.0; 4]),
            windows: Some(1),
        },
    );
    keys_fit(&s, "CommandResults", &CommandResults { results: vec![] });
    keys_fit(
        &s,
        "CommandResult",
        &CommandResult {
            cmd_id: "c".into(),
            ok: false,
            at: 1.0,
            error: Some("stale_target".into()),
            observed: Some(json!({})),
        },
    );
    keys_fit(
        &s,
        "InputNack",
        &InputNack {
            scope: NackScope::Escape,
            cmd_ids: vec![],
            released: vec![],
        },
    );
    keys_fit(
        &s,
        "ConfirmReply",
        &ConfirmReply {
            confirm_id: "c".into(),
            approved: false,
        },
    );
    keys_fit(
        &s,
        "ClientState",
        &ClientState {
            held: vec![],
            frontmost_app: None,
            pointer: Point { x: 1.0, y: 2.0 },
            drive_consent: Some(false),
        },
    );
    let me = TargetBinding { pid: 1, start_time: 2 };
    let node = AxNode {
        role: "button".into(),
        title: Some("Go".into()),
        enabled: false,
        owner: Some(me),
        rect: [1, 1, 4, 4],
        ..Default::default()
    };
    let (els, _) = element_table(&[node], me, [10, 10]);
    keys_fit(&s, "AXElement", &els[0]);
    keys_fit(
        &s,
        "AXElements",
        &AxElements {
            table: "t1".into(),
            frame_seq: 1,
            frame: [10, 10],
            elements: Some(els.clone()),
            truncated: Some(true),
            unchanged: None,
        },
    );
    keys_fit(
        &s,
        "AXResult",
        &AxResult {
            query_id: "q".into(),
            app: None,
            elements: els,
            frame: Some([10, 10]),
        },
    );
    assert_eq!(serde_json::to_value(NackScope::UserInput).unwrap(), json!("user-input"));
    let _ = CaptureScope::FullScreen { display: 1 };
}

#[test]
fn every_brain_example_parses() {
    let s = spec();
    let mut parsed = 0;
    for (name, def) in s["$defs"].as_object().unwrap() {
        if def["x-direction"] != "brain-to-client" {
            continue;
        }
        for kind in def["x-events"].as_array().into_iter().flatten() {
            for example in def["examples"].as_array().into_iter().flatten() {
                let env = json!({"type": kind, "id": "e", "session": "s", "ts": 1.0, "data": example});
                BrainEvent::parse(&env.to_string()).unwrap_or_else(|e| panic!("{name} {kind}: {e}"));
                parsed += 1;
            }
        }
    }
    assert!(parsed >= 15);
}
