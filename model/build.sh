#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
if [[ $# -gt 1 || ( $# -eq 1 && $1 != --check ) ]]; then
  echo "Usage: bash model/build.sh [--check]" >&2
  exit 2
fi
builder=./node_modules/.bin/esbuild
if [[ ! -x "$builder" ]]; then
  echo "Run npm --prefix model ci --ignore-scripts from the Cell root first." >&2
  exit 1
fi
stage=$(mktemp -d .build.XXXXXXXX)
trap 'rm -f "$stage/wire.mjs" "$stage/dcap.bundle.js" "$stage/near.bundle.mjs"; rmdir "$stage"' EXIT
unset NODE_PATH
"$builder" wire.ts --bundle --platform=node --format=esm \
  --external:./dcap.bundle.js --external:./near.bundle.mjs --outfile="$stage/wire.mjs"
"$builder" dcap-entry.ts --bundle --platform=node --format=esm --external:'node:*' \
  --banner:js="import { createRequire } from 'node:module'; const require = createRequire(import.meta.url);" \
  --outfile="$stage/dcap.bundle.js"
license=$(cat node_modules/@nearai/inference-sdk/LICENSE)
"$builder" near-entry.ts --bundle --platform=node --format=esm --external:'node:*' \
  --banner:js="/* $license */
import { createRequire } from 'node:module'; const require = createRequire(import.meta.url);" \
  --outfile="$stage/near.bundle.mjs"
for file in wire.mjs dcap.bundle.js near.bundle.mjs; do
  if [[ ${1:-} == --check ]]; then
    cmp -s "$stage/$file" "$file" || {
      echo "Stale model/$file. Run npm --prefix model run build." >&2
      exit 1
    }
  else
    mv "$stage/$file" "$file"
  fi
done
