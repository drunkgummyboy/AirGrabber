#!/bin/bash
# The four away helpers, built the way the published hashes in app/services/away/helper.py
# (ASSETS) were: Go 1.27.5 (go.mod), no cgo, no paths and no git stamp in the file, so the same
# source gives the same SHA-256 from any folder.
#
#   bash helpers/away/build.sh OUT_DIR        # OUT_DIR outside the project and app/
#
# Writes airgrab-away-<system>[.exe] into OUT_DIR and prints each file's size and SHA-256.
set -euo pipefail
out="${1:?usage: build.sh OUT_DIR}"
mkdir -p "$out"
cd "$(dirname "$0")"
export CGO_ENABLED=0
for pair in windows-amd64 windows-arm64 linux-amd64 linux-arm64; do
  os="${pair%-*}"; arch="${pair#*-}"; ext=""
  [ "$os" = windows ] && ext=".exe"
  GOOS="$os" GOARCH="$arch" go build -trimpath -buildvcs=false -ldflags "-s -w" \
    -o "$out/airgrab-away-$pair$ext" .
done
cd "$out"
sha256sum airgrab-away-*
wc -c airgrab-away-*
