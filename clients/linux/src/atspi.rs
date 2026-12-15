//! AT-SPI accessibles to the core's normalized nodes, and the walk over one
//! application's tree.
//!
//! The walk is pure over [`Source`]: the real source talks D-Bus
//! (`atspi_dbus`, Linux only), tests use a scripted one. Rules it keeps:
//!
//! - Only the application whose D-Bus connection pid is the bound target
//!   (and whose /proc start time matches) is walked. Other applications'
//!   trees are never read: for them only the pid of the connection is asked.
//! - Password text is never read: no Text call is made on it, and nothing
//!   under it is walked or listed.
//! - Hidden subtrees (no SHOWING state) are skipped, and the walk is capped.

use std::collections::HashMap;

use openskydive_client_core::privacy::{AxNode, ProcessProbe, TargetBinding};

/// AT-SPI role name (Accessible.GetRoleName) to a normalized role. The second
/// value is true for protected text, which is never listed.
pub fn role(name: &str) -> (&'static str, bool) {
    match name {
        "password text" => ("field", true),
        "push button" | "toggle button" | "button" => ("button", false),
        "text" | "entry" | "editbar" | "terminal" => ("field", false),
        "link" => ("link", false),
        "page tab" => ("tab", false),
        "menu item" | "check menu item" | "radio menu item" => ("menuitem", false),
        "table cell" => ("cell", false),
        "list item" | "table row" | "tree item" => ("row", false),
        "check box" => ("checkbox", false),
        "radio button" => ("radio", false),
        "combo box" => ("combobox", false),
        "slider" | "spin button" => ("slider", false),
        "label" | "static" | "paragraph" | "heading" | "caption" => ("text", false),
        "image" | "icon" => ("image", false),
        "frame" | "window" | "dialog" => ("window", false),
        _ => ("group", false),
    }
}

/// ATSPI_ROLE_PASSWORD_TEXT in AtspiRole (the numeric role, checked as well
/// as the name so a translated role name can not hide a password field).
pub const ROLE_PASSWORD_TEXT: u32 = 40;

/// AtspiStateType bits used here.
pub mod state {
    pub const ENABLED: u32 = 8;
    pub const SENSITIVE: u32 = 24;
    pub const SHOWING: u32 = 25;
    pub const VISIBLE: u32 = 30;
}

/// Whether `bit` is set in an AT-SPI state set (`au`, 32 states per word).
pub fn has_state(states: &[u32], bit: u32) -> bool {
    states
        .get((bit / 32) as usize)
        .is_some_and(|w| w & (1 << (bit % 32)) != 0)
}

#[derive(Debug, Clone, Default)]
pub struct Accessible {
    pub role_name: String,
    pub name: String,
    pub description: String,
    /// Text interface contents; never read for protected text.
    pub text: Option<String>,
    /// STATE_ENABLED / STATE_SENSITIVE.
    pub enabled: bool,
    /// Component.GetExtents mapped to frame pixels by the backend.
    pub rect: [i64; 4],
    pub children: Vec<Accessible>,
}

/// Every accessible of one application shares its process, so the backend
/// passes the application's binding (D-Bus connection pid plus /proc start
/// time); the tree of any other application is never walked.
pub fn to_ax(a: &Accessible, app: TargetBinding) -> AxNode {
    let (role, secure) = role(&a.role_name);
    AxNode {
        role: role.to_string(),
        title: some(&a.name),
        label: some(&a.description),
        placeholder: None,
        id: None,
        value: if secure { None } else { a.text.clone() },
        enabled: a.enabled,
        secure,
        owner: Some(app),
        rect: a.rect,
        children: if secure {
            Vec::new()
        } else {
            a.children.iter().map(|c| to_ax(c, app)).collect()
        },
    }
}

fn some(s: &str) -> Option<String> {
    (!s.trim().is_empty()).then(|| s.to_string())
}

// ------------------------------------------------------------------ the walk

/// An accessible object: D-Bus unique name of its application plus object path.
#[derive(Debug, Clone, PartialEq, Eq, Hash)]
pub struct ObjRef {
    pub bus: String,
    pub path: String,
}

/// What one Accessible call batch returns for a node.
#[derive(Debug, Clone, Default, PartialEq)]
pub struct NodeInfo {
    pub role: u32,
    pub role_name: String,
    pub name: String,
    pub description: String,
    pub states: Vec<u32>,
    pub interfaces: Vec<String>,
    /// Component.GetExtents in screen coordinates, when it has Component.
    pub extents: Option<[i32; 4]>,
}

