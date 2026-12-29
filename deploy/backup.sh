#!/bin/sh
# Run from repository root with an age public recipient.
set -eu
umask 077
: "${AGE_RECIPIENT:?Set AGE_RECIPIENT to your backup public key}"
command -v age >/dev/null
mkdir -p backups
dest="backups/enterprise-$(date -u +%Y%m%dT%H%M%SZ).dump.age"
temp=$(mktemp -d)
trap 'rm -f "$temp/db.dump"; rmdir "$temp"' EXIT
docker compose exec -T db pg_dump -Fc --no-owner --no-acl -U em_owner enterprise > "$temp/db.dump"
docker compose exec -T db pg_restore -l < "$temp/db.dump" >/dev/null
age -r "$AGE_RECIPIENT" -o "$dest" "$temp/db.dump"
sha256sum "$dest" > "$dest.sha256"
echo "$dest"
