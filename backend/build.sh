#!/usr/bin/env bash
# Baut dist/lambda.zip aus lambda/ (Schema liegt in schema/ und wird mitgepackt).
set -euo pipefail
cd "$(dirname "$0")"
rm -rf dist && mkdir -p dist/pkg
cp lambda/*.py dist/pkg/
cp schema/report.v1.schema.json dist/pkg/
(cd dist/pkg && python3 -m zipfile -c ../lambda.zip ./*)
echo "dist/lambda.zip gebaut ($(wc -c < dist/lambda.zip) Bytes)"
