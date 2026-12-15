//! Top-level windows as X11 lists them, and which of them a Private-mode
//! frame may be built from. Pure: the X11 backend fills `X11Window` from
//! `_NET_CLIENT_LIST_STACKING` (or the root's children without a window
//! manager), `_NET_WM_PID`, the geometry and the map state.

use std::collections::HashMap;

use openskydive_client_core::privacy::{ProcessProbe, TargetBinding, WindowInfo};

#[derive(Debug, Clone, PartialEq)]
pub struct X11Window {
    /// The client window (holds `_NET_WM_PID`).
    pub id: u32,
    /// Its top-level ancestor (the window manager's frame, or the window
    /// itself without one). Composite names a pixmap for this one.
    pub frame: u32,
    pub pid: Option<u32>,
    /// Client area in root coordinates (no decorations: the WM draws those).
    pub rect: [i32; 4],
    /// Client origin inside the frame.
    pub offset: [i32; 2],
    pub viewable: bool,
    /// `_NET_WM_STATE_HIDDEN` (minimized).
    pub hidden: bool,
}

/// A window with its owning app instance (pid plus /proc start time).
#[derive(Debug, Clone, PartialEq)]
pub struct Owned {
    pub win: X11Window,
    pub owner: TargetBinding,
}

/// Windows with a pid whose process still exists; bottom to top.
pub fn owned(windows: &[X11Window], probe: &dyn ProcessProbe) -> Vec<Owned> {
    windows
        .iter()
        .filter_map(|w| {
            let pid = w.pid?;
            let start_time = probe.start_time(pid)?;
            Some(Owned {
                win: w.clone(),
                owner: TargetBinding { pid, start_time },
            })
        })
        .collect()
}

pub fn infos(owned: &[Owned]) -> Vec<WindowInfo> {
    owned
        .iter()
        .map(|o| WindowInfo {
            owner: o.owner,
            rect: o.win.rect.map(|v| v as f64),
            on_screen: o.win.viewable && !o.win.hidden,
        })
        .collect()
}

/// The listing for Private mode: a window of `target` counts as on screen
/// only when `painted(frame)` says the app drew all of it since its pixmap
/// was made (see [`PaintTracker`]). Until then no frame shows it.
pub fn private_infos(owned: &[Owned], target: Option<TargetBinding>, painted: impl Fn(u32) -> bool) -> Vec<WindowInfo> {
    let mut out = infos(owned);
    if let Some(target) = target {
        for (info, o) in out.iter_mut().zip(owned) {
            if o.owner == target && !painted(o.win.frame) {
                info.on_screen = false;
            }
        }
    }
    out
}

fn clip(a: [f64; 4], b: [f64; 4]) -> Option<[f64; 4]> {
    let x1 = a[0].max(b[0]);
    let y1 = a[1].max(b[1]);
    let x2 = (a[0] + a[2]).min(b[0] + b[2]);
    let y2 = (a[1] + a[3]).min(b[1] + b[3]);
    (x2 > x1 && y2 > y1).then_some([x1, y1, x2 - x1, y2 - y1])
}

/// The target's windows a Private-mode frame is built from, bottom to top.
/// Every rect in `keep` must be one of them (clipped to the display), and
/// only windows owned by `target` are ever returned. Anything else is an
/// error: the frame is not built (fail closed).
pub fn private_sources(
    owned: &[Owned],
    target: TargetBinding,
    keep: &[[f64; 4]],
    display: [f64; 4],
) -> Result<Vec<X11Window>, String> {
    let mine: Vec<&Owned> = owned
        .iter()
        .filter(|o| o.owner == target && o.win.viewable && !o.win.hidden)
        .collect();
    let mut out: Vec<X11Window> = Vec::new();
    for k in keep {
        let found = mine
            .iter()
            .find(|o| clip(o.win.rect.map(|v| v as f64), display).is_some_and(|r| r == *k))
            .ok_or("a planned window is no longer the target's")?;
        if !out.iter().any(|w| w.id == found.win.id) {
            out.push(found.win.clone());
        }
    }
    if out.is_empty() {
        return Err("no target window".into());
    }
    // Keep the stacking order of the listing (bottom first).
    out.sort_by_key(|w| owned.iter().position(|o| o.win.id == w.id));
    Ok(out)
}

/// Whether each redirected top-level frame holds only its app's own pixels.
///
/// When Composite first redirects a window, or reallocates its pixmap (map
/// after a minimize, resize), the server seeds the pixmap from the screen,
/// other windows stacked on top included. A frame may use the window only
/// after the Damage extension has reported drawing, made after that moment,
/// that covers the whole client area. Until then the window counts as not
/// on screen, so Private mode sends no frame of it.
#[derive(Debug, Default)]
pub struct PaintTracker {
    frames: HashMap<u32, Paint>,
}

#[derive(Debug, Clone, PartialEq)]
struct Paint {
    /// Client area inside the frame, `[x, y, w, h]`.
    client: [i32; 4],
    /// Frame size when tracking started, then from the last ConfigureNotify.
    size: [i32; 2],
    /// Bounding box of the damage reported since the last reset.
    covered: Option<[i32; 4]>,
    painted: bool,
}

