"""Run every hermetic scripts/test_*.sh under pytest (TD-9).

The shell tests drive run_sim.sh and friends against fakes on PATH and in temp
dirs. New scripts/test_*.sh files are picked up automatically; to keep one out,
add it to EXCLUDED with the reason.

Most scripts finish in a few seconds and run in the default `pytest -q`
(about 25 s together). The ones in SLOW take 5-30 s each (about 2.5 minutes
together) and are marked slow: run them with
`pytest -m slow scripts/test_shell_scripts.py`. A new script that takes more
than about 5 s belongs in SLOW.
"""

import subprocess
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent
REPO = SCRIPTS.parent

# name -> reason it is not run here
EXCLUDED = {
    # Starts real Shadow simulations (20-45 min per run); manual acceptance test.
    "test_parallel_runs.sh": "launches real Shadow runs",
}

# name -> seconds it took on 2026-12-20; these carry the slow mark
SLOW = {
    "test_ladder_abort.sh": 31,
    "test_run_watch.sh": 27,
    "test_update_sh.sh": 21,
    "test_setup_install.sh": 14,
    "test_scaling_sweep_cleanup.sh": 14,
    "test_ramdisk_watchdog.sh": 9,
    "test_monitor_interrupt.sh": 9,
    "test_finish_run.sh": 9,
    "test_setup_unattended.sh": 8,
    "test_stock_equivalence.sh": 8,
    "test_check_sim_shadow_pid.sh": 6,
}

TIMEOUT_S = 300  # slowest script is ~30 s; slack for a loaded box

NAMES = sorted(p.name for p in SCRIPTS.glob("test_*.sh") if p.name not in EXCLUDED)


def test_listed_scripts_exist():
    for name in [*EXCLUDED, *SLOW]:
        assert (SCRIPTS / name).exists(), f"stale entry: {name}"


@pytest.mark.parametrize(
    "name",
    [pytest.param(n, marks=pytest.mark.slow) if n in SLOW else n for n in NAMES],
)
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
