#!/bin/bash
# sop_revenue --announce alpha grid at the published hp5 settings (sop_rev_20261121/honest_pass),
# solved by ratio_vi. 2026-12-04. Runs jobs.txt, 4 at a time, 8 numba threads each, nice 19.
# Each line of jobs.txt: <name> <extra arguments>. A job with a finished out/<name>.json is skipped.
set -u
G=$HOME/mdp_work/announce_runs/grid_20261204
PY=$HOME/mdp_work/announce_runs/venv_nb/bin/python   # the reference venv's packages plus numba (venv_nb_freeze.txt)
cd "$G/code" || exit 1
mkdir -p "$G/out" "$G/log" "$G/pol"

run() {
  name=$1; shift
  [ -s "$G/out/$name.json" ] && return 0
  echo "$(date -u +%FT%TZ) start $name" >> "$G/queue.log"
  /usr/bin/time -v nice -n 19 env OMP_NUM_THREADS=2 OPENBLAS_NUM_THREADS=2 MKL_NUM_THREADS=2 NUMBA_NUM_THREADS=8 \
    "$PY" -m pcmdp.sop_revenue "$@" --window attacker --a-max 8 --h-max 8 --x-min -32 --x-max 32 --p-max 32 \
    --honest-pass 5 --solver vi --threads 8 --no-profile --save-policy "$G/pol/$name.npz" \
    --exact-objects 20000000 --seed 1 > "$G/out/$name.json.tmp" 2> "$G/log/$name.err"
  rc=$?
  [ $rc -eq 0 ] && mv "$G/out/$name.json.tmp" "$G/out/$name.json"
  echo "$(date -u +%FT%TZ) end $name exit=$rc" >> "$G/queue.log"
}
export -f run
export G PY
xargs -P 4 -L 1 bash -c 'run "$@"' _ < "$G/jobs.txt"
echo "$(date -u +%FT%TZ) grid done" >> "$G/queue.log"