fn union(a: [i32; 4], b: [i32; 4]) -> [i32; 4] {
    let x1 = a[0].min(b[0]);
    let y1 = a[1].min(b[1]);
    let x2 = (a[0] + a[2]).max(b[0] + b[2]);
    let y2 = (a[1] + a[3]).max(b[1] + b[3]);
    [x1, y1, x2 - x1, y2 - y1]
}

fn contains(outer: [i32; 4], inner: [i32; 4]) -> bool {
    outer[0] <= inner[0]
        && outer[1] <= inner[1]
        && outer[0] + outer[2] >= inner[0] + inner[2]
        && outer[1] + outer[3] >= inner[1] + inner[3]
}

impl PaintTracker {
    pub fn tracked(&self, frame: u32) -> bool {
        self.frames.contains_key(&frame)
    }

    /// Start tracking a frame right after redirecting it (and creating its
    /// Damage object). Its client area is `client`, relative to the frame;
    /// `size` is the frame's geometry, so the first resize already counts.
    pub fn track(&mut self, frame: u32, client: [i32; 4], size: [i32; 2]) {
        self.frames.insert(
            frame,
            Paint {
                client,
                size,
                covered: None,
                painted: false,
            },
        );
    }

    pub fn forget(&mut self, frame: u32) {
        self.frames.remove(&frame);
    }

    fn reset(p: &mut Paint) {
        p.covered = None;
        p.painted = false;
    }

    /// The listing saw the client area at `client`: a move or resize inside
    /// the frame means a new pixmap and a fresh wait.
    pub fn update_client(&mut self, frame: u32, client: [i32; 4]) {
        if let Some(p) = self.frames.get_mut(&frame)
            && p.client != client
        {
            p.client = client;
            Self::reset(p);
        }
    }

    /// DamageNotify with `area` relative to the frame.
    pub fn on_damage(&mut self, frame: u32, area: [i32; 4]) {
        if let Some(p) = self.frames.get_mut(&frame) {
            let covered = p.covered.map_or(area, |c| union(c, area));
            p.covered = Some(covered);
            if contains(covered, p.client) {
                p.painted = true;
            }
        }
    }

    /// MapNotify or UnmapNotify: the pixmap is new or gone.
    pub fn on_map_change(&mut self, frame: u32) {
        if let Some(p) = self.frames.get_mut(&frame) {
            Self::reset(p);
        }
    }

    /// ConfigureNotify: a new size means a new pixmap; a move does not.
    pub fn on_configure(&mut self, frame: u32, width: i32, height: i32) {
        if let Some(p) = self.frames.get_mut(&frame) {
            if p.size != [width, height] {
                Self::reset(p);
            }
            p.size = [width, height];
        }
    }

    pub fn painted(&self, frame: u32) -> bool {
        self.frames.get(&frame).is_some_and(|p| p.painted)
    }