impl NodeInfo {
    pub fn secure(&self) -> bool {
        self.role == ROLE_PASSWORD_TEXT || role(&self.role_name).1
    }
    pub fn has(&self, iface: &str) -> bool {
        self.interfaces
            .iter()
            .any(|i| i == iface || i.rsplit('.').next() == Some(iface))
    }
}

/// The D-Bus side of AT-SPI. The walk calls `text` only for nodes that are
/// not password text.
pub trait Source {
    /// Applications registered with the AT-SPI registry (their root objects).
    fn apps(&mut self) -> Result<Vec<ObjRef>, String>;
    /// Unix pid of the D-Bus connection that owns `bus`.
    fn pid(&mut self, bus: &str) -> Option<u32>;
    fn info(&mut self, obj: &ObjRef) -> Result<NodeInfo, String>;
    fn children(&mut self, obj: &ObjRef) -> Result<Vec<ObjRef>, String>;
    /// Text interface contents, at most `max` characters.
    fn text(&mut self, obj: &ObjRef, max: i32) -> Option<String>;
    /// Application name (the root accessible's Name), for `--private`.
    fn app_name(&mut self, app: &ObjRef) -> Option<String> {
        self.info(app).ok().map(|i| i.name)
    }
    /// Action.DoAction on the first action named in `preferred`. An element
    /// with none of them is refused: action 0 could be anything.
    fn do_action(&mut self, obj: &ObjRef, preferred: &[&str]) -> Result<(), String>;
    fn grab_focus(&mut self, obj: &ObjRef) -> Result<(), String>;
    /// EditableText.InsertText at the caret (the end when there is none).
    fn insert_text(&mut self, obj: &ObjRef, text: &str) -> Result<(), String>;
}

pub const MAX_NODES: usize = 3000;
pub const MAX_DEPTH: usize = 48;
pub const MAX_TEXT: i32 = 500;
/// Actions tried in order for `press #N`.
pub const PRESS_ACTIONS: [&str; 6] = ["click", "press", "activate", "toggle", "jump", "open"];

/// One listed element and the object it came from (for acting on it).
#[derive(Debug, Clone, PartialEq)]
pub struct Listed {
    pub role: String,
    pub title: Option<String>,
    pub label: Option<String>,
    pub rect: [i64; 4],
    pub obj: ObjRef,
}

/// Screen extents to pixels of a frame that shows `region` at `frame` size.
pub fn to_frame(e: [i32; 4], region: [f64; 4], frame: [u32; 2]) -> [i64; 4] {
    let sx = frame[0] as f64 / region[2];
    let sy = frame[1] as f64 / region[3];
    [
        ((e[0] as f64 - region[0]) * sx).round() as i64,
        ((e[1] as f64 - region[1]) * sy).round() as i64,
        (e[2] as f64 * sx).round() as i64,
        (e[3] as f64 * sy).round() as i64,
    ]
}

/// The bound target's application roots: only connections whose pid is the
/// target and whose process start time still matches.
pub fn target_apps(
    src: &mut dyn Source,
    target: TargetBinding,
    probe: &dyn ProcessProbe,
) -> Result<Vec<ObjRef>, String> {
    let mut out = Vec::new();
    for app in src.apps()? {
        if src.pid(&app.bus) == Some(target.pid) && probe.start_time(target.pid) == Some(target.start_time) {
            out.push(app);
        }
    }
    Ok(out)
}

struct Walk<'a> {
    src: &'a mut dyn Source,
    target: TargetBinding,
    probe: &'a dyn ProcessProbe,
    /// Every bus name met so far, and whether it is the target's.
    buses: HashMap<String, bool>,
    region: [f64; 4],
    frame: [u32; 2],
    nodes: usize,
    listed: Vec<Listed>,
}

