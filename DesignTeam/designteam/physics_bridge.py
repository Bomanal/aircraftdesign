"""Subprocess bridge to the isolated Wave 1 physics solver environment (DesignTeam/.venv_physics).

Follows the same isolation architecture as ``eacsize/hs1_bridge.py``: ``eacsize`` stays standard-library
only, while NeuralFoil, AeroSandbox VLM, and BEMT propeller solvers execute in ``DesignTeam/.venv_physics``
with full version tracking for ``ToolLog`` reproducibility.
"""
from __future__ import annotations
import json, os, subprocess, sys

HERE = os.path.dirname(os.path.abspath(__file__))
DESIGNTEAM_DIR = os.path.dirname(HERE)
SOLVER_SCRIPT = os.path.join(DESIGNTEAM_DIR, "physics", "wave1_solvers.py")
WAVE2_SCRIPT = os.path.join(DESIGNTEAM_DIR, "physics", "wave2_solvers.py")
WAVE3_SCRIPT = os.path.join(DESIGNTEAM_DIR, "physics", "wave3_solvers.py")
WAVE2_COMMANDS = frozenset((
    "battery_electrothermal", "powertrain_thermal", "propeller_acoustics",
    "high_lift_sizing", "wing_box_sizing", "ess_packaging", "fleet_ops_doc", "compliance_matrix",
))
WAVE3_COMMANDS = frozenset((
    "mfk_surrogate", "coupled_p90_optimise", "dep_slipstream", "aeroelastic_coupled",
    "flight_sim_6dof", "discrepancy_audit", "corner_stress_audit",
    "correlated_priors", "fleet_analog_query",
))
DEFAULT_VENV_PY = os.path.join(DESIGNTEAM_DIR, ".venv_physics", "bin", "python")
TIMEOUT_S = 180


class PhysicsBridge:
    def __init__(self, python=None):
        self.python = (python or os.environ.get("DESIGNTEAM_PHYSICS_PYTHON")
                       or (DEFAULT_VENV_PY if os.path.isfile(DEFAULT_VENV_PY) else None))
        self._versions = None

    def available(self) -> bool:
        return bool(self.python and os.path.isfile(self.python) and os.path.isfile(SOLVER_SCRIPT))

    def versions(self) -> dict:
        if self._versions is None:
            if not self.available():
                return {}
            self._versions = self.run("versions", {})
        return self._versions

    def run(self, command: str, payload: dict) -> dict:
        if not self.available():
            raise RuntimeError(
                "Physics solver venv not found at DesignTeam/.venv_physics. "
                "Create it and install neuralfoil, aerosandbox, numpy, scipy "
                "(or set DESIGNTEAM_PHYSICS_PYTHON)."
            )
        script = (WAVE3_SCRIPT if command in WAVE3_COMMANDS
                  else WAVE2_SCRIPT if command in WAVE2_COMMANDS
                  else SOLVER_SCRIPT)
        env = dict(os.environ, MPLCONFIGDIR=os.environ.get("MPLCONFIGDIR") or "/tmp/designteam_mpl")
        os.makedirs(env["MPLCONFIGDIR"], exist_ok=True)
        try:
            p = subprocess.run(
                [self.python, script, command],
                input=json.dumps(payload),
                capture_output=True,
                text=True,
                env=env,
                timeout=TIMEOUT_S,
            )
        except subprocess.TimeoutExpired:
            raise RuntimeError(f"physics solver {command!r} timed out after {TIMEOUT_S} s") from None
        if p.returncode != 0:
            lines = [l for l in (p.stderr or p.stdout).strip().splitlines() if l.strip()]
            raise RuntimeError(f"physics solver {command!r} failed: " + (lines[-1] if lines else f"exit {p.returncode}"))
        raw = p.stdout.strip()
        if not raw.startswith("{"):
            # C++ extensions (e.g. JSBSim) may flush banners to OS stdout; extract the final JSON object line.
            idx = raw.rfind("\n{")
            if idx >= 0:
                raw = raw[idx + 1:]
        return json.loads(raw)
