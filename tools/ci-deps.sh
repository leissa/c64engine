#!/bin/sh
#
# Build the two tools the engine's checks need into a prefix: ACME and a headless VICE.
#
# Neither comes from the distribution, on purpose:
#   * ACME: Ubuntu 24.04 ships an SVN snapshot from 2021.  The tree is written against release 0.97 "Zem" of
#     11 Jul 2025, which is SVN r446, and CLAUDE.md's notes on the assembler describe that one.
#   * VICE: Ubuntu ships 3.7.1, packaged without the C64 ROMs.  The upstream 3.10 tarball has them, and its headless
#     UI writes byte-identical screenshots to the GTK build's -- checked on all of make regress's stops -- so reference
#     images captured on a desktop compare against CI's.
#
# Needs, on Ubuntu: build-essential subversion curl pkg-config libpng-dev zlib1g-dev xa65 flex bison texinfo dos2unix
# VICE's configure refuses to run without each of the last five, even with the documentation switched off.
#
# usage: tools/ci-deps.sh <prefix>          # then <prefix>/bin/{acme,x64,x64sc}

set -eu

PREFIX=${1:?usage: tools/ci-deps.sh <prefix>}
ACME_REV=${ACME_REV:-446}
VICE_VERSION=${VICE_VERSION:-3.10}
VICE_SHA256=${VICE_SHA256:-8e5bac18cbcb9f192380ad3ef881f8790f5b75c41d7b3da65d831985d864d6d1}
JOBS=$(nproc 2>/dev/null || echo 4)

mkdir -p "$PREFIX/bin"
PREFIX=$(cd "$PREFIX" && pwd)
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT

echo "===> ACME r$ACME_REV"
svn export -q -r "$ACME_REV" https://svn.code.sf.net/p/acme-crossass/code-0/trunk/src "$WORK/acme"
make -C "$WORK/acme" -j"$JOBS" > "$WORK/acme.log" 2>&1 || { cat "$WORK/acme.log"; exit 1; }
cp "$WORK/acme/acme" "$PREFIX/bin/"
"$PREFIX/bin/acme" --version | head -1

echo "===> VICE $VICE_VERSION"
curl -sSfL -o "$WORK/vice.tar.gz" \
     "https://sourceforge.net/projects/vice-emu/files/releases/vice-$VICE_VERSION.tar.gz/download"
echo "$VICE_SHA256  $WORK/vice.tar.gz" | sha256sum -c -
tar -xzf "$WORK/vice.tar.gz" -C "$WORK"
cd "$WORK/vice-$VICE_VERSION"
# --disable-arch: VICE defaults to -march=native, and the build is cached and restored onto whatever CPU the next
# runner has -- one without the build machine's extensions dies on start-up with SIGILL.
./configure --prefix="$PREFIX" --enable-headlessui --disable-arch --disable-html-docs --disable-pdf-docs \
            --without-alsa --without-pulse --without-libcurl --disable-realdevice > "$WORK/vice-configure.log" 2>&1 || {
    tail -30 "$WORK/vice-configure.log"; exit 1; }
# the whole tree: 'make x64sc' alone links before one of its libraries is built
make -j"$JOBS" > "$WORK/vice-make.log" 2>&1 || { tail -30 "$WORK/vice-make.log"; exit 1; }
make install > "$WORK/vice-install.log" 2>&1 || { tail -30 "$WORK/vice-install.log"; exit 1; }
"$PREFIX/bin/x64sc" --version | head -1
