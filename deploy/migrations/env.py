from alembic import context
from backend.app.db import engine, m, pg

if not pg:
    raise RuntimeError("Use PostgreSQL for production migrations")
with engine.connect() as conn:
    context.configure(connection=conn, target_metadata=m)
    with context.begin_transaction():
        context.run_migrations()
