#!/bin/sh
#
# Measure the off-screen raster budget: the raster line the worst frame's last_irq finishes on.
#
# Builds engine.acme with -DSTICK_DIAGONALS (the stick cycles all four diagonals, see src/test/autopilot.acme), -DDEVELOP (the
# overrun check that jams) and -DOVERRUN_LIMIT=t (that check's threshold) for every t in LO..HI, runs them all in
# parallel for CYCLES million cycles each, and reports the lowest threshold that does not jam.
# That is the line the worst frame ended on; the shipped check's limit is LINE_0-1 = 44, so a reading of 44 just
# passes and anything above it fails this script.
#
# Two things make a wrong answer easy, see CLAUDE.md, "Measuring the off-screen budget":
#   * the worst frame is rare, so the run must be long -- 100M cycles read one line low where 200M did not;
#   * a jam does not suppress VICE's output, so only the log's "Main CPU: JAM" counts.
# A higher threshold is strictly more permissive, so a jam above a pass is a spurious reading and is reported.
#
# usage: tools/budget.sh [outdir]
# env:   ACME_BIN, X64SC, CYCLES (millions, default 200), LO/HI (default 20/52), LIMIT (default 44), JOBS (default all
#        cores)

set -e

OUT=${1:-build/budget}
ACME_BIN=${ACME_BIN:-acme}
X64SC=${X64SC:-x64sc}
CYCLES=${CYCLES:-200}
LO=${LO:-20}
HI=${HI:-52}
LIMIT=${LIMIT:-44}
JOBS=${JOBS:-$(nproc 2>/dev/null || echo 4)}

mkdir -p "$OUT"
rm -f "$OUT"/result* "$OUT"/n*.png
# VICE 3.10 segfaults on start-up when it cannot open its default log file, which it puts here without creating the
# directory -- a fresh machine, such as a CI runner, does not have it.
mkdir -p "${XDG_STATE_HOME:-$HOME/.local/state}/vice"

for t in $(seq "$LO" "$HI"); do
    $ACME_BIN -DSYSTEM=64 -DDEVELOP=1 -DSTICK_DIAGONALS=1 -DOVERRUN_LIMIT="$t" \
              -f cbm -o "$OUT/b$t.prg" src/engine.acme > "$OUT/build$t.log" 2>&1 || {
        echo "FAIL build (threshold=$t)"; cat "$OUT/build$t.log"; exit 1; }
done

export OUT X64SC CYCLES
seq "$LO" "$HI" | xargs -P "$JOBS" -I{} sh -c '
    t={}
    $X64SC -default -warp -sounddev dummy -jamaction 5 -autostartprgmode 1 +drive8truedrive \
           -limitcycles ${CYCLES}000000 -exitscreenshot "$OUT/n$t.png" -autostart "$OUT/b$t.prg" \
           > "$OUT/run$t.log" 2>&1 || true
    # VICE exits 1 for a run to the cycle limit and for one that never started alike, so only the screenshot, which
    # it writes on the way out of a run that got going, tells them apart; a jam writes one too
    if grep -q "Main CPU: JAM" "$OUT/run$t.log"; then echo "$t jam"
    elif [ -s "$OUT/n$t.png" ]; then echo "$t ok"
    else echo "$t error"; fi > "$OUT/result$t"
'

cat "$OUT"/result* | sort -n > "$OUT/results.txt"
tr '\n' ' ' < "$OUT/results.txt"; echo
if grep -q error "$OUT/results.txt"; then
    t=$(awk '$2 == "error" { print $1; exit }' "$OUT/results.txt")
    echo "FAIL: VICE did not run to the end (threshold $t):"; tail -20 "$OUT/run$t.log"; exit 1
fi

line=$(awk '$2 == "ok" { print $1; exit }' "$OUT/results.txt")
if [ -z "$line" ]; then
    echo "FAIL: every threshold up to $HI jammed"; exit 1
fi
if awk -v l="$line" '$1 > l && $2 == "jam" { bad = 1 } END { exit !bad }' "$OUT/results.txt"; then
    echo "warn: a threshold above $line jammed too -- a spurious reading, rerun before believing it"
fi
if [ "$line" = "$LO" ]; then
    echo "warn: the lowest threshold passed, so the real answer may be lower still: lower LO"
fi

echo "worst frame ends on raster line $line (limit $LIMIT, $((LIMIT - line)) lines of headroom)"
[ "$line" -le "$LIMIT" ]
