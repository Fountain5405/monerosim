"""Run every hermetic scripts/test_*.sh under pytest (TD-9).

The shell tests drive run_sim.sh and friends against fakes on PATH and in temp
dirs. New scripts/test_*.sh files are picked up automatically; to keep one out,
add it to EXCLUDED with the reason.

The whole set takes about 3 minutes serially, so it is marked slow: run it
with `pytest -m slow scripts/test_shell_scripts.py`.
"""

import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.slow

SCRIPTS = Path(__file__).resolve().parent
REPO = SCRIPTS.parent

# name -> reason it is not run here
EXCLUDED = {
    # Starts real Shadow simulations (20-45 min per run); manual acceptance test.
    "test_parallel_runs.sh": "launches real Shadow runs",
}

TIMEOUT_S = 300  # slowest script is ~30 s; slack for a loaded box

NAMES = sorted(p.name for p in SCRIPTS.glob("test_*.sh") if p.name not in EXCLUDED)


def test_exclusions_exist():
    for name in EXCLUDED:
        assert (SCRIPTS / name).exists(), f"stale exclusion: {name}"


@pytest.mark.parametrize("name", NAMES)
def test_shell_script(name):
    try:
        r = subprocess.run(
            ["bash", str(SCRIPTS / name)],
            cwd=REPO,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=TIMEOUT_S,
        )
    except subprocess.TimeoutExpired as e:
        out = e.stdout.decode() if isinstance(e.stdout, bytes) else (e.stdout or "")
        pytest.fail(f"{name} timed out after {TIMEOUT_S}s\n{out[-4000:]}")
    assert r.returncode == 0, f"{name} exited {r.returncode}\n{r.stdout[-4000:]}"
