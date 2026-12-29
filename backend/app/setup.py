from . import db as d
from sqlalchemy import text
from alembic.config import Config
from alembic import command

if __name__ == "__main__":
    if d.pg:
        command.upgrade(Config("alembic.ini"), "head")
        with d.engine.begin() as c:
            if d.prod:
                for table in d.m.sorted_tables:
                    perm = (
                        "SELECT, INSERT"
                        if table.name == "audit_events"
                        else "SELECT, INSERT, UPDATE, DELETE"
                    )
                    c.execute(text(f'GRANT {perm} ON TABLE "{table.name}" TO em_app'))
    else:
        with d.engine.begin() as c:
            d.init_schema(c)
    d.bootstrap()
