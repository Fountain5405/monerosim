#!/usr/bin/env bash
#
# start_here.sh — interactive onboarding wizard for Monerosim.
#
# Designed for users who'd rather be walked through the workflow than read
# the docs. Power users: see QUICKSTART.md, docs/, or call ./run_sim.sh,
# scripts/scenario_parser.py, scripts/generate_config.py, or scripts/ai_config
# directly — no wizard needed.

# Interactive wizard: -e is intentionally NOT enabled because several
# branches (e.g. lines 60-67, 655-660, 711-716) call helper scripts
# bare and then inspect $? to surface a friendly error message — under
# -e, the parent would exit before reaching the error-handling code.
set -uo pipefail

# ---------- pretty output ----------
# Colors + shared logging vocabulary (log_info/log_ok/log_warn/log_err).
# say/hr stay local: they're plain prose/rule primitives for the wizard's
# screens, not semantic log levels, so they aren't part of the shared
# vocabulary being consolidated here.
source "$(dirname "${BASH_SOURCE[0]}")/scripts/log_lib.sh"
source "$(dirname "${BASH_SOURCE[0]}")/scripts/run_dir_lib.sh"

say()  { printf "%b\n" "$*"; }
hr()   { printf "${DIM}%s${NC}\n" "----------------------------------------------------------------------"; }

# Clear + title bar — every screen starts with this so terminals don't fill up.
screen() {
    clear 2>/dev/null || true
    hr
    printf "%b\n" "${BOLD}$1${NC}"
    hr
}

pause() {
    local prompt="${1:-Press Enter to continue...}"
    say ""
    read -r -p "$prompt " _
}

# Always run from the repo root so relative paths work.
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

MONEROSIM_BIN="$HOME/.monerosim/bin"
SCENARIO_TEMPLATE="test_configs/quickstart.scenario.yaml"
CONFIG_TEMPLATE="test_configs/quickstart.yaml"

# ---------- setup detection ----------
is_installed() {
    [[ -x "$MONEROSIM_BIN/shadow" ]] \
        && [[ -x "$MONEROSIM_BIN/monerod" ]] \
        && [[ -x "$MONEROSIM_BIN/monero-wallet-rpc" ]] \
        && [[ -x "./target/release/monerosim" ]] \
        && [[ -d "./venv" ]]
}

prompt_run_setup() {
    screen "Setup required"
    say "${BOLD}setup.sh${NC} installs system deps, builds Shadow and Monero from"
    say "source, sets up a Python venv, and puts binaries in ~/.monerosim/bin/."
    say "First run takes 30-60 minutes."
    say ""
    read -r -p "Run ./setup.sh now? [y/N] " ans
    if [[ "$ans" =~ ^[Yy] ]]; then
        ./setup.sh
        local rc=$?
        if [[ $rc -ne 0 ]]; then
            log_err "setup.sh exited with code $rc. Re-run this wizard once it completes."
            exit $rc
        fi
        log_ok "Setup done."
        # setup.sh's Step 10 optionally runs the quickstart simulation, which
        # ends by printing a Simulation Results summary box that the user
        # almost certainly wants to read. Block on Enter rather than auto-
        # advancing to top_menu, which would `clear` the screen immediately.
        # Drain stdin first so a stray keypress during the ~30-75 min of
        # setup + quickstart can't auto-fire the prompt.
        read -r -t 0.1 -N 1000 _ 2>/dev/null || true
        pause "Press Enter to see the menu (scroll up first to review the setup + quickstart output)..."
    else
        say ""
        log_info "When ready: ./setup.sh    then: ./start_here.sh"
        exit 0
    fi
}

# ---------- editor helper ----------
open_in_editor() {
    local file="$1"
    local ed="${EDITOR:-${VISUAL:-}}"
    if [[ -z "$ed" ]]; then
        if   command -v nano >/dev/null 2>&1; then ed=nano
        elif command -v vim  >/dev/null 2>&1; then ed=vim
        elif command -v vi   >/dev/null 2>&1; then ed=vi
        else
            log_warn "No editor found. Set \$EDITOR or open this file yourself:"
            say  "  $file"
            return 1
        fi
    fi
    log_info "Opening $file in $ed..."
    "$ed" "$file"
}

