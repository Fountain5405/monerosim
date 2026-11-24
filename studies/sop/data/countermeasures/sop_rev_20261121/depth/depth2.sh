#!/bin/bash
# depth2.sh <dir> <name>: depth1.sh with pcmdp from sop_revhp_20261121 (4676f8d; honest_pass defaults to 2, the model the older e803066 solved): replay <dir>/pol/<name>.npz in the race model (rule 20261120_146, 2000 d, seeds
# 1-3) with the reorg-depth output; pcmdp from <dir>/code (the policy's own pinned code)
cd "$(dirname "$0")/search" || exit 1
src=$1; n=$2
[ -s "../race/$n.jsonl" ] && exit 0
OMP_NUM_THREADS=1 PYTHONPATH=$HOME/mdp_work/sop_revhp_20261121/code:. nice ../../venv/bin/python studies/sop/scripts/sop_revenue_race.py "$src/pol/$n.npz" \
    --days 2000 --seeds 1 2 3 > "../race/$n.jsonl.tmp" 2> "../race/$n.err" && mv "../race/$n.jsonl.tmp" "../race/$n.jsonl"
echo "$n exit $? $(date -u +%FT%TZ)" >> ../STATUS
