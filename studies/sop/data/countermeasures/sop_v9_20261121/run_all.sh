#!/bin/bash
# run_all.sh: every MRL #146 v9 run (2026-11-21), chained by this script's own child pids (no pgrep).
#  - sop_tight solves (jobs.txt, 18 at once): start now, run for days
#  - stubborn_check (stub_jobs.txt, 9) and tevador_events --v9 (te_jobs.txt, 144 single-thread): start now
#  - when tevador_events is done: the race-model threshold search (200 workers), then the refine
#    (refine_pick.py: the 4 lowest crossings, 6 alphas around them, seeds 4-9)
# Stage markers in queue.log; ALL.DONE at the end.
cd "$(dirname "$0")" || exit 1
echo $$ > run_all.pid
log() { echo "$(date -u +%FT%TZ) $*" >> queue.log; }
PY=$HOME/mdp_work/venv/bin/python
log "start: pcmdp $(cat CODE_COMMIT), monerosim $(cat search/COMMIT)"
xargs -P 18 -L 1 ./run1.sh < jobs.txt & SOLVES=$!
xargs -P 9 -L 1 ./stub1.sh < stub_jobs.txt & STUBS=$!
xargs -P 144 -L 1 ./te1.sh < te_jobs.txt & TE=$!
wait $TE; log "tevador_events done (exit $?)"
cd search || exit 1
OMP_NUM_THREADS=1 nice $PY studies/sop/scripts/sop_attacker_search.py \
    --alphas 0.36 0.37 0.38 0.39 0.40 0.41 0.42 0.43 0.44 0.45 0.46 0.47 0.48 --days 2000 --seeds 1 2 3 \
    --workers 200 --rule 20261120_146 --perish --fixed "Z=1 O=1" --grid "G=3,4,5,6,8,10,12 R=1,2 L=0,1 M=0,1" \
    --out out/search_v9.jsonl --top 5 > out/search_v9.log 2>&1
log "search done (exit $?)"
$PY refine_pick.py out/search_v9.jsonl 4 > out/refine_plan.txt 2> out/refine_plan.err
log "refine plan: $(tr '\n' '|' < out/refine_plan.txt)"
i=0; RP=""
while IFS=';' read -r knobs alphas; do
    i=$((i + 1))
    OMP_NUM_THREADS=1 nice $PY studies/sop/scripts/sop_attacker_search.py --alphas $alphas --days 2000 \
        --seeds 4 5 6 7 8 9 --workers 36 --rule 20261120_146 --perish --fixed "$knobs" \
        --out "out/refine_v9_$i.jsonl" --top 5 > "out/refine_v9_$i.log" 2>&1 &
    RP="$RP $!"
done < out/refine_plan.txt
[ -n "$RP" ] && wait $RP
log "refine done"
cd ..
wait $STUBS; log "stubborn_check done"
wait $SOLVES; log "solves done"
log "all done"; echo done > ALL.DONE
