#!/usr/bin/env bash
# Read-only export for the ranking experiment, run on oldboy. Prints a base64 tarball on stdout.
# It reads resumes, one user's settings, prefilter-passed jobs and past rankings; never providers or keys.
set -euo pipefail
USER_ID=${USER_ID:-1}
RESUME_IDS=${RESUME_IDS:-1,2,3}
DB=${ROLERADAR_DB:-/var/lib/private/roleradar/roleradar.db}
SQLITE=$(command -v sqlite3 || echo "$(nix build --no-link --print-out-paths nixpkgs#sqlite.bin 2>/dev/null)/bin/sqlite3")
out=$(mktemp -d)
trap 'rm -rf "$out"' EXIT
q() { sudo -n "$SQLITE" -readonly -json "$DB" "$2" >"$out/$1.json"; }
q resumes "select id, label, track_tags, standing_context, learned_preferences, extracted_text from resumes where user_id=$USER_ID and id in ($RESUME_IDS)"
q user "select settings from users where id=$USER_ID"
q userinfo "select name, email from users where id=$USER_ID"
q jobs "select j.id, j.title, j.company_name, j.location, j.work_mode, j.salary_text, j.salary_min, j.salary_max, j.canonical_url, j.description from jobs j join job_filters f on f.job_id=j.id where f.user_id=$USER_ID and f.passed=1 and length(coalesce(j.description,''))>300"
q rankings "select resume_id, job_id, model, verdict, fit_score from rankings where resume_id in ($RESUME_IDS)"
tar czf - -C "$out" . | base64
