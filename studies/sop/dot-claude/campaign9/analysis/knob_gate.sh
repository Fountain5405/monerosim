#!/bin/bash
# Daemon output is read from the daemon logs through scripts/daemon_output.py (2026-11-09:
# daemon stdout is discarded by default; the helper also reads older archives' stdout).
# The exception count skips the log's stacktrace lines: monerod writes every thrown exception's
# stack there, caught ones included, to the file only. The console never showed them.
# Knob smoke gate on a sop_knob_smoke run (on lithium): per SoP daemon, the startup mode line,
# the number of "first seen at notify" lines, exceptions; the run's check verdict line.
# Usage: knob_gate.sh <cell>
cell=$1
timeout 300 ssh -o BatchMode=yes lithium "cd ~/monerosim; d=\$(ls -dt archived_runs/2*_sop_knob_smoke__$cell/ | head -1); echo \"run: \$(basename \$d)\"
grep -oE 'Progress: [0-9]+%.*realtime: [0-9:]+' \$d/shadow_run.log | tail -1
dl() { venv/bin/python -m scripts.daemon_output cat \$d \$1; }
for h in \$(venv/bin/python -m scripts.daemon_output hosts \$d); do
  mode=\$(dl \$h | grep -a -m1 -oE 'first-seen stamped at [^(]*'); n=\$(dl \$h | grep -a -c 'first seen at notify'); ex=\$(dl \$h | grep -avP '\tstacktrace\t' | grep -a -ciE 'exception|terminate called|Segmentation')
  printf '%-18s mode=[%s] notify_lines=%s exceptions=%s\n' \$h \"\$mode\" \$n \$ex; done
grep -h ' check ' .claude/campaign9/queue.log | grep sop_knob_smoke | tail -n 2 | cut -c1-230"
