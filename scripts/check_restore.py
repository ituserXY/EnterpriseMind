"""SQLite snapshot drill. Creates a private temporary copy and checks consistency."""

from pathlib import Path
import tempfile, sqlite3, hashlib

src = Path("data/enterprise.sqlite")
if not src.is_file():
    raise SystemExit("Local database not found")
with tempfile.TemporaryDirectory() as t:
    origin = sqlite3.connect(src.resolve().as_uri() + "?mode=ro", uri=True)
    copy = sqlite3.connect(str(Path(t) / "restore.sqlite"))
    try:
        origin.backup(copy)
        assert copy.execute("pragma integrity_check").fetchone()[0] == "ok"
        assert not copy.execute("pragma foreign_key_check").fetchall()
        rows = copy.execute(
            "select source,sha from originals f join versions v on f.version=v.id"
        ).fetchall()
        assert rows and all(hashlib.sha256(b).hexdigest() == h for b, h in rows)
        assert not copy.execute(
            "select d.id from documents d left join versions v on v.id=d.active and v.doc=d.id where d.active is not null and (v.id is null or v.status!='published')"
        ).fetchall()
        print(
            "Restored and verified",
            len(rows),
            "files;",
            copy.execute("select count(*) from grants").fetchone()[0],
            "grants",
        )
    finally:
        copy.close()
        origin.close()
