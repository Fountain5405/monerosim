#!/bin/bash
# te1.sh <alpha> <objects> <seed>: tevador's simulator logic for #146 v9, per object
cd "$(dirname "$0")" || exit 1
[ -s "val/te_$1_$3.txt" ] && exit 0
nice ../venv/bin/python code/validation/sop_honest_shares_20261118/tevador_events.py "$1" "$2" "$3" --v9 \
    > "val/te_$1_$3.txt.tmp" 2> "val/te_$1_$3.err" && mv "val/te_$1_$3.txt.tmp" "val/te_$1_$3.txt"
