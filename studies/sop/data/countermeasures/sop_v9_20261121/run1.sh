#!/bin/bash
# run1.sh <name> <args...>: one sop_tight job under MRL #146 v9 (count, honest shares, v9 ties,
# q_max 0), claimed via out/<name>.err
cd "$(dirname "$0")" || exit 1
name=$1; shift
[ -s "out/$name.json" ] && exit 0
( set -C; : > "out/$name.err" ) 2>/dev/null || exit 0
OMP_NUM_THREADS=4 OPENBLAS_NUM_THREADS=4 MKL_NUM_THREADS=4 PYTHONPATH=code \
    timeout 518400 nice ../venv/bin/python -m pcmdp.sop_tight --own-pending count --honest-shares \
    --ties v9 --q-max 0 --min-depth 11 --save-policy "pol/$name.npz" "$@" > "out/$name.json.tmp" 2> "out/$name.err"
rc=$?
[ $rc -eq 0 ] && mv "out/$name.json.tmp" "out/$name.json"
echo "$name exit $rc $(date -u +%FT%TZ)" >> STATUS