impl Walk<'_> {
    /// A child can live on another connection (an embedded plug, a
    /// misbehaving toolkit): it is walked only when that connection's pid
    /// is the target too.
    fn owned_by_target(&mut self, bus: &str) -> bool {
        if let Some(ok) = self.buses.get(bus) {
            return *ok;
        }
        let ok = self.src.pid(bus) == Some(self.target.pid)
            && self.probe.start_time(self.target.pid) == Some(self.target.start_time);
        self.buses.insert(bus.to_string(), ok);
        ok
    }

    fn node(&mut self, obj: &ObjRef, depth: usize) -> Option<Accessible> {
        if depth > MAX_DEPTH || self.nodes >= MAX_NODES {
            return None;
        }
        self.nodes += 1;
        let info = self.src.info(obj).ok()?;
        // The application root has no SHOWING state; below it, hidden
        // subtrees (other tabs, closed menus) are skipped.
        if depth > 0 && !has_state(&info.states, state::SHOWING) {
            return None;
        }
        let secure = info.secure();
        let rect = info
            .extents
            .map(|e| to_frame(e, self.region, self.frame))
            .unwrap_or([0, 0, 0, 0]);
        let role_name = if secure {
            "password text".to_string()
        } else {
            info.role_name.clone()
        };
        let (norm, _) = role(&role_name);
        // Password text: no Text call, no children, never listed.
        let text = if !secure && norm == "field" && info.has("Text") {
            self.src.text(obj, MAX_TEXT)
        } else {
            None
        };
        let enabled = has_state(&info.states, state::ENABLED) || has_state(&info.states, state::SENSITIVE);
        let mut a = Accessible {
            role_name,
            name: info.name.clone(),
            description: info.description.clone(),
            text,
            enabled,
            rect,
            children: Vec::new(),
        };
        if secure {
            return Some(a);
        }
        self.listed.push(Listed {
            role: norm.to_string(),
            title: some(&a.name),
            label: some(&a.description),
            rect,
            obj: obj.clone(),
        });
        for child in self.src.children(obj).unwrap_or_default() {
            if child.bus != obj.bus && !self.owned_by_target(&child.bus) {
                continue;
            }
            if let Some(c) = self.node(&child, depth + 1) {
                a.children.push(c);
            }
        }
        Some(a)
    }
}

/// Walk the target's applications into nodes (rects in frame pixels), and
/// the objects behind every listable node.
pub fn read_tree(
    src: &mut dyn Source,
    target: TargetBinding,
    probe: &dyn ProcessProbe,
    region: [f64; 4],
    frame: [u32; 2],
) -> Result<(Vec<AxNode>, Vec<Listed>), String> {
    let apps = target_apps(src, target, probe)?;
    let buses = apps.iter().map(|a| (a.bus.clone(), true)).collect();
    let mut w = Walk {
        src,
        target,
        probe,
        buses,
        region,
        frame,
        nodes: 0,
        listed: Vec::new(),
    };
    let mut roots = Vec::new();
    for app in &apps {
        if let Some(a) = w.node(app, 0) {
            roots.push(to_ax(&a, target));
        }
    }
    Ok((roots, w.listed))
}

/// The listed object an element of the table refers to (same role, title,
/// label and rect as the last walk saw).
pub fn find<'a>(
    listed: &'a [Listed],
    role: &str,
    title: Option<&String>,
    label: Option<&String>,
    rect: [i64; 4],
) -> Option<&'a Listed> {
    listed
        .iter()
        .find(|l| l.role == role && l.title.as_ref() == title && l.label.as_ref() == label && l.rect == rect)
}

#[cfg(test)]
pub mod tests {
    use super::*;
    use openskydive_client_core::privacy::element_table;
    use std::collections::HashMap;

    #[test]
    fn protected_text_is_never_listed() {
        let app = TargetBinding { pid: 3, start_time: 4 };
        let acc = |role: &str, name: &str, rect| Accessible {
            role_name: role.into(),
            name: name.into(),
            enabled: true,
            rect,
            ..Default::default()
        };
        let mut pw = acc("password text", "Password", [0, 30, 100, 20]);
        pw.text = Some("secret".into());
        let mut win = acc("frame", "Login", [0, 0, 300, 200]);
        win.children = vec![
            acc("entry", "User", [0, 0, 100, 20]),
            pw,
            acc("push button", "Log in", [0, 60, 80, 20]),
        ];
        let node = to_ax(&win, app);
        assert!(node.children[1].secure && node.children[1].value.is_none());
        let (table, _) = element_table(&[node], app, [300, 200]);
        let names: Vec<_> = table.iter().map(|e| e.title.clone().unwrap()).collect();
        assert_eq!(names, ["User", "Log in"]);
        assert_eq!(role("spin button"), ("slider", false));
        assert_eq!(role("unknown thing"), ("group", false));
    }

    /// A scripted AT-SPI bus: two applications, one of them the target.
    #[derive(Default)]
    pub struct FakeBus {
        pub pids: HashMap<String, u32>,
        pub nodes: HashMap<ObjRef, (NodeInfo, Vec<ObjRef>, Option<String>)>,
        pub text_reads: Vec<ObjRef>,
        pub info_reads: Vec<ObjRef>,
        pub acted: Vec<(String, ObjRef)>,
    }

    pub fn obj(bus: &str, path: &str) -> ObjRef {
        ObjRef {
            bus: bus.into(),
            path: path.into(),
        }
    }

    pub fn showing() -> Vec<u32> {
        vec![
            (1 << state::ENABLED) | (1 << state::SENSITIVE) | (1 << state::SHOWING) | (1 << state::VISIBLE),
            0,
        ]
    }

