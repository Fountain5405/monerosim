#!/usr/bin/env bash
# test_rm_guard.sh - static check of every shell file in scripts/ and the repo
# root: a recursive rm whose path starts with a variable must use "${VAR:?}",
# so an empty variable aborts instead of expanding to "rm -rf /*"; and a
# variable assigned from mktemp must be checked ("|| exit 1" or the like),
# so a failed mktemp cannot leave it empty. "local T=$(mktemp)" is never
# checked: the status is that of `local`. Every variable in the path counts,
# not only the first: with SUB empty, "${T:?}/$SUB" removes T itself. The same
# goes for `find <path> ... -delete`, `-exec rm -r` and `| xargs rm -r`, and for
# `cd <path>` followed on the same line by `rm -r *`: `cd ""` succeeds and stays.
# Not seen: a handler that does not exit ("T=$(mktemp) || echo warn"). studies/ belongs to the study agents and
# is not scanned. Before the scan, the rules are tried on known bad and good lines.
#
# Usage: ./scripts/test_rm_guard.sh [file...]   (default: scripts/*.sh and ./*.sh)
set -uo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO" || exit 1
if [[ $# -gt 0 ]]; then files=("$@"); else
    # Not this file: it holds the bad samples below.
    files=(); for f in ./*.sh scripts/*.sh; do [[ "$f" == scripts/test_rm_guard.sh ]] || files+=("$f"); done
fi

# Allow-list: "<file>:<text the line contains>". Only for lines where the
# variable cannot be empty or the rm is not a command. Justify each entry.
ALLOW=(
    # A log message telling the user what to remove by hand, not a command.
    "./run_sim.sh:Remember to 'rm -rf \${RUN_TMP_DIR:-"
    # Prompt text; the variables are colours.
    "./start_here.sh:rm -rf the entire archive dir."
)

scan() { ALLOW_LIST="$(printf '%s\n' "${ALLOW[@]}")" perl -e '
    my @allow = grep { length } split /\n/, $ENV{ALLOW_LIST};
    my $bad = 0;
    for my $f (@ARGV) {
        open(my $fh, "<", $f) or die "$f: $!";
        my ($n, $buf, $start) = (0, "", 0);
        while (my $line = <$fh>) {
            $n++; chomp $line;
            $start = $n if $buf eq "";
            if ($line =~ s/\\$//) { $buf .= $line . " "; next; }   # join continuations
            my $l = $buf . $line; $buf = "";
            next if $l =~ /^\s*#/;
            next if grep { my ($af, $at) = split /:/, $_, 2; $af eq $f && index($l, $at) >= 0 } @allow;
            # The assignment itself must be followed by || (and not by "|| true"),
            # or be an if condition.
            while ($l =~ /(\b(?:(?:el)?if|while|until)\s+!?\s*)?(\b(?:local|declare|typeset|export|readonly)\s+(?:-\w+\s+)*)?\w+="?(\$\((?:[^()]|(?3))*\)|`[^`]*`)"?(\s*\|\|(?!\s*(?:true\b|:)))?/g) {
                my ($if, $decl, $sub, $or) = ($1, $2, $3, $4);
                next unless $sub =~ /(?:^\$\(|^`|&&|;)\s*(?:(?:\w+=\S*|command)\s+)*mktemp\b/;
                next if !$decl && ($or || $if);
                print "$f:$start: mktemp result is not checked: $l\n"; $bad++;
            }
            # Matched in steps, each pass over the line once: a single pattern
            # backtracks badly on long lines.
            for my $cmd (split /;|&&|\|/, $l) {
                next unless $cmd =~ /\bfind\s+(.*)/;
                my $tail = $1;
                next unless $tail =~ /\s(?:-delete\b|-exec(?:dir)?\s+(?:sudo\s+)?\S*\brm\s+(?:-\S+\s+)*-(?:\w*[rR]|-recursive))/;
                my ($path) = $tail =~ /^(.*?)\s-/ or next;
                while ($path =~ /\$\{?(\w++)(?!:\?)/g) {
                    print "$f:$start: find deletes under \$$1 without :? -- $l\n"; $bad++;
                }
            }
            for my $cmd (split /;|&&/, $l) {                       # pipelines whole
                next unless $cmd =~ /\bfind\s+(.*)/;
                my ($head, $args) = split /\|\s*xargs\s/, $1, 2;
                next unless defined $args && $args =~ /\brm\s+(?:-\S+\s+)*-(?:\w*[rR]|-recursive)/;
                my ($path) = split /\s-|\|/, $head;
                while (($path // "") =~ /\$\{?(\w++)(?!:\?)/g) {
                    print "$f:$start: find deletes under \$$1 without :? -- $l\n"; $bad++;
                }
            }
            my $last = -1;                     # where the last "rm -r *" starts
            $last = $-[0] while $l =~ /\brm\s+(?:-[-a-zA-Z]+\s+)*(?:-[a-zA-Z]*[rR][a-zA-Z]*|--recursive)\s+(?:[^;&|\s]+\s+)*(?:\.\/)?\.?\*/g;
            while ($last >= 0 && $l =~ /\bcd\s+("[^"]*"|[^\s;&|]+)/g) {
                last if pos($l) > $last;
                my $dir = $1;
                if ($dir =~ /\$\{?(\w++)(?!:\?)/) {
                    print "$f:$start: recursive remove after cd to \$$1 without :? -- $l\n"; $bad++;
                }
            }
            my $rest = $l;
            while ($rest =~ /\brm\s+(?:-[-a-zA-Z]+\s+)*(?:-[a-zA-Z]*[rR][a-zA-Z]*|--recursive)\s+(.*)$/) {
                $rest = $1;
                my ($args) = split /;|&&|\|/, $rest;     # this rm command only
                $args //= "";
                while ($args =~ /\$\{?(\w++|[@*])(?!:\?)/g) {
                    print "$f:$start: recursive remove of \$$1 without :? -- $l\n"; $bad++;
                }
            }
        }
    }
    exit($bad ? 1 : 0);
' "$@"; }

# --- the rules themselves
T=$(mktemp -d) || { echo "mktemp failed" >&2; exit 1; }
trap 'rm -rf "${T:?}"' EXIT
cat > "$T/bad.sh" <<'BAD'
T=$(mktemp -d)
local T=$(mktemp -d) || exit 1
U="$(mktemp -d)"
V=$(mktemp -d); W=$V || true
rm -rf "$T"
rm -rf "$T"/*
rm -rf "${T:?}/$SUB"
rm -rf /tmp/x/"$U"
rm --recursive --force "$U"/*
rm -f --recursive "$U"
find "$U"/ -mindepth 1 -delete
find "$U" -mindepth 1 -exec rm -rf {} +
find "$U" -mindepth 1 -execdir rm -r {} \;
rm -rf "$@"
rm -rf /tmp/x/$*
T=`mktemp -d`
if [[ -n x ]]; then T=$(mktemp -d); fi
T=$(cd /tmp && mktemp -d)
T=$(mktemp -d) || true
find "$U" -exec /bin/rm -rf {} +
find "$U" -exec sudo rm -rf {} +
find "$U" -type f | xargs rm -rf
find "$U" -print0 | xargs -0 rm -rf --
T=$(TMPDIR=/x mktemp -d)
T=$(command mktemp -d)
cd "$U" && rm -rf ./*
cd "$U"; rm -rf *
BAD
cat > "$T/good.sh" <<'GOOD'
T=$(mktemp -d) || exit 1
U="$(mktemp "${TMPDIR:-/tmp}/x.XXXX")" || { echo failed; exit 1; }
if ! V=$(mktemp -d); then exit 1; fi
rm -rf "${T:?}" "${U:?}"/*
rm -rf "${T:?}/${SUB:?}"
rm -f "$U"
find "${T:?}" -name x -delete
find "$T" -name x | wc -l
find "${T:?}" -name x -exec rm -rf {} +
find "$T" -name x -exec grep -l foo {} +
T=`mktemp -d` || exit 1
T=$(cd /tmp && mktemp -d) || return 1
elif T=$(mktemp -d); then
while ! T=$(mktemp -d); do
cd "${U:?}" && rm -rf ./*
find "${U:?}" -print0 | xargs -0 rm -rf --
GOOD
bad_lines=$(wc -l < "$T/bad.sh"); flagged=$(scan "$T/bad.sh" | cut -d: -f2 | sort -u | wc -l)
[[ "$flagged" -eq "$bad_lines" ]] || { echo "FAIL: the rules catch $flagged of $bad_lines bad lines:"; scan "$T/bad.sh"; exit 1; }
out=$(scan "$T/good.sh") || { echo "FAIL: the rules flag good lines:"; echo "$out"; exit 1; }

out=$(scan "${files[@]}"); rc=$?
if [[ $rc -ne 0 ]]; then
    echo "$out"
    echo "FAIL: $(printf '%s\n' "$out" | wc -l) unguarded rm -r / mktemp line(s)"
    exit 1
fi
echo "PASS: no unguarded rm -r or mktemp in ${#files[@]} shell files"