# ---------- learn walkthrough (4 short screens) ----------
learn_walkthrough() {
    screen "What is Monerosim? (1/4)"
    say "A suite of tools to run Monero networks (miners, users, relays) inside"
    say "Shadow, a discrete-event network simulator. The whole network runs on"
    say "one machine in scaled-up time, with the same simulation_seed in every"
    say "run — so it ${BOLD}aims${NC} to be reproducible, though several known issues"
    say "currently break full bit-for-bit determinism."
    say ""
    say "Useful for protocol research, scaling tests, and reproducing incidents"
    say "without touching real mainnet."
    pause

    screen "The pipeline (2/4)"
    say "  ${BOLD}scenario.yaml${NC} ─▶ ${BOLD}scenario_parser${NC} ─▶ ${BOLD}config.yaml${NC} ─▶ ${BOLD}run_sim.sh${NC} ─▶ Shadow"
    say ""
    say "  ${BOLD}scenario.yaml${NC}  Compact, human-friendly. Range syntax like"
    say "                 user-{001..100}, and can use ${BOLD}auto${NC} for timing fields."
    say ""
    say "  ${BOLD}config.yaml${NC}    Fully-expanded — one entry per agent. The format"
    say "                 the Monerosim binary consumes."
    say ""
    say "  ${BOLD}run_sim.sh${NC}     Runs the ${BOLD}monerosim${NC} binary to translate"
    say "                 config.yaml into shadow_agents.yaml (Shadow's native"
    say "                 format), then launches Shadow on it. Also handles"
    say "                 disk checks, live monitoring, and post-run archiving."
    pause

    screen "auto vs explicit values (3/4)"
    say "Several timing fields accept ${BOLD}auto${NC} — the parser picks safe defaults"
    say "based on agent count and calibration data (so wallets don't starve)."
    say ""
    say "But ${BOLD}every auto field can be set explicitly${NC} if you want exact control:"
    say ""
    say "  ${DIM}# auto-picked:${NC}              ${DIM}# explicit:${NC}"
    say "  activity_start_time: auto      activity_start_time: 18000s"
    say "  transaction_interval: auto     transaction_interval: 600"
    say "  bootstrap_end_time: auto       bootstrap_end_time: 6h"
    say "  start_time_stagger: auto       start_time_stagger: 30s"
    say "  wait_time: auto                wait_time: 25200"
    say ""
    say "${DIM}If you set transaction_interval to a number that's too low for the${NC}"
    say "${DIM}user count, the parser will bump it to the calibrated minimum and${NC}"
    say "${DIM}print a warning. 'auto' just asks for that minimum directly.${NC}"
    pause

    screen "Three ways to author a simulation (4/4)"
    say "  ${BOLD}A)${NC} ${CYAN}AI tool${NC}  — describe it in English; writes scenario.yaml"
    say "              and expands to config.yaml. Slow (~5 min on old GPU)."
    say ""
    say "  ${BOLD}B)${NC} ${CYAN}Scenario${NC} — copy & edit a small commented scenario.yaml,"
    say "              then auto-expand. Best for range+auto-driven setups."
    say ""
    say "  ${BOLD}C)${NC} ${CYAN}Config${NC}   — copy & edit a fully-expanded config.yaml."
    say "              No expand step. Full per-agent control."
    say ""
    say "${DIM}Power-user alternative: scripts/generate_config.py takes CLI flags.${NC}"
    pause "Press Enter to go to the create menu..."
    create_menu
}

# ---------- option A: AI config ----------
run_ai_config() {
    screen "AI config tool"
    say "Launches the AI generator in interactive mode. It asks for LLM"
    say "credentials on first run (saved to ~/.monerosim/ai_config.yaml),"
    say "then prompts you for a description."
    say ""
    say "Output: a ${BOLD}scenario.yaml${NC} + expanded ${BOLD}config.yaml${NC}."
    say ""
    log_warn "Default LLM backend runs on an old GPU — ~5 min per scenario."
    say ""
    read -r -p "Press Enter to launch, or Ctrl-C to cancel... " _
    ./smart_config_tool.sh
    say ""
    log_ok "AI tool finished. Press Enter to return to the menu..."
    read -r _
}

# ---------- option B: scenario template ----------
run_scenario_template() {
    screen "Edit a scenario template"
    say "Copies ${DIM}$SCENARIO_TEMPLATE${NC} to a new name, opens it in"
    say "your editor, then expands it into a runnable config.yaml."
    say ""
    read -r -p "Name for your new scenario (no extension, e.g. 'myrun'): " name
    if [[ -z "$name" ]]; then
        log_err "No name given."
        pause
        return 1
    fi
    local out="test_configs/${name}.scenario.yaml"
    if [[ -e "$out" ]]; then
        log_warn "$out already exists."
        read -r -p "Overwrite? [y/N] " ans
        [[ "$ans" =~ ^[Yy] ]] || { pause; return 1; }
    fi
    cp "$SCENARIO_TEMPLATE" "$out"
    log_ok "Created $out"
    say ""
    say "The template comments explain every field. Tweak agent counts,"
    say "hashrates, durations — or replace ${BOLD}auto${NC} with explicit values."
    pause "Press Enter to open the editor..."
    open_in_editor "$out"

    local expanded="test_configs/${name}.yaml"
    screen "Expand scenario"
    say "Next: expand ${DIM}$out${NC} into ${DIM}$expanded${NC}."
    say ""
    read -r -p "Expand it now? [Y/n] " ans
    if [[ ! "$ans" =~ ^[Nn] ]]; then
        # shellcheck disable=SC1091
        source venv/bin/activate
        if ! python -m scripts.scenario_parser "$out" -o "$expanded"; then
            log_err "Expansion failed. Fix the scenario and re-run:"
            say "  python -m scripts.scenario_parser $out -o $expanded"
            pause
            return 1
        fi
        log_ok "Expanded → $expanded"
        offer_run "$expanded"
    else
        say ""
        log_info "When ready:"
        say  "  python -m scripts.scenario_parser $out -o $expanded"
        say  "  ./run_sim.sh --config $expanded"
        pause
    fi
}