    impl FakeBus {
        #[allow(clippy::too_many_arguments)]
        pub fn add(
            &mut self,
            o: ObjRef,
            role_name: &str,
            role: u32,
            name: &str,
            ext: [i32; 4],
            kids: Vec<ObjRef>,
            text: Option<&str>,
        ) {
            let mut interfaces = vec![
                "org.a11y.atspi.Accessible".to_string(),
                "org.a11y.atspi.Component".to_string(),
            ];
            if text.is_some() {
                interfaces.push("org.a11y.atspi.Text".into());
                interfaces.push("org.a11y.atspi.EditableText".into());
            }
            let info = NodeInfo {
                role,
                role_name: role_name.into(),
                name: name.into(),
                description: String::new(),
                states: if role_name == "application" {
                    vec![0, 0]
                } else {
                    showing()
                },
                interfaces,
                extents: Some(ext),
            };
            self.nodes.insert(o, (info, kids, text.map(str::to_string)));
        }

        /// Target app `:1.5` (pid 10): window > [Name entry, password, Go button, hidden panel > secret button,
        /// a plug embedded from the other app, a plug on the target's second connection `:1.7`].
        /// Other app `:1.9` (pid 20): one button.
        pub fn fixture() -> FakeBus {
            let mut b = FakeBus::default();
            b.pids.insert(":1.5".into(), 10);
            b.pids.insert(":1.7".into(), 10);
            b.pids.insert(":1.9".into(), 20);
            let root = "/org/a11y/atspi/accessible/root";
            b.add(
                obj(":1.5", root),
                "application",
                75,
                "gtk_fixture",
                [0, 0, 0, 0],
                vec![obj(":1.5", "/w")],
                None,
            );
            b.add(
                obj(":1.5", "/w"),
                "frame",
                23,
                "OpenSkydive Fixture",
                [100, 100, 400, 300],
                vec![
                    obj(":1.5", "/name"),
                    obj(":1.5", "/pw"),
                    obj(":1.5", "/go"),
                    obj(":1.5", "/hidden"),
                    obj(":1.9", "/b"),
                    obj(":1.7", "/plug"),
                ],
                None,
            );
            b.add(
                obj(":1.7", "/plug"),
                "push button",
                43,
                "Plug",
                [110, 210, 80, 30],
                vec![],
                None,
            );
            b.add(
                obj(":1.5", "/name"),
                "text",
                61,
                "Name",
                [110, 110, 200, 24],
                vec![],
                Some("Ada"),
            );
            b.add(
                obj(":1.5", "/pw"),
                "password text",
                ROLE_PASSWORD_TEXT,
                "Password",
                [110, 140, 200, 24],
                vec![obj(":1.5", "/pw/inner")],
                Some("hunter2"),
            );
            b.add(
                obj(":1.5", "/pw/inner"),
                "label",
                29,
                "inner",
                [110, 140, 10, 10],
                vec![],
                None,
            );
            b.add(
                obj(":1.5", "/go"),
                "push button",
                43,
                "Go",
                [110, 170, 80, 30],
                vec![],
                None,
            );
            b.add(
                obj(":1.5", "/hidden"),
                "panel",
                39,
                "Hidden",
                [0, 0, 10, 10],
                vec![obj(":1.5", "/secret")],
                None,
            );
            b.nodes.get_mut(&obj(":1.5", "/hidden")).unwrap().0.states = vec![1 << state::ENABLED, 0];
            b.add(
                obj(":1.5", "/secret"),
                "push button",
                43,
                "Secret",
                [0, 0, 10, 10],
                vec![],
                None,
            );
            b.add(
                obj(":1.9", root),
                "application",
                75,
                "other",
                [0, 0, 0, 0],
                vec![obj(":1.9", "/b")],
                None,
            );
            b.add(
                obj(":1.9", "/b"),
                "push button",
                43,
                "Other app",
                [0, 0, 50, 20],
                vec![],
                None,
            );
            b
        }
    }

