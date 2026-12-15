//! Key names (the brain's `press` grammar) to X keysyms, and pointer buttons
//! to X button numbers and evdev codes. Pure, so it is tested on any OS.
//!
//! XTest (X11 drive mode) needs a keycode: the backend looks the keysym up
//! in the keyboard map. The RemoteDesktop portal (Wayland drive mode) takes
//! the keysym itself.

use openskydive_client_core::lines::Button;

const NAMED: &[(&str, u32)] = &[
    // The brain names keys the macOS way: "delete" is backspace.
    ("delete", 0xff08),
    ("backspace", 0xff08),
    ("tab", 0xff09),
    ("return", 0xff0d),
    ("enter", 0xff0d),
    ("escape", 0xff1b),
    ("esc", 0xff1b),
    ("forwarddelete", 0xffff),
    ("home", 0xff50),
    ("left", 0xff51),
    ("up", 0xff52),
    ("right", 0xff53),
    ("down", 0xff54),
    ("pageup", 0xff55),
    ("pagedown", 0xff56),
    ("end", 0xff57),
    ("insert", 0xff63),
    ("help", 0xff6a),
    ("space", 0x0020),
    ("capslock", 0xffe5),
    ("shift", 0xffe1),
    ("rightshift", 0xffe2),
    ("control", 0xffe3),
    ("ctrl", 0xffe3),
    ("rightcontrol", 0xffe4),
    ("option", 0xffe9),
    ("alt", 0xffe9),
    ("rightoption", 0xffea),
    // cmd is the Super key, as on Windows. With `platform: "linux"` the brain
    // plans ctrl shortcuts instead.
    ("cmd", 0xffeb),
    ("win", 0xffeb),
    ("super", 0xffeb),
    ("rightcmd", 0xffec),
    ("mute", 0x1008ff12),
    ("volumedown", 0x1008ff11),
    ("volumeup", 0x1008ff13),
];

pub const ESCAPE: u32 = 0xff1b;

/// Modifier keysyms: drive input must not start while the user holds one.
pub const MODIFIERS: [u32; 8] = [0xffe1, 0xffe2, 0xffe3, 0xffe4, 0xffe9, 0xffea, 0xffeb, 0xffec];

/// A keysym for one character: Latin-1 maps to itself, the rest of Unicode
/// to 0x0100_0000 + code point (the X convention).
pub fn char_keysym(c: char) -> Option<u32> {
    let cp = c as u32;
    match c {
        '\n' => Some(0xff0d),
        '\t' => Some(0xff09),
        _ if c.is_control() => None,
        _ if (0x20..=0x7e).contains(&cp) || (0xa0..=0xff).contains(&cp) => Some(cp),
        _ => Some(0x0100_0000 + cp),
    }
}

pub fn keysym(key: &str) -> Result<u32, String> {
    let k = key.to_ascii_lowercase();
    if let Some((_, sym)) = NAMED.iter().find(|(n, _)| *n == k) {
        return Ok(*sym);
    }
    if let Some(n) = k.strip_prefix('f').and_then(|n| n.parse::<u32>().ok())
        && (1..=12).contains(&n)
    {
        return Ok(0xffbe + n - 1);
    }
    let mut chars = k.chars();
    match (chars.next(), chars.next()) {
        (Some(c), None) => char_keysym(c).ok_or(format!("unsupported Linux key: {key}")),
        _ => Err(format!("unsupported Linux key: {key}")),
    }
}

/// X core pointer button numbers. Scroll is 4/5 (vertical) and 6/7 (horizontal).
pub fn x_button(b: Button) -> u8 {
    match b {
        Button::Left => 1,
        Button::Middle => 2,
        Button::Right => 3,
    }
}

/// Scroll clicks as X buttons: one press and release per unit.
pub fn scroll_buttons(dx: i64, dy: i64) -> Vec<(u8, u32)> {
    let mut out = Vec::new();
    if dy != 0 {
        out.push((if dy < 0 { 4 } else { 5 }, dy.unsigned_abs().min(100) as u32));
    }
    if dx != 0 {
        out.push((if dx < 0 { 6 } else { 7 }, dx.unsigned_abs().min(100) as u32));
    }
    out
}

/// linux/input-event-codes.h BTN_LEFT, BTN_RIGHT, BTN_MIDDLE (the RemoteDesktop portal).
pub fn evdev_button(b: Button) -> i32 {
    match b {
        Button::Left => 0x110,
        Button::Right => 0x111,
        Button::Middle => 0x112,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn names_chars_and_buttons() {
        assert_eq!(keysym("Return"), Ok(0xff0d));
        assert_eq!(keysym("delete"), Ok(0xff08), "macOS delete is backspace");
        assert_eq!(keysym("forwarddelete"), Ok(0xffff));
        assert_eq!(keysym("cmd"), Ok(0xffeb));
        assert_eq!(keysym("f12"), Ok(0xffc9));
        assert_eq!(keysym("a"), Ok(0x61));
        assert_eq!(keysym("/"), Ok(0x2f));
        assert!(keysym("f13").is_err());
        assert!(keysym("hyper").is_err());
        assert_eq!(char_keysym('é'), Some(0xe9));
        assert_eq!(char_keysym('€'), Some(0x0100_20ac));
        assert_eq!(char_keysym('\u{7}'), None);
        assert_eq!(scroll_buttons(0, -3), vec![(4, 3)]);
        assert_eq!(scroll_buttons(2, 1), vec![(5, 1), (7, 2)]);
        assert_eq!(x_button(Button::Right), 3);
        assert_eq!(evdev_button(Button::Left), 0x110);
        assert!(MODIFIERS.contains(&keysym("ctrl").unwrap()));
    }
}