# ---------- option C: config template ----------
run_config_template() {
    screen "Edit a config template"
    say "Copies ${DIM}$CONFIG_TEMPLATE${NC} to a new name and opens it in"
    say "your editor. No expand step — you edit the final config directly."
    say ""
    read -r -p "Name for your new config (no extension, e.g. 'myrun'): " name
    if [[ -z "$name" ]]; then
        log_err "No name given."
        pause
        return 1
    fi
    local out="test_configs/${name}.yaml"
    if [[ -e "$out" ]]; then
        log_warn "$out already exists."
        read -r -p "Overwrite? [y/N] " ans
        [[ "$ans" =~ ^[Yy] ]] || { pause; return 1; }
    fi
    cp "$CONFIG_TEMPLATE" "$out"
    log_ok "Created $out"
    pause "Press Enter to open the editor..."
    open_in_editor "$out"
    offer_run "$out"
}

# ---------- run helper ----------
offer_run() {
    local cfg="$1"
    screen "Run the simulation"
    say "Command: ${DIM}./run_sim.sh --config $cfg${NC}"
    say ""
    read -r -p "Launch it now? [y/N] " ans
    if [[ "$ans" =~ ^[Yy] ]]; then
        ./run_sim.sh --config "$cfg"
        say ""
        log_ok "Simulation finished. Press Enter to return to the menu..."
        read -r _
    else
        say ""
        log_info "When ready: ./run_sim.sh --config $cfg"
        pause
    fi
}

# ---------- archive lister (shared by prune, delete and analysis menus) ----------
# One lister (scripts/run_dirs.py list) for all three: it honours
# $MONEROSIM_ARCHIVE_BASE, follows --zfs-scratch symlinks, and reports each
# run's state and the size of the resolved target. Fills parallel arrays
# AR_ID AR_STATE AR_SIZE AR_PATH AR_TARGET; $1 is the sort (name|size).
_human_size() {
    awk -v s="$1" 'BEGIN {
        if (s >= 1099511627776)   printf "%.1fT", s/1099511627776
        else if (s >= 1073741824) printf "%.1fG", s/1073741824
        else if (s >= 1048576)    printf "%.0fM", s/1048576
        else                      printf "%dK", s/1024 }'
}

load_archived_runs() {
    AR_ID=(); AR_STATE=(); AR_SIZE=(); AR_PATH=(); AR_TARGET=()
    local id state size path target
    while IFS=$'\t' read -r id state size path target; do
        [[ -n "$id" ]] || continue
        AR_ID+=("$id"); AR_STATE+=("$state"); AR_SIZE+=("$size")
        AR_PATH+=("$path"); AR_TARGET+=("$target")
    done < <(python3 scripts/run_dirs.py list --base "$(run_dir_archive_base)" --sort "${1:-name}" </dev/null 2>/dev/null)
}

# Print the numbered list (live runs get "--": they cannot be selected) and
# fill SEL_PATH / SEL_TARGET / SEL_SIZE / SEL_ID with the selectable runs, in
# the order shown. Needs load_archived_runs first.
show_archived_runs() {
    SEL_ID=(); SEL_PATH=(); SEL_TARGET=(); SEL_SIZE=()
    say "${BOLD}#  Size      State       Archive${NC}"
    local i=1 k
    for k in "${!AR_ID[@]}"; do
        local note=""
        [[ "${AR_PATH[$k]}" != "${AR_TARGET[$k]}" ]] && note="  ${DIM}-> ${AR_TARGET[$k]}${NC}"
        if [[ "${AR_STATE[$k]}" == "live" ]]; then
            printf "%-2s %-9s ${RED}%-11s${NC} %s%b\n" "--" "$(_human_size "${AR_SIZE[$k]}")" "live" "${AR_ID[$k]}" "$note"
            continue
        fi
        SEL_ID+=("${AR_ID[$k]}"); SEL_PATH+=("${AR_PATH[$k]}")
        SEL_TARGET+=("${AR_TARGET[$k]}"); SEL_SIZE+=("${AR_SIZE[$k]}")
        printf "%-2d %-9s %-11s %s%b\n" "$i" "$(_human_size "${AR_SIZE[$k]}")" "${AR_STATE[$k]}" "${AR_ID[$k]}" "$note"
        i=$((i + 1))
    done
}