    impl Source for FakeBus {
        fn apps(&mut self) -> Result<Vec<ObjRef>, String> {
            let root = "/org/a11y/atspi/accessible/root";
            let mut apps: Vec<ObjRef> = self
                .pids
                .keys()
                .map(|b| obj(b, root))
                .filter(|o| self.nodes.contains_key(o))
                .collect();
            apps.sort_by(|a, b| a.bus.cmp(&b.bus));
            Ok(apps)
        }
        fn pid(&mut self, bus: &str) -> Option<u32> {
            self.pids.get(bus).copied()
        }
        fn info(&mut self, o: &ObjRef) -> Result<NodeInfo, String> {
            self.info_reads.push(o.clone());
            self.nodes.get(o).map(|n| n.0.clone()).ok_or("gone".into())
        }
        fn children(&mut self, o: &ObjRef) -> Result<Vec<ObjRef>, String> {
            self.nodes.get(o).map(|n| n.1.clone()).ok_or("gone".into())
        }
        fn text(&mut self, o: &ObjRef, _max: i32) -> Option<String> {
            self.text_reads.push(o.clone());
            self.nodes.get(o).and_then(|n| n.2.clone())
        }
        fn do_action(&mut self, o: &ObjRef, _preferred: &[&str]) -> Result<(), String> {
            self.acted.push(("press".into(), o.clone()));
            Ok(())
        }
        fn grab_focus(&mut self, o: &ObjRef) -> Result<(), String> {
            self.acted.push(("focus".into(), o.clone()));
            Ok(())
        }
        fn insert_text(&mut self, o: &ObjRef, text: &str) -> Result<(), String> {
            self.acted.push((format!("insert {text}"), o.clone()));
            Ok(())
        }
    }

    pub struct Alive(pub HashMap<u32, u64>);
    impl ProcessProbe for Alive {
        fn start_time(&self, pid: u32) -> Option<u64> {
            self.0.get(&pid).copied()
        }
    }

    #[test]
    fn walks_only_the_target_and_never_reads_password_text() {
        let mut bus = FakeBus::fixture();
        let target = TargetBinding { pid: 10, start_time: 7 };
        let probe = Alive(HashMap::from([(10, 7), (20, 9)]));
        // Frame shows global [100,100,400,300] at 800x600 (scale 2).
        let (roots, listed) = read_tree(&mut bus, target, &probe, [100.0, 100.0, 400.0, 300.0], [800, 600]).unwrap();
        assert!(
            bus.info_reads.iter().all(|o| o.bus != ":1.9"),
            "the other app's objects are never read, even embedded"
        );
        assert!(
            bus.info_reads.contains(&obj(":1.7", "/plug")),
            "the target's own second connection is read"
        );
        assert_eq!(
            bus.text_reads,
            vec![obj(":1.5", "/name")],
            "password text is never read"
        );
        assert!(
            !bus.info_reads.contains(&obj(":1.5", "/pw/inner")),
            "nothing under a password field is walked"
        );
        assert!(
            !bus.info_reads.contains(&obj(":1.5", "/secret")),
            "hidden subtrees are skipped"
        );
        let (table, _) = openskydive_client_core::privacy::element_table(&roots, target, [800, 600]);
        let rows: Vec<_> = table
            .iter()
            .map(|e| {
                (
                    e.role.as_str(),
                    e.title.clone().unwrap(),
                    e.value.clone(),
                    [e.x, e.y, e.w, e.h],
                )
            })
            .collect();
        assert_eq!(
            rows,
            vec![
                ("field", "Name".to_string(), Some("Ada".to_string()), [20, 20, 400, 48]),
                ("button", "Go".to_string(), None, [20, 140, 160, 60]),
                ("button", "Plug".to_string(), None, [20, 220, 160, 60]),
            ]
        );
        let go = find(&listed, "button", Some(&"Go".to_string()), None, [20, 140, 160, 60]).unwrap();
        assert_eq!(go.obj, obj(":1.5", "/go"));
        assert!(find(&listed, "field", Some(&"Password".to_string()), None, [20, 80, 400, 48]).is_none());

        // A reused pid (other start time) reads nothing at all.
        let mut bus = FakeBus::fixture();
        let reused = TargetBinding {
            pid: 10,
            start_time: 99,
        };
        let (roots, listed) = read_tree(&mut bus, reused, &probe, [0.0, 0.0, 10.0, 10.0], [10, 10]).unwrap();
        assert!(roots.is_empty() && listed.is_empty() && bus.info_reads.is_empty());
    }

    #[test]
    fn states_and_mapping() {
        assert!(has_state(&showing(), state::SHOWING));
        assert!(!has_state(&[0, 0], state::ENABLED));
        assert!(!has_state(&[], state::ENABLED));
        assert!(has_state(&[0, 1], 32));
        assert_eq!(
            to_frame([150, 150, 10, 10], [100.0, 100.0, 200.0, 200.0], [400, 400]),
            [100, 100, 20, 20]
        );
        let info = NodeInfo {
            role: ROLE_PASSWORD_TEXT,
            role_name: "Passworttext".into(),
            ..Default::default()
        };
        assert!(info.secure(), "the numeric role wins over a translated name");
    }
}
