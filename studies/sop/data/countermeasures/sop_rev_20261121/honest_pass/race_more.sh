#!/bin/bash
# race_more.sh <name>...: race-model replays with seeds 4-9 (2000 d) for finished policies
cd "$(dirname "$0")/search" || exit 1
for n in "$@"; do
    OMP_NUM_THREADS=1 PYTHONPATH=../code:. nice ../../venv/bin/python studies/sop/scripts/sop_revenue_race.py \
        "../pol/$n.npz" --days 2000 --seeds 4 5 6 7 8 9 > "../race/${n}_s4-9.jsonl.tmp" 2> "../race/${n}_s4-9.err" \
        && mv "../race/${n}_s4-9.jsonl.tmp" "../race/${n}_s4-9.jsonl"
    echo "$n race seeds 4-9 exit $? $(date -u +%FT%TZ)" >> ../STATUS
done