# Turn the "Selection:" answer in $1 into CHOSEN (indices into SEL_*).
parse_archive_selection() {
    CHOSEN=()
    local sel="$1" p
    case "${sel,,}" in
        m|"") return ;;
        all)  CHOSEN=("${!SEL_PATH[@]}") ;;
        *)
            local -a parts
            IFS=',' read -ra parts <<< "$sel"
            for p in "${parts[@]}"; do
                p="${p// /}"
                if [[ "$p" =~ ^[0-9]+$ ]] && (( p >= 1 && p <= ${#SEL_PATH[@]} )); then
                    CHOSEN+=("$((p - 1))")
                else
                    log_warn "Skipping invalid or live entry: $p"
                fi
            done
            ;;
    esac
}

# ---------- prune archived runs ----------
# A typical 1k-host run produces ~150 GB of per-host stdout in shadow.data/hosts/.
# scripts/prune_archives.sh trims each archive down to the small files plus a
# handful of representative hosts (~1.5 GB), enough to compare wall-time / RAM
# against future runs without keeping the full per-host log set.
run_prune_archives() {
    screen "Prune archived runs"

    log_info "Scanning archive sizes..."
    load_archived_runs size
    if [[ ${#AR_ID[@]} -eq 0 ]]; then
        log_warn "No archives in $(run_dir_archive_base)/."
        pause
        return
    fi

    screen "Prune archived runs"
    show_archived_runs
    say ""
    say "${BOLD}What pruning does${NC} (per archive selected):"
    say "  ${DIM}KEEPS${NC}  small files: summary.txt, configs, logs, monitoring/,"
    say "         blockchain/, transaction_registry/, sim-stats.json"
    say "  ${DIM}KEEPS${NC}  sample hosts: miner-001, relay-001, miner-distributor,"
    say "         simulation-monitor, dnsserver"
    say "  ${DIM}KEEPS${NC}  top-4 tx-sending users + 3 failed-user samples + any"
    say "         user whose wallet-rpc died (auto-detected from summary.txt)"
    say "  ${DIM}DROPS${NC}  every other host's directory in ${DIM}daemon_logs/${NC} and"
    say "         ${DIM}shadow.data/hosts/${NC} — the bulk of the per-host stdout"
    say ""
    say "Per-host stdout typically dominates archive size (often >99%). A 1k-host"
    say "run shrinks from ~150 GB to ~1.5 GB. Enough left to compare wall-time,"
    say "RAM, and Shadow stats against future runs; not enough to forensically"
    say "debug an arbitrary user. Operation is destructive — original full data"
    say "is gone after this. Use ${DIM}scripts/prune_archives.sh --dry-run <dir>${NC} to"
    say "preview, or ${DIM}--keep user-042,user-099${NC} to retain specific users."
    say ""
    say "Enter a comma-separated list of numbers (e.g. ${DIM}1,3,5${NC}),"
    say "or ${BOLD}all${NC} to prune every archive, or ${BOLD}M${NC} to go back."
    say ""
    read -r -p "Selection: " sel

    parse_archive_selection "$sel"
    local -a chosen=("${CHOSEN[@]}")

    if [[ ${#chosen[@]} -eq 0 ]]; then
        log_warn "Nothing selected."
        pause
        return
    fi

    say ""
    say "Will prune ${BOLD}${#chosen[@]}${NC} archive(s):"
    for c in "${chosen[@]}"; do say "  ${SEL_ID[$c]}"; done
    say ""
    read -r -p "Proceed? [y/N] " ans
    if [[ ! "$ans" =~ ^[Yy] ]]; then
        log_info "Cancelled."
        pause
        return
    fi

    local before_total=0 after_total=0
    for c in "${chosen[@]}"; do
        local target="${SEL_TARGET[$c]}"
        before_total=$((before_total + ${SEL_SIZE[$c]}))
        say ""
        log_info "Pruning ${SEL_ID[$c]}..."
        # The resolved target, not the link: find/rm in prune_archives.sh must
        # not stop at a --zfs-scratch symlink.
        if scripts/prune_archives.sh "$target"; then
            local after
            after=$(du -sb "$target" 2>/dev/null | awk '{print $1}')
            after_total=$((after_total + ${after:-0}))
            log_ok "Done."
        else
            # Refused (live, failed before launch, no summary.txt) or failed:
            # its own message is above. The other selections still get their turn.
            log_err "${SEL_ID[$c]} was not pruned (see above)."
            after_total=$((after_total + ${SEL_SIZE[$c]}))
        fi
    done

    say ""
    hr
    if (( before_total > 0 )); then
        local saved=$((before_total - after_total))
        printf "Total: %.1fG -> %.1fG (saved %.1fG)\n" \
            "$(echo "$before_total / 1073741824" | bc -l)" \
            "$(echo "$after_total / 1073741824" | bc -l)" \
            "$(echo "$saved / 1073741824" | bc -l)"
    fi
    pause
}

# ---------- delete archived runs ----------
# rm -rf the entire selected archive directories. Unlike prune, this drops
# the small files too (summary.txt, configs, sim-stats) — use only when you
# don't need any record of the run. Requires typing DELETE to confirm.
run_delete_archives() {
    screen "Delete archived runs"

    log_info "Scanning archive sizes..."
    load_archived_runs size
    if [[ ${#AR_ID[@]} -eq 0 ]]; then
        log_warn "No archives in $(run_dir_archive_base)/."
        pause
        return
    fi

    screen "Delete archived runs"
    show_archived_runs
    say ""
    say "${BOLD}${RED}DESTRUCTIVE — rm -rf the entire archive dir.${NC}"
    say "Drops everything: summary.txt, configs, blockchain/, monitoring/,"
    say "shadow.data/, daemon_logs/. No recovery. Use ${BOLD}P)${NC} prune instead"
    say "if you want to keep the small diagnostic files. Live runs (--) cannot"
    say "be selected; a --zfs-scratch run (-> pool path) loses its pool data and link."
    say ""
    say "Enter a comma-separated list of numbers (e.g. ${DIM}1,3,5${NC}),"
    say "or ${BOLD}all${NC} to delete every archive, or ${BOLD}M${NC} to go back."
    say ""
    read -r -p "Selection: " sel

    parse_archive_selection "$sel"
    local -a chosen=("${CHOSEN[@]}")

    if [[ ${#chosen[@]} -eq 0 ]]; then
        log_warn "Nothing selected."
        pause
        return
    fi

    # Total size of what will really be freed (the resolved targets).
    local before_total=0 c
    for c in "${chosen[@]}"; do
        before_total=$((before_total + ${SEL_SIZE[$c]}))
    done
    local before_h
    before_h=$(_human_size "$before_total")

    say ""
    say "Will ${BOLD}${RED}DELETE${NC} ${BOLD}${#chosen[@]}${NC} archive(s), freeing ${BOLD}${before_h}${NC}:"
    for c in "${chosen[@]}"; do
        say "  ${RED}rm -rf${NC} ${SEL_TARGET[$c]}"
        [[ "${SEL_PATH[$c]}" != "${SEL_TARGET[$c]}" ]] && say "  ${RED}rm${NC}    ${SEL_PATH[$c]} (link)"
    done
    say ""
    say "${BOLD}${RED}This cannot be undone.${NC}"
    read -r -p "Type ${BOLD}DELETE${NC} (uppercase) to confirm, anything else to cancel: " ans
    if [[ "$ans" != "DELETE" ]]; then
        log_info "Cancelled."
        pause
        return
    fi

    local deleted=0 freed=0 link target
    for c in "${chosen[@]}"; do
        say ""
        log_info "Deleting ${SEL_ID[$c]}..."
        link="${SEL_PATH[$c]}"
        target="${SEL_TARGET[$c]}"
        # The run may have gone live since the list was drawn.
        if [[ "$(run_dir_state "$link")" == "live" ]]; then
            log_warn "${SEL_ID[$c]} is live now; skipping."
            continue
        fi
        # Never rm a target that is / or the archive base itself.
        if [[ -z "$target" || "$target" == "/" || "$target" == "$(realpath -m -- "$(run_dir_archive_base)")" ]]; then
            log_err "Refusing to delete suspicious target '$target'. Skipping rest."
            break
        fi
        if rm -rf -- "${target:?}" && { [[ ! -L "$link" ]] || rm -f -- "$link"; }; then
            deleted=$((deleted + 1))
            freed=$((freed + ${SEL_SIZE[$c]}))
            log_ok "Done."
        else
            log_err "rm failed for ${SEL_ID[$c]}. Skipping rest."
            break
        fi
    done

    say ""
    hr
    say "Deleted ${BOLD}${deleted}${NC} of ${#chosen[@]} archive(s), freed ${BOLD}$(_human_size "$freed")${NC}."
    pause
}

# ---------- rust analysis pipeline (tx-analyzer) ----------
# tx-analyzer is the Rust analysis CLI built alongside monerosim. It reads
# bitmonero.log files + Shadow metadata and produces JSON/text reports on
# tx propagation, spy-node vulnerability, resilience, dandelion, bandwidth,
# upgrade impact, etc. Source: src/bin/tx_analyzer.rs + src/analysis/.
run_rust_analysis() {
    screen "Rust analysis pipeline (tx-analyzer)"

    local bin="./target/release/tx-analyzer"
    if [[ ! -x "$bin" ]]; then
        log_err "tx-analyzer binary not found at $bin."
        say "Build it with: ${DIM}cargo build --release${NC}"
        pause
        return
    fi

    say "Reads daemon logs + Shadow metadata and writes reports to an"
    say "${DIM}analysis_output/${NC} directory inside the chosen run."
    say ""

    # ----- pick a target run -----
    local -a targets=()
    local -a labels=()

    load_archived_runs name
    local k
    for k in "${!AR_ID[@]}"; do
        targets+=("${AR_PATH[$k]}")
        labels+=("${AR_ID[$k]}  (${AR_STATE[$k]})")
    done

    if [[ ${#targets[@]} -eq 0 ]]; then
        log_warn "No entries in $(run_dir_archive_base)/."
        say "Run a simulation first, then come back."
        pause
        return
    fi

    say "${BOLD}Pick a run to analyze${NC} (newest first):"
    say ""
    local i=1
    for label in "${labels[@]}"; do
        printf "  %2d) %s\n" "$i" "$label"
        i=$((i + 1))
    done
    say ""
    say "  ${BOLD}M)${NC} Back"
    say ""
    read -r -p "Selection: " sel
    case "${sel,,}" in
        m|"") return ;;
    esac
    if ! [[ "$sel" =~ ^[0-9]+$ ]] || (( sel < 1 || sel > ${#targets[@]} )); then
        log_err "Invalid selection."
        pause
        return
    fi

    local target="${targets[$((sel - 1))]}"
    local data_dir log_dir out_dir
    data_dir="$target/shadow.data"
    out_dir="$target/analysis_output"
    if [[ "$(run_dir_state "$target")" == "live" ]] && [[ ! -d "$target/daemon_logs" ]]; then
        # Live run: daemon logs are still in the /tmp namespace breadcrumbed
        # by run_sim.sh. Export it so tx-analyzer's env-based defaults
        # (--log-dir omitted, --shared-dir default) resolve to this run.
        if [[ -f "$target/shadow_output/run_env.sh" ]]; then
            # shellcheck source=/dev/null
            source "$target/shadow_output/run_env.sh"
            export MONEROSIM_DAEMON_DATA_DIR MONEROSIM_SHARED_DIR
        fi
        log_dir=""
    else
        log_dir="$target/daemon_logs"
    fi
    if [[ ! -d "$data_dir" ]] || { [[ -n "$log_dir" ]] && [[ ! -d "$log_dir" ]]; }; then
        log_err "Run missing shadow.data/ or daemon_logs/ — not started yet, pruned, or --no-archive?"
        pause
        return
    fi

    # ----- pick which analysis to run -----
    screen "Rust analysis pipeline — choose analysis"
    say "Run on: ${DIM}${target##*/}${NC}"
    say ""
    say "  ${BOLD}1)${NC} ${BOLD}full${NC}             — spy-node + propagation + resilience (default)"
    say "  ${BOLD}2)${NC} summary          — quick stats only"
    say "  ${BOLD}3)${NC} propagation      — tx propagation timing"
    say "  ${BOLD}4)${NC} spy-node         — spy-node vulnerability"
    say "  ${BOLD}5)${NC} resilience       — network resilience"
    say "  ${BOLD}6)${NC} dandelion        — Dandelion++ stem-path privacy"
    say "  ${BOLD}7)${NC} network-graph    — P2P topology / connection patterns"
    say "  ${BOLD}8)${NC} bandwidth        — per-host bandwidth and data usage"
    say "  ${BOLD}9)${NC} upgrade-analysis — pre/post-upgrade metric comparison"
    say " ${BOLD}10)${NC} tx-relay-v2      — TX relay v2 (PR #9933) behavior"
    say ""
    say "  ${BOLD}M)${NC} Back"
    say ""
    read -r -p "Choose [1-10/M, default 1]: " sub
    local cmd
    case "${sub,,}" in
        ""|1)  cmd="full" ;;
        2)     cmd="summary" ;;
        3)     cmd="propagation" ;;
        4)     cmd="spy-node" ;;
        5)     cmd="resilience" ;;
        6)     cmd="dandelion" ;;
        7)     cmd="network-graph" ;;
        8)     cmd="bandwidth" ;;
        9)     cmd="upgrade-analysis" ;;
        10)    cmd="tx-relay-v2" ;;
        m)     return ;;
        *)     log_err "Invalid selection."; pause; return ;;
    esac

    # ----- run it -----
    local -a args=(--run-dir "$target" --data-dir "$data_dir" --output "$out_dir")
    [[ -n "$log_dir" ]] && args+=(--log-dir "$log_dir")
    args+=("$cmd")

    screen "Rust analysis pipeline — running"
    say "Command:"
    say "  ${DIM}$bin ${args[*]}${NC}"
    say ""
    if "$bin" "${args[@]}"; then
        say ""
        log_ok "Analysis complete."
        say "Output: ${BOLD}$out_dir/${NC}"
    else
        local rc=$?
        say ""
        log_err "tx-analyzer exited with code $rc."
    fi
    pause
}

# ---------- re-run setup.sh ----------
# Wraps ./setup.sh — the first-time / full-reinstall installer. Heavy; checks
# apt deps, builds Shadow + Monero + monerosim from source, sets up venv.
# is_installed() already auto-prompts setup at startup if anything's missing,
# so this entry is for users who want to redo it (e.g. after a clean OS image,
# corrupted venv, or to install --full-monero patches).
run_setup_again() {
    screen "Re-run setup.sh (full install)"
    say "${BOLD}When to use this${NC}"
    say "  • First time on a new machine and the wizard didn't auto-prompt"
    say "  • Your install looks broken (missing binaries, busted venv)"
    say "  • You want to recompile Monero from scratch with patches applied"
    say ""
    say "${BOLD}What it does${NC}"
    say "  • Checks system packages (apt), Rust ≥1.82, Python ≥3.10"
    say "  • Builds Shadow simulator from sibling_repos/shadowformonero"
    say "  • Builds Monero daemon + wallet from sibling_repos/monero"
    say "  • Builds the Rust monerosim binary"
    say "  • Recreates the Python venv"
    say "  • Installs everything to ${DIM}~/.monerosim/${NC}"
    say ""
    log_warn "Takes 30-60 minutes on a typical laptop. Don't close the terminal."
    say ""
    say "${BOLD}Pick a mode${NC}"
    say "  ${BOLD}1)${NC} Normal     — skips Monero rebuild if binaries already exist"
    say "  ${BOLD}2)${NC} Full       — forces Monero recompile (${DIM}--full-monero-compile${NC})"
    say "  ${BOLD}3)${NC} Clean      — wipes ${DIM}venv/, shadow_output/, target/${NC} and starts over (${DIM}--clean${NC})"
    say "  ${BOLD}M)${NC} Back"
    say ""
    read -r -p "Choose [1/2/3/M]: " mode
    local -a flags=()
    case "${mode^^}" in
        ""|1) ;;
        2)    flags+=(--full-monero-compile) ;;
        3)
            log_warn "${BOLD}Clean mode wipes venv/, shadow_output/, and target/${NC} — it does not touch ${DIM}~/.monerosim/${NC} or your installed binaries."
            read -r -p "Are you sure? [y/N] " ans
            [[ "$ans" =~ ^[Yy] ]] || { log_info "Cancelled."; pause; return; }
            flags+=(--clean)
            ;;
        M)    return ;;
        *)    log_err "Invalid choice."; pause; return ;;
    esac
    say ""
    log_info "Launching: ${DIM}./setup.sh ${flags[*]}${NC}"
    say ""
    if ./setup.sh "${flags[@]}"; then
        say ""
        log_ok "Setup finished."
    else
        local rc=$?
        say ""
        log_err "setup.sh exited with code $rc. Scroll up for the failing step."
    fi
    pause
}

# ---------- update / rebuild ----------
# Wraps ./update.sh — light maintenance: git pull on monerosim (and optionally
# the sister repos shadowformonero + monero), with an optional rebuild step.
# Doesn't touch apt deps or recreate the venv. Use this for ongoing upkeep.
run_update() {
    screen "Update repos & rebuild"
    say "${BOLD}When to use this${NC}"
    say "  • You've been using monerosim a while and want the latest fixes"
    say "  • A coworker pushed changes you want to pull in"
    say "  • You changed the Rust source and need to rebuild monerosim"
    say ""
    say "${BOLD}What it does${NC}"
    say "  • Runs ${DIM}git pull${NC} on monerosim (and on sister repos if you pick that)"
    say "  • Optionally rebuilds binaries that changed (Rust, Shadow, Monero)"
    say "  • Skips dep checks and venv setup — those are setup.sh's job"
    say ""
    say "${DIM}If git finds local uncommitted changes it will offer to stash them.${NC}"
    say ""
    say "${BOLD}Pick a mode${NC}"
    say "  ${BOLD}1)${NC} Quick       — pull monerosim only, no rebuild   ${DIM}(seconds)${NC}"
    say "  ${BOLD}2)${NC} Quick + build — pull monerosim, rebuild Rust binary  ${DIM}(~1 min)${NC}"
    say "  ${BOLD}3)${NC} Pull all    — pull monerosim + Shadow + Monero, no rebuild   ${DIM}(seconds)${NC}"
    say "  ${BOLD}4)${NC} Full update — pull all + rebuild every changed binary  ${DIM}(10-30+ min)${NC}"
    say "  ${BOLD}M)${NC} Back"
    say ""
    read -r -p "Choose [1/2/3/4/M]: " mode
    local -a flags=()
    case "${mode^^}" in
        ""|1) ;;
        2)    flags+=(--rebuild) ;;
        3)    flags+=(--all) ;;
        4)    flags+=(--all --rebuild) ;;
        M)    return ;;
        *)    log_err "Invalid choice."; pause; return ;;
    esac
    say ""
    log_info "Launching: ${DIM}./update.sh ${flags[*]}${NC}"
    say ""
    if ./update.sh "${flags[@]}"; then
        say ""
        log_ok "Update finished."
    else
        local rc=$?
        say ""
        log_err "update.sh exited with code $rc. Scroll up for details."
    fi
    pause
}

