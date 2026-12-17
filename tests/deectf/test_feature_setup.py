import importlib.util
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy import Column, Integer, MetaData, String, Table, create_engine, text
from sqlalchemy.exc import OperationalError

from CTFd.utils.migrations.setup import database_setup_lock, retry_schema_setup


@pytest.fixture
def browser_flows():
    path = Path(__file__).parents[1] / "browser" / "a1_flows.py"
    spec = importlib.util.spec_from_file_location("a1_flows", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
def test_browser_default_blocks_mutations(browser_flows, method):
    for path in (
        "/api/v1/challenges/attempt",
        "/admin/challenges/bulk/author-link",
        "/api/v1/containers/request",
    ):
        assert not browser_flows.write_allowed(method, path, "")


def test_browser_write_and_container_opt_ins_are_independent(browser_flows):
    allowed = browser_flows.write_allowed
    assert allowed("POST", "/ctf/api/v1/challenges/attempt", "/ctf", allow_writes=True)
    assert not allowed(
        "POST", "/ctf/api/v1/containers/request", "/ctf", allow_writes=True
    )
    assert allowed(
        "POST", "/ctf/api/v1/containers/request", "/ctf", start_instances=True
    )
    assert not allowed(
        "POST", "/ctf/api/v1/challenges/attempt", "/ctf", start_instances=True
    )
    assert not allowed(
        "POST", "/api/v1/containers/request", "/ctf", start_instances=True
    )
    assert not allowed(
        "POST",
        "/ctf/admin/challenges/bulk/api/upload",
        "/ctf",
        allow_writes=True,
        start_instances=True,
    )
    assert not allowed(
        "DELETE", "/ctf/api/v1/containers/request", "/ctf", start_instances=True
    )


def test_browser_reports_redact_author_tokens(browser_flows):
    message = browser_flows.safe_message(
        "GET https://ctf.test/submit/private-token\nfailed"
    )
    assert "private-token" not in message
    assert "\n" not in message
    assert "/submit/<redacted>" in message


def schema_error(code):
    return OperationalError("DDL", {}, Exception(code, "schema changed"))


@pytest.mark.parametrize("code", [1412, 1050, 1060])
def test_transient_schema_error_retries_with_fresh_session(monkeypatch, code):
    sleep = Mock()
    monkeypatch.setattr("CTFd.utils.migrations.setup.time.sleep", sleep)
    db = SimpleNamespace(session=Mock())
    operation = Mock(side_effect=[schema_error(code), "ready"])
    assert retry_schema_setup(db, operation) == "ready"
    assert operation.call_count == 2
    db.session.remove.assert_called_once_with()
    sleep.assert_called_once_with(0.2)


def test_schema_retry_is_bounded_and_unrelated_errors_propagate(monkeypatch):
    monkeypatch.setattr("CTFd.utils.migrations.setup.time.sleep", Mock())
    db = SimpleNamespace(session=Mock())
    operation = Mock(side_effect=schema_error(1412))
    with pytest.raises(OperationalError):
        retry_schema_setup(db, operation)
    assert operation.call_count == 3
    assert db.session.remove.call_count == 2
    operation = Mock(side_effect=schema_error(1045))
    with pytest.raises(OperationalError):
        retry_schema_setup(db, operation)
    operation.assert_called_once_with()


def mysql_engine(acquired=1, released=1):
    engine = Mock()
    engine.dialect.name = "mysql"
    engine.url.database = "test_ctfd"
    connection = Mock()
    engine.connect.return_value.__enter__ = Mock(return_value=connection)
    engine.connect.return_value.__exit__ = Mock(return_value=False)
    connection.execute.side_effect = [
        Mock(scalar=Mock(return_value=acquired)),
        Mock(scalar=Mock(return_value=released)),
    ]
    return engine, connection


def test_mysql_lock_covers_setup_and_releases_after_failure():
    engine, connection = mysql_engine()
    with pytest.raises(ValueError, match="loader failed"):
        with database_setup_lock(engine):
            assert connection.execute.call_count == 1
            raise ValueError("loader failed")
    calls = connection.execute.call_args_list
    assert "GET_LOCK" in str(calls[0].args[0])
    assert "RELEASE_LOCK" in str(calls[1].args[0])
    assert calls[0].args[1]["name"] == calls[1].args[1]["name"]
    assert calls[0].args[1]["timeout"] == 120


@pytest.mark.parametrize("acquired", [0, None])
def test_mysql_lock_timeout_never_runs_setup(acquired):
    engine, connection = mysql_engine(acquired=acquired)
    operation = Mock()
    with pytest.raises(RuntimeError, match="setup lock"):
        with database_setup_lock(engine):
            operation()
    operation.assert_not_called()
    assert connection.execute.call_count == 1


def test_failed_release_discards_locked_connection():
    engine, connection = mysql_engine(released=None)
    with pytest.raises(RuntimeError, match="Lost"):
        with database_setup_lock(engine):
            pass
    connection.invalidate.assert_called_once_with()


def test_sqlite_repeated_setup_preserves_existing_data():
    engine = create_engine("sqlite://")
    metadata = MetaData()
    table = Table(
        "feature",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("value", String(30)),
    )
    db = SimpleNamespace(session=Mock())
    for iteration in range(2):
        with database_setup_lock(engine):
            retry_schema_setup(db, lambda: metadata.create_all(engine))
            if iteration == 0:
                with engine.begin() as connection:
                    connection.execute(table.insert().values(id=1, value="preserved"))
    with engine.connect() as connection:
        assert (
            connection.execute(text("SELECT value FROM feature")).scalar()
            == "preserved"
        )
    engine.dispose()


def test_factory_keeps_feature_ddl_after_core_setup_and_inside_lock(monkeypatch):
    pytest.importorskip("docker", reason="Full app startup needs the Docker Python SDK")
    import CTFd
    from CTFd import containers
    from CTFd.models import db
    from tests.helpers import create_ctfd, destroy_ctfd

    events = []
    locked = False

    @contextmanager
    def lock(engine):
        nonlocal locked
        locked = True
        events.append("lock")
        try:
            yield
        finally:
            locked = False
            events.append("unlock")

    original_create = db.create_all
    original_stamp = CTFd.stamp_latest_revision

    def create_all(*args, **kwargs):
        assert locked
        events.append("tables")
        return original_create(*args, **kwargs)

    def stamp():
        assert locked
        result = original_stamp()
        events.append("migrations_complete")
        return result

    monkeypatch.setattr(CTFd, "database_setup_lock", lock)
    monkeypatch.setattr(CTFd, "stamp_latest_revision", stamp)
    monkeypatch.setattr(db, "create_all", create_all)
    monkeypatch.setattr(containers, "DockerService", Mock(return_value=None))
    monkeypatch.setattr(containers, "_setup_background_jobs", Mock())
    app = create_ctfd()
    try:
        assert events[:3] == ["lock", "tables", "migrations_complete"]
        assert events[3:-1] and set(events[3:-1]) == {"tables"}
        assert events[-1] == "unlock"
    finally:
        destroy_ctfd(app)
