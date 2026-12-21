#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
: "${ROLERADAR_URL:?ROLERADAR_URL is not set}"
mkdir -p www
sed "s|__ROLERADAR_URL__|${ROLERADAR_URL}|g" offline.template.html > www/index.html
