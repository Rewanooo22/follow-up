import os
import re
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
from app import config, db, seed  # noqa: E402
from app.web import create_app  # noqa: E402

PW = "demo-password-1234"


@pytest.fixture(autouse=True)
def _reset_config():
    """UNRESOLVED defaults are mutable on purpose; restore them after every test."""
    saved = dict(vars(config.UNRESOLVED))
    config.UNRESOLVED.COMPANY_DOMAIN = "acme-demo.test"
    yield
    for k, v in saved.items():
        setattr(config.UNRESOLVED, k, v)


@pytest.fixture()
def dbpath(tmp_path):
    p = str(tmp_path / "t.db")
    con = db.connect(p)
    db.init_db(con)
    con.close()
    return p


@pytest.fixture()
def con(dbpath):
    c = db.connect(dbpath)
    yield c
    c.close()


@pytest.fixture()
def seeded(con):
    seed.seed(con, PW)
    return con


@pytest.fixture()
def app(dbpath):
    return create_app(dbpath, testing=True, simulation_lab=True)


def login(app, user, password=PW):
    c = app.test_client()
    page = c.get("/login").get_data(as_text=True)
    tok = re.search(r'name="csrf_token" value="([^"]+)"', page).group(1)
    r = c.post("/login", data={"username": user, "password": password, "csrf_token": tok})
    assert r.status_code == 302, r.get_data(as_text=True)[:200]
    me = c.get("/api/v1/me").get_json()
    c.csrf = me["csrf_token"]
    return c


@pytest.fixture()
def web(app, dbpath):
    c = db.connect(dbpath)
    seed.seed(c, PW)
    c.close()
    return {"app": app, "admin": login(app, "admin"), "reviewer": login(app, "reviewer"), "viewer": login(app, "viewer")}