# ---------- advanced menu ----------
advanced_menu() {
    while true; do
        screen "Advanced tools"
        say "  ${BOLD}R)${NC} Run Rust analysis pipeline on a sim run (tx-analyzer)"
        say "  ${BOLD}P)${NC} Prune archived runs (free disk space, keep diagnostics)"
        say "  ${BOLD}D)${NC} Delete archived runs (rm -rf, irreversible)"
        say "  ${BOLD}U)${NC} Update repos & rebuild  ${DIM}(git pull + optional rebuild)${NC}"
        say "  ${BOLD}S)${NC} Re-run setup.sh         ${DIM}(full reinstall, 30-60 min)${NC}"
        say "  ${BOLD}M)${NC} Back to main menu"
        say ""
        read -r -p "Choose [R/P/D/U/S/M]: " choice
        case "${choice^^}" in
            R)    run_rust_analysis ;;
            P)    run_prune_archives ;;
            D)    run_delete_archives ;;
            U)    run_update ;;
            S)    run_setup_again ;;
            M|"") return ;;
            *)    log_warn "Please choose R, P, D, U, S, or M."; sleep 1 ;;
        esac
    done
}

# ---------- create menu (A/B/C) ----------
create_menu() {
    while true; do
        screen "Create a simulation"
        say "  ${BOLD}A)${NC} AI tool — describe in English (slow, ~5 min)"
        say "  ${BOLD}B)${NC} Edit a scenario template (compact; auto-expand)"
        say "  ${BOLD}C)${NC} Edit a config template (one entry per agent)"
        say "  ${BOLD}M)${NC} Back to main menu"
        say ""
        read -r -p "Choose [A/B/C/M]: " choice
        case "${choice^^}" in
            A) run_ai_config ;;
            B) run_scenario_template ;;
            C) run_config_template ;;
            M|"") return ;;
            *)   log_warn "Please choose A, B, C, or M."; sleep 1 ;;
        esac
    done
}

