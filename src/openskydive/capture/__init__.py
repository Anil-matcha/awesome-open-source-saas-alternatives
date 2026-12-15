"""Screen capture: continuous, change-gated, downscaled, timestamped frames."""

from .gate import ChangeGate, diff_score, downscale, encode_jpeg, fit_size
from .ring import FrameRing

__all__ = ["ChangeGate", "FrameRing", "diff_score", "downscale", "encode_jpeg", "fit_size"]
