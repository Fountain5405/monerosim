#!/bin/bash
# run_all.sh: the #146 revenue honest-pass heuristics (2026-11-21): jobs.txt in order (priority first), P at once.
# queue.log, ALL.DONE at the end; chained by this script's own child pids (no pgrep).
cd "$(dirname "$0")" || exit 1
echo $$ > run_all.pid
log() { echo "$(date -u +%FT%TZ) $*" >> queue.log; }
log "start: pcmdp $(cat CODE_COMMIT), monerosim $(cat search/COMMIT)"
P=${P:-6}
xargs -P "$P" -L 1 ./rev1.sh < jobs.txt; log "jobs done"
log "all done"; echo done > ALL.DONE
