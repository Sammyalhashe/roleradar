#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
: "${ROLERADAR_URL:?ROLERADAR_URL is not set (the live RoleRadar site URL the app loads)}"

npm ci
./render-www.sh
npx cap sync android

cd android
if [ -n "${RR_KEYSTORE_FILE:-}" ]; then
  ./gradlew assembleRelease
else
  ./gradlew assembleDebug
fi
