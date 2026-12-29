from pathlib import Path
from alembic import op

revision = "0001"
down_revision = None


def upgrade():
    for stmt in Path(__file__).with_name("0001.sql").read_text().split(";"):
        if stmt.strip():
            op.execute(stmt.strip())


def downgrade():
    raise RuntimeError("Restore a verified snapshot to a separate database")
