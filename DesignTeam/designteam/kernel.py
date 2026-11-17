"""Access to the deterministic kernel (eacsize, and hs1_weights through eacsize's bridge) and its version."""
from __future__ import annotations
import os, subprocess, sys

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
WPP_DIR = os.path.join(REPO, "WPPestimation")
HS1_DIR = os.path.join(REPO, "WeightEstimation")
KERNEL_PATHS = ("WPPestimation/eacsize", "WeightEstimation/src")

if WPP_DIR not in sys.path:
    sys.path.insert(0, WPP_DIR)

import eacsize                                            # noqa: E402
from eacsize import model as eac_model                    # noqa: E402
from eacsize.sizing import run_from_dict                  # noqa: E402
from eacsize.presets import PRESETS, preset               # noqa: E402
from eacsize.hs1_bridge import HS1Bridge                  # noqa: E402

__all__ = ["eacsize", "eac_model", "run_from_dict", "PRESETS", "preset", "HS1Bridge", "commit", "is_dirty"]

_commit = None


def _git(*args):
    try:
        return subprocess.run(["git", "-C", REPO, *args], capture_output=True, text=True, timeout=10).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def commit():
    """Kernel version: the repository commit, with ``+dirty`` when kernel code has uncommitted changes."""
    global _commit
    if _commit is None:
        head = _git("rev-parse", "--short", "HEAD") or "unknown"
        dirty = bool(_git("status", "--porcelain", "--", *KERNEL_PATHS))
        _commit = head + ("+dirty" if dirty or head == "unknown" else "")
    return _commit


def is_dirty():
    return commit().endswith("+dirty")
