"""Refuse to continue an E2E run when the brain's newest frame shows more
than the target app. Needs PYTHONPATH=src (Pillow).

    python app/scripts/frame_guard.py "X Y" "X Y" ...   # element centers (frame px) inside the app
"""

import base64
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from brain_ctl import call  # noqa: E402

from openskydive.privacy import box_around, check  # noqa: E402


def main(argv):
    pts = [tuple(int(v) for v in a.split()) for a in argv]
    if not pts:
        print(__doc__)
        return 2
    out = call("observe")
    if "error" in out or "value" not in out:
        print(f"frame_guard: no frame ({out})")
        return 1
    box = box_around([(x, y, 1, 1) for x, y in pts], 140, 160)
    try:
        check(base64.b64decode(out["value"]["jpeg"]), box)
    except RuntimeError as exc:
        print(f"frame_guard: {exc}")
        return 1
    print("frame_guard: frame shows only the target app")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
