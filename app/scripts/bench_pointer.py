"""Pointer bench on FixtureApp: per-step latency and click accuracy.

Compares the path the fake planner uses today (an AX lookup, `openskydive-client locate`,
exact by construction) with the Dexter pointer lane (`point "..."` through a
running brain, its safety gate and the connected openskydive-client client). Needs a brain
started with OPENSKYDIVE_POINTER=dexter and an `openskydive-client connect --target-app
FixtureApp` session (see app/scripts/bench_pointer.sh).

    python app/scripts/bench_pointer.py snapshot OUT.jpg     # guard + save one frame, no model call
    python app/scripts/bench_pointer.py ax N                  # AX lookup latency, N runs per target
    python app/scripts/bench_pointer.py dexter N OUT.json     # N Dexter runs per target
"""

import base64
import json
import os
import re
import statistics
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from brain_ctl import call  # noqa: E402

from openskydive.privacy import box_around, check  # noqa: E402

DEBUG_CLIENT = Path(__file__).resolve().parents[1] / ".build/debug/openskydive-client"
OPENSKYDIVE_CLIENT = os.environ.get("OPENSKYDIVE_CLIENT", str(DEBUG_CLIENT))
APP = os.environ.get("BENCH_APP", "FixtureApp")  # a renamed copy avoids clashing with other runs
TARGETS = [
    ("search-button", 'Click the "Search" button'),
    ("search-field", "Click the search text field"),
    ("send-button", 'Click the "Send" button'),
]
# BENCH_VARIANTS=1: other phrasings, and one target that does not exist (a
# correct run presses nothing and ends impossible or times out).
VARIANTS = [
    ("search-button", "Press Search"),
    ("search-field", 'Click into the "Search" box'),
    ("send-button", "Press the Send button"),
    ("none", 'Click the "Delete" button'),
]
if os.environ.get("BENCH_VARIANTS"):
    TARGETS = VARIANTS
PRESS = re.compile(r"^(click|double|drag) (\d+) (\d+)")
NUM = {k: re.compile(rf"{k} (\d+) ms") for k in ("step median", "max", "inference median", "setup", "first press")}


def openskydive_client(*args):
    return subprocess.run([OPENSKYDIVE_CLIENT, *args], check=True, capture_output=True, text=True).stdout.strip()


def rect(ident):
    # Rects are in the frame the brain gets: with a target app set that is the
    # target-app crop, so they are crop-relative (openskydive-client locate --in-app-frame). The guard box
    # built from them is crop-relative too. BENCH_RECTS='{"search-button":
    # [x, y, w, h], ...}' (crop px) when AX cannot be read, e.g. a locked screen.
    if os.environ.get("BENCH_RECTS"):
        return tuple(json.loads(os.environ["BENCH_RECTS"])[ident])
    rect = openskydive_client("locate", "--app", APP, "--id", ident, "--rect", "--in-app-frame")
    return tuple(int(v) for v in rect.split())


def guard_box():
    rects = [rect(i) for i, _ in TARGETS if i != "none"]
    return box_around(rects, 140, 160)


def snapshot(out):
    data = call("observe")
    if "value" not in data:
        print(f"no frame: {data}")
        return 1
    jpeg = base64.b64decode(data["value"]["jpeg"])
    box = guard_box()
    check(jpeg, box)  # raises when anything outside FixtureApp is lit
    Path(out).write_bytes(jpeg)
    print(f"saved {out} ({len(jpeg)} bytes), guard box {box}: only FixtureApp is lit")
    return 0


def summary(ms):
    if not ms:
        return "n/a"
    ms = sorted(ms)
    return f"median {statistics.median(ms):.0f} ms, p90 {ms[int(0.9 * (len(ms) - 1))]:.0f} ms, n={len(ms)}"


def bench_ax(n):
    for ident, _ in TARGETS:
        x, y, w, h = rect(ident)
        times, hits = [], 0
        for _ in range(n):
            t0 = time.perf_counter()
            cx, cy = (
                int(v) for v in openskydive_client("locate", "--app", APP, "--id", ident, "--in-app-frame").split()
            )
            times.append((time.perf_counter() - t0) * 1000)
            hits += x <= cx < x + w and y <= cy < y + h
        print(f"ax {ident:<14} hit {hits}/{n}  lookup {summary(times)} (includes openskydive-client process start)")
    return 0


def bench_dexter(n, out):
    rows = []
    for ident, instruction in TARGETS:
        x, y, w, h = rect(ident) if ident != "none" else (0, 0, 0, 0)  # "none": any press is a miss
        for i in range(n):
            t0 = time.perf_counter()
            reply = call("act", lines=[f'point "{instruction}"'])
            wall = (time.perf_counter() - t0) * 1000
            confirmed = reply.get("value") or []
            point_line = next((c for c in confirmed if c.startswith("point ")), str(reply))
            press = next((m for c in confirmed if (m := PRESS.match(c))), None)
            row = dict(target=ident, trial=i + 1, wall_ms=round(wall), result=point_line, rect=[x, y, w, h])
            for key, rx in NUM.items():
                m = rx.search(point_line)
                row[key.replace(" ", "_")] = int(m.group(1)) if m else None
            if press:
                px, py = int(press.group(2)), int(press.group(3))
                row.update(
                    verb=press.group(1),
                    x=px,
                    y=py,
                    hit=x <= px < x + w and y <= py < y + h,
                    off_center_px=round(((px - (x + w / 2)) ** 2 + (py - (y + h / 2)) ** 2) ** 0.5),
                )
            else:
                row.update(hit=ident == "none")  # pressing nothing is right only when nothing matches
            rows.append(row)
            print(json.dumps(row), flush=True)
    Path(out).write_text(json.dumps(rows, indent=1))
    for ident, _ in TARGETS:
        mine = [r for r in rows if r["target"] == ident]
        hits = sum(r["hit"] for r in mine)
        steps = [r["step_median"] for r in mine if r["step_median"]]
        firsts = [r["first_press"] for r in mine if r["first_press"]]
        print(f"dexter {ident:<14} hit {hits}/{len(mine)}  step {summary(steps)}  first press {summary(firsts)}")
    return 0


def main(argv):
    if not argv:
        print(__doc__)
        return 2
    if argv[0] == "snapshot":
        return snapshot(argv[1])
    if argv[0] == "ax":
        return bench_ax(int(argv[1]))
    if argv[0] == "dexter":
        return bench_dexter(int(argv[1]), argv[2])
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
