//! Which display server the session runs on, and which backends that means.

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum DisplayServer {
    X11,
    Wayland,
    /// No graphical session: the client refuses to start.
    None,
}

/// From the session environment. Wayland wins when both are set (XWayland
/// sessions export DISPLAY too, but X11 capture there sees only X clients).
pub fn detect(env: &dyn Fn(&str) -> Option<String>) -> DisplayServer {
    let set = |k: &str| env(k).is_some_and(|v| !v.is_empty());
    let kind = env("XDG_SESSION_TYPE").unwrap_or_default().to_ascii_lowercase();
    if kind == "wayland" || set("WAYLAND_DISPLAY") {
        DisplayServer::Wayland
    } else if kind == "x11" || set("DISPLAY") {
        DisplayServer::X11
    } else {
        DisplayServer::None
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct BackendPlan {
    pub capture_full: &'static str,
    pub capture_private: &'static str,
    pub accessibility: &'static str,
    pub background_input: &'static str,
    pub drive_input: &'static str,
}

pub fn plan(server: DisplayServer) -> Option<BackendPlan> {
    match server {
        DisplayServer::X11 => Some(BackendPlan {
            capture_full: "x11-root",
            capture_private: "x11-composite-per-window",
            accessibility: "at-spi",
            background_input: "at-spi-actions",
            drive_input: "xtest",
        }),
        DisplayServer::Wayland => Some(BackendPlan {
            capture_full: "portal-screencast-monitor",
            capture_private: "portal-screencast-window",
            accessibility: "at-spi",
            background_input: "at-spi-actions",
            drive_input: "portal-remote-desktop",
        }),
        DisplayServer::None => None,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::HashMap;

    fn env(pairs: &[(&str, &str)]) -> impl Fn(&str) -> Option<String> {
        let m: HashMap<String, String> = pairs.iter().map(|(k, v)| (k.to_string(), v.to_string())).collect();
        move |k| m.get(k).cloned()
    }

    #[test]
    fn detects_the_session() {
        assert_eq!(
            detect(&env(&[("XDG_SESSION_TYPE", "wayland"), ("DISPLAY", ":0")])),
            DisplayServer::Wayland
        );
        assert_eq!(
            detect(&env(&[("WAYLAND_DISPLAY", "wayland-0"), ("DISPLAY", ":0")])),
            DisplayServer::Wayland
        );
        assert_eq!(detect(&env(&[("DISPLAY", ":0")])), DisplayServer::X11);
        assert_eq!(detect(&env(&[("XDG_SESSION_TYPE", "x11")])), DisplayServer::X11);
        assert_eq!(detect(&env(&[("DISPLAY", "")])), DisplayServer::None);
        assert_eq!(plan(DisplayServer::None), None);
        assert_eq!(
            plan(DisplayServer::Wayland).unwrap().capture_private,
            "portal-screencast-window"
        );
    }
}