    /// Pixels read per frame, kept only for frames still painted. Called after
    /// the events that arrived during the read are applied: a resize or remap
    /// between the check and the read means the read may hold a seed copy.
    pub fn keep_painted<T>(&self, reads: Vec<(u32, T)>) -> Vec<T> {
        reads
            .into_iter()
            .filter(|(frame, _)| self.painted(*frame))
            .map(|(_, r)| r)
            .collect()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::HashMap;

    #[test]
    fn a_window_counts_only_after_damage_covers_it_and_again_after_map_or_resize() {
        let mut t = PaintTracker::default();
        assert!(!t.painted(7), "untracked is never painted");
        t.on_damage(7, [0, 0, 100, 100]);
        assert!(!t.painted(7), "damage before tracking does not count");
        t.track(7, [0, 20, 400, 300], [400, 320]);
        assert!(!t.painted(7), "freshly redirected: seeded from the screen");
        t.on_damage(7, [0, 20, 400, 150]);
        assert!(!t.painted(7), "half the client area drawn");
        t.on_damage(7, [0, 170, 400, 150]);
        assert!(t.painted(7), "the whole client area drawn");
        t.on_configure(7, 400, 320);
        t.on_configure(7, 400, 320);
        assert!(t.painted(7), "a move or a repeated size keeps it");
        t.on_configure(7, 500, 320);
        assert!(!t.painted(7), "resized: new pixmap");
        t.on_damage(7, [0, 0, 500, 320]);
        assert!(t.painted(7));
        t.on_map_change(7);
        assert!(!t.painted(7), "remapped after a minimize");
        t.on_damage(7, [0, 0, 500, 320]);
        t.update_client(7, [0, 20, 400, 300]);
        assert!(t.painted(7), "same client area");
        t.update_client(7, [0, 20, 410, 300]);
        assert!(!t.painted(7), "client area changed");
        t.forget(7);
        assert!(!t.tracked(7));
    }

    #[test]
    fn a_resize_right_after_tracking_unpaints_and_drops_what_was_read() {
        let mut t = PaintTracker::default();
        t.track(7, [0, 20, 400, 300], [400, 320]);
        t.track(8, [0, 0, 200, 100], [200, 100]);
        t.on_damage(7, [0, 0, 400, 320]);
        t.on_damage(8, [0, 0, 200, 100]);
        assert!(t.painted(7) && t.painted(8));
        // The first ConfigureNotify since tracking already carries a new size.
        t.on_configure(7, 500, 320);
        assert!(!t.painted(7), "resized right after tracking: new pixmap");
        // Pixels read before that event was applied are dropped.
        assert_eq!(t.keep_painted(vec![(7, "seven"), (8, "eight")]), vec!["eight"]);
    }

    #[test]
    fn no_frame_is_sent_after_a_resize_right_after_tracking() {
        use openskydive_client_core::fakes::{self, FakeCapture};
        use openskydive_client_core::privacy::CaptureScope;
        use openskydive_client_core::transport::{Transport, mem_pair};
        use openskydive_client_core::{Client, ClientConfig};
        use std::time::Duration;

        let target = TargetBinding {
            pid: 10,
            start_time: 100,
        };
        let probe = Probe(HashMap::from([(10, 100)]));
        let owned = owned(&[win(1, Some(10), [100, 100, 400, 300])], &probe);
        let frame = owned[0].win.frame;
        let mut paint = PaintTracker::default();
        paint.track(frame, [0, 0, 400, 300], [400, 300]);
        paint.on_damage(frame, [0, 0, 400, 300]);
        paint.on_configure(frame, 500, 300);

        let (mut backends, _) = fakes::backends(Some(target));
        let mut capture = FakeCapture::new();
        capture.owner = Some(target);
        capture.windows = private_infos(&owned, Some(target), |f| paint.painted(f));
        let grabs = capture.grabs.clone();
        backends.capture = Box::new(capture);
        let (client_end, mut brain) = mem_pair();
        let created = r#"{"type":"session.created","id":"e","session":"s_1","ts":1.0,"data":{"session":"s_1","brain":"openskydive/0.2"}}"#;
        brain.send_text(created.into()).unwrap();
        let mut cfg = ClientConfig::new("openskydive-linux");
        cfg.scope = CaptureScope::Private {
            display: 1,
            binding: target,
            name: "app".into(),
        };
        let mut c = Client::new(cfg, client_end, backends);
        c.start(Duration::from_secs(1)).unwrap();
        assert!(
            !c.capture_once().unwrap(),
            "the resized window is not painted: no frame"
        );
        assert_eq!(*grabs.borrow(), 0, "nothing was grabbed or sent");

        // Once the app has drawn the new pixmap, the window shows again.
        paint.on_damage(frame, [0, 0, 500, 300]);
        assert!(private_infos(&owned, Some(target), |f| paint.painted(f))[0].on_screen);
    }

    struct Probe(HashMap<u32, u64>);
    impl ProcessProbe for Probe {
        fn start_time(&self, pid: u32) -> Option<u64> {
            self.0.get(&pid).copied()
        }
    }

    fn win(id: u32, pid: Option<u32>, rect: [i32; 4]) -> X11Window {
        X11Window {
            id,
            frame: id + 1000,
            pid,
            rect,
            offset: [0, 0],
            viewable: true,
            hidden: false,
        }
    }

    #[test]
    fn owners_need_a_live_process_and_private_sources_are_the_targets_only() {
        let probe = Probe(HashMap::from([(10, 100), (20, 200)]));
        let mut minimized = win(4, Some(10), [0, 0, 50, 50]);
        minimized.hidden = true;
        let list = vec![
            win(1, Some(10), [100, 100, 400, 300]),
            win(2, Some(20), [100, 100, 400, 300]), // another app, same rect, above
            win(3, None, [0, 0, 1920, 1080]),       // no pid: never an owner
            win(5, Some(30), [0, 0, 10, 10]),       // process gone
            minimized,
            win(6, Some(10), [1800, 0, 400, 300]), // crosses the display edge
        ];
        let owned = owned(&list, &probe);
        assert_eq!(owned.iter().map(|o| o.win.id).collect::<Vec<_>>(), vec![1, 2, 4, 6]);
        let infos = infos(&owned);
        assert!(!infos[2].on_screen);
        let target = TargetBinding {
            pid: 10,
            start_time: 100,
        };
        let display = [0.0, 0.0, 1920.0, 1080.0];
        let keep = [[100.0, 100.0, 400.0, 300.0], [1800.0, 0.0, 120.0, 300.0]];
        let src = private_sources(&owned, target, &keep, display).unwrap();
        assert_eq!(src.iter().map(|w| w.id).collect::<Vec<_>>(), vec![1, 6]);
        // A rect that is no longer the target's: no frame.
        assert!(private_sources(&owned, target, &[[0.0, 0.0, 50.0, 50.0]], display).is_err());
        // A reused pid is another app instance.
        let reused = TargetBinding {
            pid: 10,
            start_time: 999,
        };
        assert!(private_sources(&owned, reused, &keep[..1], display).is_err());
        assert!(private_sources(&owned, target, &[], display).is_err());
    }
}
