#!/bin/sh
#
# Differential rendering test: does this tree draw exactly what a reference tree draws, after long runs?
#
# make regress replays ~256 frames, which never reaches the copy loop's rare paths (the bitmap ring wrap first happens
# after ~1100 frames of diagonal scrolling).  This drives both trees with -DSTICK_DIAGONALS for n frames each, freezes
# them there with -DAUTOPILOT, and compares the exit screenshots, so any refactor of the copy or scroll code can be
# checked against the tree before it.
#
# The reference is a directory or a git revision.  A revision is exported with git archive, so it has to be one that
# already has -DSTICK_DIAGONALS.
#
# Neither side is built with -DDEVELOP: the point is rendering, and an older tree's overruns would jam it.
#
# usage: tools/difftest.sh <reference-dir-or-git-rev> [outdir]
# env:   ACME_BIN, X64SC, FRAMES (the stop frames), JOBS (default all cores)

set -e

REF=${1:?usage: tools/difftest.sh <reference-dir-or-git-rev> [outdir]}
OUT=${2:-build/difftest}
ACME_BIN=${ACME_BIN:-acme}
X64SC=${X64SC:-x64sc}
FRAMES=${FRAMES:-"97 211 333 517 701 913 1129 1301 1531 1777 2003 2311 2593 2851 3109 3407 3803 4211 4603 5009"}
JOBS=${JOBS:-$(nproc 2>/dev/null || echo 4)}

rm -rf "$OUT"
# VICE 3.10 segfaults on start-up when it cannot open its default log file, which it puts here without creating the
# directory -- a fresh machine, such as a CI runner, does not have it.
mkdir -p "${XDG_STATE_HOME:-$HOME/.local/state}/vice"
mkdir -p "$OUT/new" "$OUT/ref"
OUT=$(cd "$OUT" && pwd)

if [ -d "$REF" ]; then
    REF_SRC=$(cd "$REF" && pwd)
else
    REF_SRC=$OUT/ref/src
    mkdir -p "$REF_SRC"
    git archive "$REF" | tar -x -C "$REF_SRC"
fi
NEW_SRC=$(pwd)

# acme resolves !source and !bin against the working directory, so each side builds in its own tree.
# A reference from before the sources moved into src/ has engine.acme at the top.
build() { # <srcdir> <outdir> <frames>
    main=src/engine.acme
    [ -f "$1/$main" ] || main=engine.acme
    (cd "$1" && $ACME_BIN -DSYSTEM=64 -DSTICK_DIAGONALS=1 -DAUTOPILOT=1 -DAUTOPILOT_FRAMES="$3" \
                          -f cbm -o "$2/d$3.prg" "$main" > "$2/build$3.log" 2>&1) || {
        echo "FAIL build of $1 (frames=$3)"; cat "$2/build$3.log"; exit 1; }
}
for n in $FRAMES; do
    build "$NEW_SRC" "$OUT/new" "$n"
    build "$REF_SRC" "$OUT/ref" "$n"
done

# start-up plus n frames at ~20000 cycles each, with margin, so the screen has gone static
export X64SC
for n in $FRAMES; do for side in new ref; do echo "$OUT/$side $n"; done; done | xargs -P "$JOBS" -L1 sh -c '
    $X64SC -default -warp -sounddev dummy -jamaction 5 -autostartprgmode 1 +drive8truedrive \
           -limitcycles $((($1 + 400) * 20000)) -exitscreenshot "$0/n$1.png" -autostart "$0/d$1.prg" \
           > "$0/run$1.log" 2>&1 || true
'

fail=0
for n in $FRAMES; do
    if grep -q "Main CPU: JAM" "$OUT/new/run$n.log" "$OUT/ref/run$n.log"; then
        echo "FAIL frames=$n: jammed"; fail=1
    elif [ ! -s "$OUT/new/n$n.png" ] || [ ! -s "$OUT/ref/n$n.png" ]; then
        echo "FAIL frames=$n: no screenshot written"; fail=1
    elif cmp -s "$OUT/new/n$n.png" "$OUT/ref/n$n.png"; then
        echo "ok   frames=$n"
    else
        echo "FAIL frames=$n: rendering differs ($OUT/new/n$n.png vs $OUT/ref/n$n.png)"; fail=1
    fi
done

[ "$fail" = 0 ] && echo "all good" || echo "rendering differs from $REF"
exit $fail
