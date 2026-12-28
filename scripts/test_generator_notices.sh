#!/usr/bin/env bash
# test_generator_notices.sh - run_sim.sh shows what the generator warns about.
#
# The generator's output goes to monerosim.log. Its "Warning: " and "Note: "
# lines and its WARN log lines must also reach the terminal: a config key that is ignored, or a
# setting that risks a double payment, is otherwise a silent surprise.
#   - show_generator_notices, extracted from run_sim.sh, on a sample log;
#   - run_sim.sh calls it on the successful generation path;
#   - with a built generator, on the log of a real generation.
#
# Usage: ./scripts/test_generator_notices.sh [path/to/run_sim.sh]
set -uo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RUN_SIM=$(readlink -f "${1:-$SCRIPT_DIR/../run_sim.sh}")
REPO=$(dirname "$SCRIPT_DIR")
T=$(mktemp -d "${TMPDIR:-/tmp}/notices.XXXX") || { echo "mktemp failed" >&2; exit 1; }
trap 'rm -rf "${T:?}"' EXIT
fails=0
check(){ local what="$1"; shift; if "$@"; then echo "  PASS $what"; else echo "  FAIL $what"; fails=$((fails+1)); fi; }
absent(){ ! grep -qF -- "$1" "$2"; }

body=$(awk '/^show_generator_notices\(\) \{/{f=1} f{print} f&&/^\}/{exit}' "$RUN_SIM")
[[ -n "$body" ]] || { echo "FAIL no show_generator_notices in $RUN_SIM"; exit 1; }
# As in run_sim.sh: set -e and pipefail, so a log without notices must not end it.
show() { bash -c 'set -euo pipefail
    log_warn(){ echo "WARN<$1>"; }; log_info(){ echo "INFO<$1>"; }
    '"$body"'
    show_generator_notices "$1"; echo done' _ "$1"; }

echo "== a sample log"
cat > "$T/log" <<'LOG'
[2026-01-01T00:00:00Z INFO  monerosim] Starting
[2026-01-01T00:00:00Z WARN  monerosim::orchestrator] general.log_level is ignored: use `a\b` and $HOME, 100% of it
Warning: general.log_level is ignored: use `a\b` and $HOME, 100% of it
Note: enabling native_preemption=true
  - Warning: not at the start of the line
[2026-01-01T00:00:00Z WARN  monerosim::utils::validation] LOW IP DIVERSITY: 1 subnet, see [network] `a\b` $HOME 100%
[2026-01-01T00:00:00Z ERROR monerosim] an error
[2026-01-01T00:00:00Z INFO  monerosim] an info line quoting WARN x] in it
[2026-01-01T00:00:00Z INFO  monerosim] nothing to WARN about
Warning: last line, no newline
LOG
truncate -s -1 "$T/log"
show "$T/log" > "$T/out" 2>&1
check "a warning is shown once, as it is written" [ "$(grep -cxF 'WARN<general.log_level is ignored: use `a\b` and $HOME, 100% of it>' "$T/out")" = 1 ]
check "a last line without a newline is shown" grep -qxF 'WARN<last line, no newline>' "$T/out"
check "a note is shown" grep -qxF 'INFO<Note: enabling native_preemption=true>' "$T/out"
check "a WARN log line without a Warning: twin is shown" grep -qxF 'WARN<LOW IP DIVERSITY: 1 subnet, see [network] `a\b` $HOME 100%>' "$T/out"
check "INFO and ERROR lines are not" absent 'an error' "$T/out"
check "nor an INFO line that says WARN" absent 'an info line' "$T/out"
check "nothing else is" [ "$(wc -l < "$T/out")" = 5 ]

echo "== many WARN lines"
for i in $(seq 1 14); do echo "[2026-01-01T00:00:00Z WARN  monerosim] warning number $i."; done > "$T/many"
show "$T/many" > "$T/out4" 2>&1
check "ten are shown" [ "$(grep -c '^WARN<warning number' "$T/out4")" = 10 ]
check "then how many more, and where" grep -qxF "WARN<4 more warnings in $T/many (grep WARN)>" "$T/out4"
check "and it carries on" [ "$(tail -n 1 "$T/out4")" = done ]

echo "== a log without notices"
echo "[INFO] fine" > "$T/quiet"
show "$T/quiet" > "$T/out2" 2>&1
check "prints nothing and carries on" [ "$(cat "$T/out2")" = done ]

echo "== run_sim.sh calls it once the config is generated"
check "after 'Shadow config generated'" grep -qE '^ +show_generator_notices "\$ARCHIVE_DIR/monerosim.log"' \
    <(grep -A2 'log_ok "Shadow config generated"' "$RUN_SIM")

BIN="$REPO/target/release/monerosim"
if [[ -x "$BIN" ]]; then
    echo "== the generator's own output"
    mkdir -p "$T/shared" "$T/data"
    sed 's/^general:$/general:\n  log_level: debug/' "$REPO/test_configs/quickstart.yaml" > "$T/old.yaml"
    if MONEROSIM_SHARED_DIR="$T/shared" MONEROSIM_DAEMON_DATA_DIR="$T/data" MONEROSIM_SKIP_SIM_BINARY_CHECK=1 \
            "$BIN" --config "$T/old.yaml" --output "$T/gen" > "$T/genlog" 2>&1; then
        show "$T/genlog" > "$T/out3"
        check "names the ignored key once" [ "$(grep -c '^WARN<general.log_level is ignored' "$T/out3")" = 1 ]
    else
        echo "  SKIP the generator did not run here: $(tail -1 "$T/genlog")"
    fi
else
    echo "  SKIP no built generator"
fi

echo "== $fails failure(s)"
exit $((fails > 0))
