#!/bin/bash
# rev1t.sh <name> <ties> <rule> <args...>: rev1.sh with the tie rule and the race-model preset given:
# the #146 revenue model (pcmdp.sop_revenue --ties <ties>), its policy in the exact game (20 M objects)
# and in the race model (--rule <rule>, 2000 d, seeds 1-3). Claimed via out/<name>.err.
cd "$(dirname "$0")" || exit 1
name=$1; ties=$2; rule=$3; shift 3
[ -s "out/$name.json" ] && exit 0
( set -C; : > "out/$name.err" ) 2>/dev/null || exit 0
OMP_NUM_THREADS=4 OPENBLAS_NUM_THREADS=4 MKL_NUM_THREADS=4 PYTHONPATH=code \
    timeout 518400 nice ../venv/bin/python -m pcmdp.sop_revenue --ties "$ties" --exact-objects 20000000 \
    --save-policy "pol/$name.npz" "$@" > "out/$name.json.tmp" 2> "out/$name.err"
rc=$?
[ $rc -eq 0 ] && mv "out/$name.json.tmp" "out/$name.json"
echo "$name exit $rc $(date -u +%FT%TZ)" >> STATUS
[ $rc -eq 0 ] || exit 0
cd search && OMP_NUM_THREADS=1 PYTHONPATH=../code:. nice ../../venv/bin/python studies/sop/scripts/sop_revenue_race.py \
    "../pol/$name.npz" --days 2000 --seeds 1 2 3 --rule "$rule" > "../race/$name.jsonl.tmp" 2> "../race/$name.err" \
    && mv "../race/$name.jsonl.tmp" "../race/$name.jsonl"
echo "$name race exit $? $(date -u +%FT%TZ)" >> ../STATUS
