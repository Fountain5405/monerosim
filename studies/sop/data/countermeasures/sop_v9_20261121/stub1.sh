#!/bin/bash
# stub1.sh <name> <args...>: tevador's fixed stubborn attacker in the model (stubborn_check.py)
cd "$(dirname "$0")" || exit 1
name=$1; shift
[ -s "val/$name.json" ] && exit 0
OMP_NUM_THREADS=4 OPENBLAS_NUM_THREADS=4 MKL_NUM_THREADS=4 PYTHONPATH=code \
    timeout 518400 nice ../venv/bin/python code/validation/sop_honest_shares_20261118/stubborn_check.py "$@" \
    > "val/$name.json.tmp" 2> "val/$name.err"
rc=$?
[ $rc -eq 0 ] && mv "val/$name.json.tmp" "val/$name.json"
echo "$name exit $rc $(date -u +%FT%TZ)" >> STATUS