# ---------- top menu ----------
top_menu() {
    while true; do
        screen "Monerosim"
        say "Run Monero networks inside a discrete-event simulator."
        say ""
        say "  ${BOLD}L)${NC} Learn how it works (~2 min walkthrough)"
        say "  ${BOLD}C)${NC} Create a simulation now"
        say "  ${BOLD}A)${NC} Advanced tools (prune archives, etc.)"
        say "  ${BOLD}Q)${NC} Quit"
        say ""
        say "${DIM}Skip-the-docs wizard. Power users: see QUICKSTART.md, or call"
        say "./run_sim.sh / scenario_parser.py / generate_config.py direct.${NC}"
        say ""
        read -r -p "Choose [L/C/A/Q]: " choice
        case "${choice^^}" in
            L) learn_walkthrough ;;
            C) create_menu ;;
            A) advanced_menu ;;
            Q|"") say "OK, exiting. Run ./start_here.sh anytime."; return ;;
            *)   log_warn "Please choose L, C, A, or Q."; sleep 1 ;;
        esac
    done
}

# ---------- entry point ----------
# Only when executed, not when sourced (scripts/test_wizard_archives.sh
# sources this file to call the menu functions directly).
if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
    if ! is_installed; then
        prompt_run_setup
    fi

    top_menu
fi
