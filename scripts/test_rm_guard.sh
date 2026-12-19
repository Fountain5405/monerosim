#!/usr/bin/env bash
# test_rm_guard.sh - static check of every shell file in scripts/ and the repo
# root: a recursive rm whose path starts with a variable must use "${VAR:?}",
# so an empty variable aborts instead of expanding to "rm -rf /*"; and a
# variable assigned from mktemp must be checked ("|| exit 1" or the like),
# so a failed mktemp cannot leave it empty.
#
# Usage: ./scripts/test_rm_guard.sh [file...]   (default: scripts/*.sh and ./*.sh)
set -uo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO" || exit 1
if [[ $# -gt 0 ]]; then files=("$@"); else files=(./*.sh scripts/*.sh); fi

# Allow-list: "<file>:<text the line contains>". Only for lines where the
# variable cannot be empty or the rm is not a command. Justify each entry.
ALLOW=(
    # A log message telling the user what to remove by hand, not a command.
    "./run_sim.sh:Remember to 'rm -rf \${RUN_TMP_DIR:-"
)

out=$(ALLOW_LIST="$(printf '%s\n' "${ALLOW[@]}")" perl -e '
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
            if ($l =~ /=\$\(mktemp\b/ && $l !~ /\|\|/) {
                print "$f:$start: mktemp result is not checked: $l\n"; $bad++;
            }
            my $rest = $l;
            while ($rest =~ /\brm\s+(?:-[a-zA-Z]+\s+)*-[a-zA-Z]*[rR][a-zA-Z]*\s+(.*)$/) {
                $rest = $1;
                my ($args) = split /;|&&|\|/, $rest;     # this rm command only
                $args //= "";
                while ($args =~ /(?:^|\s)["\x27]?\$\{?(\w++)(?!:\?)/g) {
                    print "$f:$start: recursive remove of \$$1 without :? -- $l\n"; $bad++;
                }
            }
        }
    }
    exit($bad ? 1 : 0);
' "${files[@]}"); rc=$?
if [[ $rc -ne 0 ]]; then
    echo "$out"
    echo "FAIL: $(printf '%s\n' "$out" | wc -l) unguarded rm -r / mktemp line(s)"
    exit 1
fi
echo "PASS: no unguarded rm -r or mktemp in ${#files[@]} shell files"
