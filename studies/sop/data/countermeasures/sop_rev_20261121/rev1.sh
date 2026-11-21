#!/bin/bash
# rev1.sh <name> <args...>: one #146 revenue solve (pcmdp.sop_revenue, v9 ties), its optimal policy in
# pcmdp's exact game with and without the window (20 M objects), then in monerosim's race model
# (rule 20261120_146, 2000 d, seeds 1-3). Claimed via out/<name>.err.
cd "$(dirname "$0")" || exit 1
name=$1; shift
[ -s "out/$name.json" ] && exit 0
( set -C; : > "out/$name.err" ) 2>/dev/null || exit 0
OMP_NUM_THREADS=4 OPENBLAS_NUM_THREADS=4 MKL_NUM_THREADS=4 PYTHONPATH=code \
    timeout 518400 nice ../venv/bin/python -m pcmdp.sop_revenue --ties v9 --exact-objects 20000000 \
    --save-policy "pol/$name.npz" "$@" > "out/$name.json.tmp" 2> "out/$name.err"
rc=$?
[ $rc -eq 0 ] && mv "out/$name.json.tmp" "out/$name.json"
echo "$name exit $rc $(date -u +%FT%TZ)" >> STATUS
[ $rc -eq 0 ] || exit 0
cd search && OMP_NUM_THREADS=1 PYTHONPATH=../code:. nice ../../venv/bin/python studies/sop/scripts/sop_revenue_race.py \
    "../pol/$name.npz" --days 2000 --seeds 1 2 3 > "../race/$name.jsonl.tmp" 2> "../race/$name.err" \
    && mv "../race/$name.jsonl.tmp" "../race/$name.jsonl"
echo "$name race exit $? $(date -u +%FT%TZ)" >> ../STATUS
