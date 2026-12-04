#!/usr/bin/env bash
# Put the extension's WASM builds where the catalog's "Load sample" loads them:
#   docs/public/wasm/<platform>/opendata.duckdb_extension.wasm
# DuckDB names the init function after the file, so each keeps the name opendata.duckdb_extension.wasm.
# They come from a release (default `latest`, which every main build updates; see MainDistributionPipeline.yml).
# Needs the GitHub CLI. Usage: docs/scripts/wasm.sh [release-tag]
set -euo pipefail
tag="${1:-latest}"
repo="${GITHUB_REPOSITORY:-am2222/duckdb-opendata}"
out="$(cd "$(dirname "$0")/.." && pwd)/public/wasm"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

gh release download "$tag" --repo "$repo" --pattern 'opendata-wasm_*.duckdb_extension.wasm' --dir "$tmp"
for f in "$tmp"/opendata-*.duckdb_extension.wasm; do
  platform=$(basename "$f" .duckdb_extension.wasm)
  platform=${platform#opendata-}
  mkdir -p "$out/$platform"
  mv "$f" "$out/$platform/opendata.duckdb_extension.wasm"
  echo "$out/$platform/opendata.duckdb_extension.wasm"
done
