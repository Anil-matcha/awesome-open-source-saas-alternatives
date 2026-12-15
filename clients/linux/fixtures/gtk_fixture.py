"""GTK 3 fixture app for the Linux end-to-end test (Xvfb, at-spi2-core).

    python3 gtk_fixture.py STATUS_FILE [--name NAME] [--color HEX] [--at X Y]

One window filled with one colour, holding a "Name" entry, a password entry
prefilled with a secret, a "Press me" button and a counter label. Every
change is written to STATUS_FILE as JSON, so the test can check what the
client did without reading the screen. The password is never written out.
"""

import argparse
import json
import os
import sys

import gi
from gi.repository import GLib

SECRET = "hunter2-not-for-the-model"


def main():
    p = argparse.ArgumentParser()
    p.add_argument("status")
    p.add_argument("--name", default="openskydive-fixture")
    p.add_argument("--color", default="#2050c0")
    p.add_argument("--at", nargs=2, type=int, default=[100, 100])
    a = p.parse_args()

    # Before GTK starts: WM_CLASS and the AT-SPI application name come from it.
    GLib.set_prgname(a.name)
    gi.require_version("Gtk", "3.0")
    gi.require_version("Gdk", "3.0")
    from gi.repository import Gdk, Gtk

    css = Gtk.CssProvider()
    css.load_from_data(f"window, box {{ background-color: {a.color}; }}".encode())
    Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

    state = {"pid": os.getpid(), "pressed": 0, "name": "", "focus": ""}

    def save():
        tmp = a.status + ".tmp"
        with open(tmp, "w") as f:
            json.dump(state, f)
        os.replace(tmp, a.status)

    win = Gtk.Window(title=f"OpenSkydive Fixture {a.name}")
    win.set_default_size(400, 300)
    win.move(*a.at)
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
    box.set_border_width(16)
    win.add(box)

    name = Gtk.Entry()
    name.get_accessible().set_name("Name")
    password = Gtk.Entry()
    password.set_visibility(False)
    password.set_text(SECRET)
    password.get_accessible().set_name("Password")
    button = Gtk.Button(label="Press me")
    counter = Gtk.Label(label="Pressed 0")

    def pressed(_):
        state["pressed"] += 1
        counter.set_text(f"Pressed {state['pressed']}")
        save()

    def changed(entry):
        state["name"] = entry.get_text()
        save()

    def focused(widget, _event, label):
        state["focus"] = label
        save()
        return False

    button.connect("clicked", pressed)
    name.connect("changed", changed)
    name.connect("focus-in-event", focused, "Name")
    button.connect("focus-in-event", focused, "Press me")
    for w in (name, password, button, counter):
        box.pack_start(w, False, False, 0)
    win.connect("destroy", Gtk.main_quit)
    win.show_all()
    save()
    print("READY", flush=True)
    Gtk.main()
    return 0


if __name__ == "__main__":
    sys.exit(main())
