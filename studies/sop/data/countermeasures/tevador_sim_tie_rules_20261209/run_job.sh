#!/bin/sh
# usage: run_job.sh ARM SEED
# Runs tevador's v9 appendix simulator (MRL #146 body, sha256 9f371ac2...), changed only in:
# the RNG seed, and his own two tie switches.
#   A  v9: longer chain wins a tie, then the tip-hash bit   (LONGER True,  DETERMINISTIC True; the body's default)
#   B  coin flip, the rule before 2026-11-18                (LONGER False, DETERMINISTIC False)
#   C  tip-hash bit only, the rule of 2026-11-18 ("v8")     (LONGER False, DETERMINISTIC True)
#   D  longer chain wins a tie, then a coin flip            (LONGER True,  DETERMINISTIC False)
set -eu
cd "$(dirname "$0")"
arm=$1; seed=$2
case $arm in A) L=True; T=True;; B) L=False; T=False;; C) L=False; T=True;; D) L=True; T=False;; *) exit 2;; esac
f=sims/sim_${arm}_${seed}.py
sed -e "s/^LONGER_CHAIN_WINS_TIES = True\$/LONGER_CHAIN_WINS_TIES = $L/" \
    -e "s/^DETERMINISTIC_TIES = True\$/DETERMINISTIC_TIES = $T/" \
    -e "s/^import random\$/import random\nrandom.seed($seed)/" tevador_v9_sim.py > "$f"
start=$(date +%s)
python3 -I "$f" > "logs/${arm}_${seed}.log.tmp" 2>&1
echo "wall_seconds=$(( $(date +%s) - start ))" >> "logs/${arm}_${seed}.log.tmp"
mv "logs/${arm}_${seed}.log.tmp" "logs/${arm}_${seed}.log"
