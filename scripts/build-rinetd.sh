#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ARCHIVE="$ROOT/vendor/rinetd/rinetd-0.73.orig.tar.gz"
EXPECTED_SHA256="e3980aaa3feb7649440abf0e1d616d7d42f06de0c43ecc25332bb21418c07fc4"
BUILD_ROOT="$ROOT/.build"
SOURCE_DIR="$BUILD_ROOT/rinetd-0.73"

if [[ ! -f "$ARCHIVE" ]]; then
  echo "Missing source archive: $ARCHIVE" >&2
  exit 1
fi

actual_sha256="$(sha256sum "$ARCHIVE" | awk '{print $1}')"
if [[ "$actual_sha256" != "$EXPECTED_SHA256" ]]; then
  echo "Source archive checksum mismatch." >&2
  echo "expected: $EXPECTED_SHA256" >&2
  echo "actual:   $actual_sha256" >&2
  exit 1
fi

command -v gcc >/dev/null || {
  echo "gcc is required to rebuild the static rinetd binary." >&2
  exit 1
}
command -v make >/dev/null || {
  echo "make is required to rebuild the static rinetd binary." >&2
  exit 1
}

rm -rf "$SOURCE_DIR"
mkdir -p "$BUILD_ROOT"
tar -xzf "$ARCHIVE" -C "$BUILD_ROOT"

(
  cd "$SOURCE_DIR"
  ./configure CFLAGS="-O2 -static" LDFLAGS="-static"
  make -j"${JOBS:-4}"
  strip --strip-all rinetd
  install -m 0755 rinetd "$ROOT/bin/rinetd"
)

"$ROOT/bin/rinetd" -v
file "$ROOT/bin/rinetd"
