from unittest.mock import MagicMock, patch

from tests.deectf import admin, post_form
from tests.helpers import create_ctfd, destroy_ctfd, login_as_user, register_user

KEYS = {
    "generated_at",
    "activity",
    "instances",
    "host",
    "docker",
    "errors",
    "infra",
    "warnings",
}


def test_ops_data_json_keys():
    app = create_ctfd()
    with app.app_context():
        fake = MagicMock()
        fake.client.info.return_value = {
            "Containers": 3,
            "ContainersRunning": 2,
            "Images": 7,
        }
        with patch("CTFd.containers.get_services", return_value={"docker": fake}):
            r = admin(app).get("/admin/ops/data")
        assert r.status_code == 200
        d = r.get_json()
        assert KEYS <= set(d)
        assert d["docker"] == {"ok": True, "containers": 3, "running": 2, "images": 7}
        assert {"online_5m", "solves_per_min", "fails_per_min"} <= set(d["activity"])
        assert len(d["activity"]["solves_per_min"]) == 30
        assert {"running", "starting", "failed_10m", "max_concurrent_starts"} <= set(
            d["instances"]
        )
        assert "db_ms" in d["infra"]
        assert d["errors"] == {
            "available": False
        }  # simple cache in tests: no Redis metrics
        assert isinstance(d["warnings"], list)
    destroy_ctfd(app)


def test_ops_page_and_setting():
    app = create_ctfd()
    with app.app_context():
        c = admin(app)
        assert c.get("/admin/ops").status_code == 200
        assert b"Saved." in post_form(c, "/admin/ops", max_starts="3").data
        from CTFd.ops.limits import max_starts

        assert max_starts() == 3
        register_user(app)
        assert login_as_user(app).get("/admin/ops/data").status_code in (302, 403)
    destroy_ctfd(app)
