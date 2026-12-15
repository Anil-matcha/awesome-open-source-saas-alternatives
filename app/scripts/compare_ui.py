"""Build side-by-side images: design mock (left) vs real OpenSkydive capture (right).

    PYTHON_WITH_PILLOW app/scripts/compare_ui.py MOCK_DIR SHOTS_DIR OUT_DIR

Dev tool only (needs Pillow). Crops the regions of mock-final-1440-light.png
that show each component and pairs them with the screenshots from
scripts/ui-shots.sh.
"""

import sys
from pathlib import Path

from PIL import Image, ImageDraw

# (name, crop box in the 1440 px mock, our screenshot)
PAIRS = [
    ("buddy-states", (97, 1182, 1343, 1414), "buddy-states-light.png"),
    ("popover", (97, 1538, 396, 2011), "popover-light.png"),
    ("onboarding", (419, 1526, 870, 1921), "onboarding-light.png"),
    ("say-hi", (893, 1526, 1343, 1921), "onboarding-voice-light.png"),  # the talk shortcut lives on the voice step
    ("settings", (97, 2086, 675, 2534), "settings-light.png"),
    ("history", (698, 2086, 1343, 2534), "history-light.png"),
    ("confirm-pill", (690, 205, 1240, 400), "overlay-waiting-light.png"),
]


def fit(img, h):
    return img.resize((max(1, int(img.width * h / img.height)), h), Image.LANCZOS)


def main(mock_dir, shots_dir, out_dir):
    mock = Image.open(Path(mock_dir) / "mock-final-1440-light.png").convert("RGB")
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    for name, box, shot in PAIRS:
        p = Path(shots_dir) / shot
        if not p.exists():
            continue
        left = fit(mock.crop(box), 560)
        right = fit(Image.open(p).convert("RGB"), 560)
        canvas = Image.new("RGB", (left.width + right.width + 60, 620), (245, 245, 247))
        canvas.paste(left, (20, 40))
        canvas.paste(right, (left.width + 40, 40))
        d = ImageDraw.Draw(canvas)
        d.text((20, 14), f"{name}: design mock", fill=(90, 96, 108))
        d.text((left.width + 40, 14), "OpenSkydive build (real capture)", fill=(90, 96, 108))
        canvas.save(out / f"compare-{name}.png")
        print(out / f"compare-{name}.png")


if __name__ == "__main__":
    main(*sys.argv[1:4])
