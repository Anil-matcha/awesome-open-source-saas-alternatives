//! The Windows client against the real Python brain (fake model, fake OS
//! backends, any OS): session.create says platform windows, so the brain
//! plans ctrl, never cmd (the Windows key). Dry-run: nothing is posted.
//!
//! Runs when OPENSKYDIVE_PYTHON points at a Python with the brain installed
//! (`make test-clients` sets it); skipped otherwise.

use std::io::{BufRead, BufReader};
use std::path::PathBuf;
use std::process::{Child, Command, Stdio};
use std::time::{Duration, Instant};

use openskydive_client_core::fakes;
use openskydive_client_core::protocol::BrainEvent;
use openskydive_client_core::transport::WsTransport;
use openskydive_client_core::{Client, ClientConfig};

struct Brain(Child);

impl Drop for Brain {
    fn drop(&mut self) {
        drop(self.0.stdin.take());
        let _ = self.0.kill();
        let _ = self.0.wait();
    }
}

fn brain() -> Option<(Brain, String)> {
    let Ok(python) = std::env::var("OPENSKYDIVE_PYTHON") else {
        eprintln!("skipped: set OPENSKYDIVE_PYTHON to a Python with the brain installed");
        return None;
    };
    let root = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("..").join("..");
    let data = root.join(".scratch").join("fake-brain-platform");
    std::fs::create_dir_all(&data).unwrap();
    let mut child = Command::new(python)
        .arg(root.join("clients").join("scripts").join("fake_brain.py"))
        .arg("--data-dir")
        .arg(&data)
        .current_dir(&root)
        .env_remove("OPENAI_API_KEY")
        .env_remove("ANTHROPIC_API_KEY")
        .env_remove("GEMINI_API_KEY")
        .env_remove("OPENROUTER_API_KEY")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::inherit())
        .spawn()
        .expect("start the fake brain");
    let mut line = String::new();
    BufReader::new(child.stdout.take().unwrap())
        .read_line(&mut line)
        .unwrap();
    let port = line
        .trim()
        .strip_prefix("PORT ")
        .unwrap_or_else(|| panic!("fake brain said {line:?}"))
        .to_string();
    Some((Brain(child), format!("ws://127.0.0.1:{port}/v1/session")))
}

#[test]
fn the_brain_plans_ctrl_for_the_windows_client() {
    let Some((_b, url)) = brain() else { return };
    let (backends, h) = fakes::backends(None);
    let cfg = ClientConfig::new(openskydive_windows::CLIENT_NAME);
    assert_eq!(cfg.platform.as_deref(), Some("windows"));
    let t = WsTransport::connect(&url, Duration::from_secs(5)).unwrap();
    let mut c = Client::new(cfg, t, backends);
    c.start(Duration::from_secs(5)).unwrap();
    c.capture_once().unwrap();
    // An instant command: planned without any model.
    c.send_text("zoom in").unwrap();
    let deadline = Instant::now() + Duration::from_secs(15);
    while c.results.is_empty() {
        assert!(Instant::now() < deadline, "no command: {:?}", c.log);
        if let Some(BrainEvent::TaskUpdated(t)) = c.pump(Duration::from_millis(100)).unwrap()
            && t.state == "done"
        {
            break;
        }
    }
    let planned = c.results[0].observed.as_ref().unwrap()["planned"].to_string();
    assert!(planned.contains("key_down control"), "{planned}");
    assert!(!planned.contains("cmd"), "{planned}");
    assert!(h.posted.borrow().is_empty(), "dry-run posts nothing");
}
