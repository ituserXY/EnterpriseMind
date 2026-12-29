#!/bin/sh
# Never restore into the live database.
set -eu
umask 077
: "${AGE_IDENTITY:?Set AGE_IDENTITY to an age identity file outside the repository}"
file=${1:?Encrypted backup path}
sha256sum -c "$file.sha256"
scratch=verify_$(date -u +%Y%m%d%H%M%S)
tmp=$(mktemp)
trap 'rm -f "$tmp"' EXIT
age -d -i "$AGE_IDENTITY" -o "$tmp" "$file"
docker compose exec -T db createdb -U em_owner "$scratch"
docker compose exec -T db pg_restore --exit-on-error --no-owner --no-acl -U em_owner -d "$scratch" < "$tmp"
docker compose exec -T db psql -v ON_ERROR_STOP=1 -U em_owner -d "$scratch" <<'SQL'
DO $$
BEGIN
IF EXISTS (SELECT 1 FROM documents d WHERE d.active IS NOT NULL AND NOT EXISTS (SELECT 1 FROM versions v WHERE v.id=d.active AND v.doc=d.id AND v.status='published')) THEN RAISE EXCEPTION 'invalid active versions'; END IF;
IF EXISTS (SELECT 1 FROM originals f JOIN versions v ON v.id=f.version WHERE encode(sha256(f.source),'hex')<>v.sha) THEN RAISE EXCEPTION 'invalid source hash'; END IF;
END $$;
SELECT count(*) FROM chunks;
SELECT count(*) FROM grants;
SQL
echo "Verified isolated database $scratch. Review and retire it after the exercise."
