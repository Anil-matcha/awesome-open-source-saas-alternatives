//! The command line both client binaries share.
//!
//! ```text
//! openskydive-windows --fake [--brain ws://127.0.0.1:8765/v1/session] [--text "..."]
//!                  [--mode dry-run|background|drive] [--private NAME] [--seconds N]
//! ```
//!
//! Dry-run is the default. `--fake` uses the fake backends (fixture frame,
//! scripted accessibility tree, input recorder): nothing on this machine is
//! captured or touched. Without `--fake` the OS backends are used once they
//! exist. A headless client denies every confirmation.

use std::time::{Duration, Instant};

use crate::backend::Backends;
use crate::fakes;
use crate::privacy::{CaptureScope, TargetBinding};
use crate::protocol::{BrainEvent, DEFAULT_BRAIN_URL, Mode};
use crate::session::{Client, ClientConfig, UserMonitor};
use crate::transport::WsTransport;

#[derive(Debug, Clone, PartialEq)]
pub struct Args {
    pub brain: String,
    pub text: Option<String>,
    pub mode: Mode,
    pub private: Option<String>,
    pub fake: bool,
    pub seconds: u64,
}

pub fn parse_args(args: &[String]) -> Result<Args, String> {
    let mut a = Args {
        brain: DEFAULT_BRAIN_URL.into(),
        text: None,
        mode: Mode::DryRun,
        private: None,
        fake: false,
        seconds: 30,
    };
    let mut it = args.iter();
    while let Some(flag) = it.next() {
        let mut value = || it.next().cloned().ok_or(format!("{flag} needs a value"));
        match flag.as_str() {
            "--brain" => a.brain = value()?,
            "--text" => a.text = Some(value()?),
            "--mode" => a.mode = Mode::parse(&value()?).ok_or("mode is dry-run, background, guide or drive")?,
            "--private" => a.private = Some(value()?),
            "--seconds" => a.seconds = value()?.parse().map_err(|_| "seconds must be a number")?,
            "--fake" => a.fake = true,
            "--help" | "-h" => return Err(USAGE.into()),
            other => return Err(format!("unknown argument {other}\n{USAGE}")),
        }
    }
    // TODO(drive): drive stays refused until (1) a consent flow exists and
    // (2) the drive fixes from the #55 review have run on a real Windows
    // desktop: held keys left out of the modifier guard and released on Esc
    // twice, takeover, a cut-short SendInput and exit (plan::Held,
    // Input::release_all, Client's Drop); takeover firing while a batch runs
    // (Client::poll_user before every command); drive points and keys
    // refused outside the target in Private mode (keys::require_on_target).
    // All are built and tested with fakes; none has run on Windows yet.
    if a.mode == Mode::Drive {
        return Err("drive mode needs the app's consent flow, which this headless client does not have".into());
    }
    Ok(a)
}

pub const USAGE: &str =
    "usage: --fake [--brain URL] [--text TEXT] [--mode dry-run|background|guide] [--private NAME] [--seconds N]";

/// The fake app instance `--private` binds to in fake runs.
pub const FAKE_TARGET: TargetBinding = TargetBinding {
    pid: 4242,
    start_time: 1,
};

pub fn main(client_name: &str, real: fn() -> Result<Backends, String>) -> i32 {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let a = match parse_args(&args) {
        Ok(a) => a,
        Err(e) => {
            eprintln!("{e}");
            return 2;
        }
    };
    let backends = if a.fake {
        fakes::backends(a.private.as_ref().map(|_| FAKE_TARGET)).0
    } else {
        match real() {
            Ok(b) => b,
            Err(e) => {
                eprintln!("{e}");
                return 2;
            }
        }
    };
    match run(client_name, &a, backends) {
        Ok(lines) => {
            for l in lines {
                println!("{l}");
            }
            0
        }
        Err(e) => {
            eprintln!("error: {e}");
            1
        }
    }
}

/// What an OS binary adds to [`run`]: the real Private-mode target and the
/// user-input monitor (low-level hooks on Windows).
pub struct RunHooks {
    /// The app instance `--private NAME` binds to.
    pub target: TargetBinding,
    /// User input from the OS monitor. The session owns it and polls it
    /// between brain messages and before every command (Esc twice stops
    /// everything, other input takes over).
    pub user_events: UserMonitor,
}

/// Connect, send one request, answer the brain until the task ends or time is up.
pub fn run(client_name: &str, a: &Args, backends: Backends) -> Result<Vec<String>, String> {
    run_with(
        client_name,
        a,
        backends,
        RunHooks {
            target: FAKE_TARGET,
            user_events: Box::new(Vec::new),
        },
    )
}

/// [`run`] with a real target and a user-input monitor.
pub fn run_with(client_name: &str, a: &Args, backends: Backends, hooks: RunHooks) -> Result<Vec<String>, String> {
    let mut cfg = ClientConfig::new(client_name);
    cfg.mode = a.mode;
    if let Some(name) = &a.private {
        cfg.scope = CaptureScope::Private {
            display: 1,
            binding: hooks.target,
            name: name.clone(),
        };
    }
    let t = WsTransport::connect(&a.brain, Duration::from_secs(5))?;
    let mut c = Client::new(cfg, t, backends);
    c.set_user_monitor(hooks.user_events);
    let created = c.start(Duration::from_secs(5))?;
    let mut out = vec![format!("session {} with {}", created.session, created.brain)];
    c.capture_once()?;
    if let Some(text) = &a.text {
        c.send_text(text)?;
    }
    let deadline = Instant::now() + Duration::from_secs(a.seconds);
    let mut last_frame = Instant::now();
    let mut ended = a.text.is_none();
    while Instant::now() < deadline && !ended {
        c.poll_user()?;
        if c.stopped() {
            break;
        }
        if let Some(BrainEvent::TaskUpdated(t)) = c.pump(Duration::from_millis(100))?
            && matches!(t.state.as_str(), "done" | "stopped")
        {
            ended = true;
        }
        if c.stopped() {
            break; // Esc twice while a batch ran
        }
        if last_frame.elapsed() >= Duration::from_secs(1) {
            c.capture_once()?;
            last_frame = Instant::now();
        }
    }
    // Exit: let go of anything the agent still holds (the Drop does it too,
    // for error paths; this one reports what was released).
    let released = c.release_input();
    for r in &c.results {
        out.push(format!(
            "{} ok={} {}",
            r.cmd_id,
            r.ok,
            r.error.clone().unwrap_or_default()
        ));
    }
    out.extend(c.said.iter().map(|s| format!("say: {s}")));
    if c.stopped() {
        out.push("stopped: Esc pressed twice".into());
    } else if !ended {
        out.push("timed out before the task ended".into());
    }
    if !released.is_empty() {
        out.push(format!("released: {}", released.join(", ")));
    }
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn s(v: &[&str]) -> Vec<String> {
        v.iter().map(|x| x.to_string()).collect()
    }

    #[test]
    fn dry_run_is_the_default_and_drive_is_refused() {
        let a = parse_args(&s(&["--fake", "--text", "hi"])).unwrap();
        assert_eq!(
            (a.mode, a.fake, a.brain.as_str()),
            (Mode::DryRun, true, DEFAULT_BRAIN_URL)
        );
        assert!(parse_args(&s(&["--mode", "drive"])).is_err());
        assert!(parse_args(&s(&["--mode"])).is_err());
        assert!(parse_args(&s(&["--bogus"])).is_err());
        assert_eq!(
            parse_args(&s(&["--mode", "background", "--private", "FixtureApp"]))
                .unwrap()
                .private
                .as_deref(),
            Some("FixtureApp")
        );
    }
}
