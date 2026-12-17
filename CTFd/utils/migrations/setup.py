"""Serialize startup DDL across workers before loading feature tables."""

import hashlib
import time
from contextlib import contextmanager

from sqlalchemy import text
from sqlalchemy.exc import OperationalError


@contextmanager
def database_setup_lock(engine):
    """Hold a database-scoped MySQL lock through migrations and feature loading.

    Use a dedicated connection: migrations and feature loaders commit on their
    own connections. SQLite needs no server advisory lock.
    """
    if engine.dialect.name not in {"mysql", "mariadb"}:
        yield
        return

    name = (
        "deectf-setup-"
        + hashlib.sha256((engine.url.database or "").encode()).hexdigest()[:40]
    )
    with engine.connect() as connection:
        acquired = connection.execute(
            text("SELECT GET_LOCK(:name, :timeout)"),
            {"name": name, "timeout": 120},
        ).scalar()
        if acquired != 1:
            raise RuntimeError("Timed out acquiring DeeCTF database setup lock")
        try:
            yield
        finally:
            try:
                released = connection.execute(
                    text("SELECT RELEASE_LOCK(:name)"), {"name": name}
                ).scalar()
                if released != 1:
                    raise RuntimeError("Lost DeeCTF database setup lock")
            except BaseException:
                # Never return a connection holding a named lock to the pool.
                connection.invalidate()
                raise


def retry_schema_setup(db, operation):
    """Retry transient schema races, never replaying feature registration hooks."""
    for attempt in range(3):
        try:
            return operation()
        except OperationalError as error:
            if not error.orig.args or error.orig.args[0] not in {1412, 1050, 1060}:
                raise
            if attempt == 2:
                raise
            # A new session avoids retaining a failed transaction/snapshot.
            db.session.remove()
            time.sleep(0.2 * (attempt + 1))
