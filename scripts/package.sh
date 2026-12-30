#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VERSION="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["version"])' "$ROOT/package.json")"
OUT="$ROOT/dist"
STAGE_ROOT="$OUT/.stage"
STAGE="$STAGE_ROOT/PortForwarder"
ZIP_NAME="PortForwarder.zip"
VERSIONED_ZIP="PortForwarder-$VERSION.zip"

if [[ "${SKIP_FRONTEND:-0}" != "1" ]]; then
  (
    cd "$ROOT"
    pnpm run build
  )
fi

if [[ ! -f "$ROOT/dist/index.js" ]]; then
  echo "Missing dist/index.js; build the frontend first." >&2
  exit 1
fi
if [[ ! -x "$ROOT/bin/rinetd" ]]; then
  echo "Missing executable bin/rinetd; run scripts/build-rinetd.sh first." >&2
  exit 1
fi

rm -rf "$STAGE_ROOT"
mkdir -p "$STAGE/dist" "$STAGE/bin" "$STAGE/py_modules" "$STAGE/vendor/rinetd" "$STAGE/scripts"

install -m 0644 "$ROOT/main.py" "$STAGE/main.py"
install -m 0644 "$ROOT/py_modules/rinetd_manager.py" "$STAGE/py_modules/rinetd_manager.py"
install -m 0644 "$ROOT/package.json" "$STAGE/package.json"
install -m 0644 "$ROOT/plugin.json" "$STAGE/plugin.json"
install -m 0644 "$ROOT/dist/index.js" "$STAGE/dist/index.js"
install -m 0755 "$ROOT/bin/rinetd" "$STAGE/bin/rinetd"
install -m 0644 "$ROOT/README.md" "$STAGE/README.md"
install -m 0644 "$ROOT/README_EN.md" "$STAGE/README_EN.md"
install -m 0644 "$ROOT/LICENSE" "$STAGE/LICENSE"
install -m 0644 "$ROOT/THIRD-PARTY-NOTICES.md" "$STAGE/THIRD-PARTY-NOTICES.md"
install -m 0644 "$ROOT/vendor/rinetd/rinetd-0.73.orig.tar.gz" "$STAGE/vendor/rinetd/rinetd-0.73.orig.tar.gz"
install -m 0644 "$ROOT/vendor/rinetd/COPYING" "$STAGE/vendor/rinetd/COPYING"
install -m 0755 "$ROOT/scripts/build-rinetd.sh" "$STAGE/scripts/build-rinetd.sh"

rm -f "$OUT/$ZIP_NAME" "$OUT/$VERSIONED_ZIP"
(
  cd "$STAGE_ROOT"
  zip -q -r -9 "$OUT/$ZIP_NAME" PortForwarder
)
cp "$OUT/$ZIP_NAME" "$OUT/$VERSIONED_ZIP"
(
  cd "$OUT"
  sha256sum "$ZIP_NAME" "$VERSIONED_ZIP" > SHA256SUMS
)
rm -rf "$STAGE_ROOT"

unzip -tq "$OUT/$ZIP_NAME"
echo
echo "Built:"
echo "  $OUT/$ZIP_NAME"
echo "  $OUT/$VERSIONED_ZIP"
echo "  $OUT/SHA256SUMS"
