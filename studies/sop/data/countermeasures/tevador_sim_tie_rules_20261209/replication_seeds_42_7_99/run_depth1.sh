#!/bin/sh
# usage: run.sh SEED ; tevador v9 simulator as in the #146 body (v9 ties), with MIN_REORG_DEPTH = 1 and the seed set
set -eu
cd "$(dirname "$0")"
seed=$1
sed -e "s/^MIN_REORG_DEPTH = 10\$/MIN_REORG_DEPTH = 1/" -e "s/^import random\$/import random\nrandom.seed($seed)/" ../tevador_v9_sim.py > sim_d1_$seed.py
python3 -I sim_d1_$seed.py > d1_$seed.log.tmp 2>&1
mv d1_$seed.log.tmp d1_$seed.log
