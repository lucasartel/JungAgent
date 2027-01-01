"""I2: real HTTP test for ``POST /admin/instances/{id}/dream-reading``.

Runs the real FastAPI route, the real ``require_master`` dependency and the real
``SessionManager`` (sessions in SQLite) in a subprocess, because ``tests/conftest.py``
replaces ``fastapi`` with a stub in this process. Skips when FastAPI, httpx or
python-multipart are not installed (CI installs them from requirements.txt;
set ``INWART_WEB_DEPS`` to a directory that has them to run it elsewhere).

What it proves: no session -> 401, non-master -> 403, master -> 303 + the column
changes + one audit line (value, instance, actor id); invalid value -> 400;
unknown instance -> 400; nothing changes on refusals.

Cross-site (CSRF) stance: the admin has no CSRF token or Origin check anywhere. Its
only protection is the session cookie ``SameSite=Lax`` (``auth_routes.py``), which
makes browsers withhold the cookie on cross-site POSTs, so such a request arrives
without a session and gets the 401 asserted here. The test pins that cookie
attribute so the protection cannot be dropped silently.
"""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

_STUBS = '''
import sys, types
for n in ["qdrant_client","qdrant_client.http","qdrant_client.http.models","telegram",
          "telegram.ext","anthropic","chromadb","sentence_transformers","mem0ai","stripe",
          "rank_bm25","bcrypt"]:
    sys.modules.setdefault(n, types.ModuleType(n))
_oai = types.ModuleType("openai"); _oai.OpenAI = object; sys.modules["openai"] = _oai
'''

_SCENARIO = _STUBS + '''
import importlib.util, json, logging, sqlite3, sys, threading
import fastapi, httpx, multipart  # noqa: F401  (must be the real packages)
from fastapi import FastAPI
from fastapi.testclient import TestClient
from core.database import HybridDatabaseManager
from admin_web.auth import middleware
from admin_web.auth.session_manager import SessionManager

spec = importlib.util.spec_from_file_location("routes_under_test",
                                              "admin_web/routes/agent_instances_routes.py")
routes = importlib.util.module_from_spec(spec); spec.loader.exec_module(routes)

db = HybridDatabaseManager.__new__(HybridDatabaseManager)
db.conn = sqlite3.connect(sys.argv[1], check_same_thread=False)
db.conn.row_factory = sqlite3.Row
db._lock = threading.Lock()
db.agent_instance = "jung_http_a"
db._init_sqlite_schema()
db.conn.executescript(
    "CREATE TABLE IF NOT EXISTS admin_users (admin_id TEXT PRIMARY KEY, email TEXT, "
    "password_hash TEXT, full_name TEXT, role TEXT, org_id TEXT, is_active BOOLEAN DEFAULT 1);"
    "CREATE TABLE IF NOT EXISTS admin_sessions (session_id TEXT PRIMARY KEY, admin_id TEXT, "
    "ip_address TEXT, user_agent TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, "
    "expires_at TIMESTAMP NOT NULL, is_active BOOLEAN DEFAULT 1);"
    "INSERT INTO admin_users VALUES ('adm-master','m@example.test','x','M','master',NULL,1);"
    "INSERT INTO admin_users VALUES ('adm-org','o@example.test','x','O','org_admin',NULL,1);")
db.conn.commit()
db.register_agent_instance(instance_id="dream_http", display_name="Dream http", host_kind="other")
db.register_agent_instance(instance_id="dream_other", display_name="Other", host_kind="other")

middleware.session_manager = SessionManager(db)
master = middleware.session_manager.create("adm-master", "127.0.0.1", "t", 1)
org = middleware.session_manager.create("adm-org", "127.0.0.1", "t", 1)
routes.init_agent_instances_routes(db)
app = FastAPI(); app.include_router(routes.router)
client = TestClient(app, follow_redirects=False)

records = []
class Grab(logging.Handler):
    def emit(self, record): records.append(record.getMessage())
logging.getLogger("routes_under_test").addHandler(Grab())
logging.getLogger("routes_under_test").setLevel(logging.INFO)

def value(instance="dream_http"):
    return db.get_agent_instance(instance)["dream_reading_enabled"]

def post(instance, enabled, session=None):
    cookies = {"session_id": session} if session else {}
    r = client.post(f"/admin/instances/{instance}/dream-reading",
                    data={"enabled": enabled}, cookies=cookies)
    return r.status_code, r.headers.get("location"), value("dream_http"), value("dream_other")

out = {"start": [value(), value("dream_other")]}
out["anonymous"] = post("dream_http", "true")
out["forged_cookie"] = post("dream_http", "true", "not-a-session")
out["org_admin"] = post("dream_http", "true", org)
mark = len(records)
out["master_on"] = post("dream_http", "true", master)
out["master_off"] = post("dream_http", "off", master)
out["invalid"] = post("dream_http", "maybe", master)
out["unknown"] = post("no_such_instance", "true", master)
out["audit"] = records[mark:]
print("RESULT " + json.dumps(out))
'''


def _child_env():
    env = dict(os.environ)
    extra = os.environ.get("INWART_WEB_DEPS", "")
    env["PYTHONPATH"] = os.pathsep.join(
        p for p in (str(ROOT), extra, os.environ.get("PYTHONPATH", "")) if p)
    return env


def _run(code, *args):
    return subprocess.run([sys.executable, "-c", code, *args], cwd=ROOT, env=_child_env(),
                          capture_output=True, text=True, timeout=110)


def test_dream_reading_route_over_real_http(tmp_path):
    probe = _run("import fastapi, httpx, multipart, jinja2")
    if probe.returncode != 0:
        pytest.skip("fastapi/httpx/python-multipart/jinja2 not installed")
    done = _run(_SCENARIO, str(tmp_path / "http.db"))
    assert done.returncode == 0, done.stderr[-2000:]
    out = json.loads(next(line for line in done.stdout.splitlines()
                          if line.startswith("RESULT "))[len("RESULT "):])

    assert out["start"] == [0, 0]
    assert out["anonymous"][0] == 401 and out["anonymous"][2:] == [0, 0]
    assert out["forged_cookie"][0] == 401 and out["forged_cookie"][2:] == [0, 0]
    assert out["org_admin"][0] == 403 and out["org_admin"][2:] == [0, 0]   # master only
    status, location, target, other = out["master_on"]
    assert status == 303 and location.startswith("/admin/instances?message=")
    assert (target, other) == (1, 0)                    # only that instance changed
    assert out["master_off"][0] == 303 and out["master_off"][2:] == [0, 0]
    assert out["invalid"][0] == 400 and out["invalid"][2:] == [0, 0]
    assert out["unknown"][0] == 400 and out["unknown"][2:] == [0, 0]
    assert out["audit"] == [
        "agent_instances: dream_reading_enabled=1 instance=dream_http by=adm-master role=master",
        "agent_instances: dream_reading_enabled=0 instance=dream_http by=adm-master role=master",
    ]                                                   # refusals leave no audit line


def test_session_cookie_keeps_samesite_lax_the_only_cross_site_guard():
    source = (ROOT / "admin_web" / "routes" / "auth_routes.py").read_text(encoding="utf-8")
    cookie = re.search(r'set_cookie\((.*?)path=', source, re.S).group(1)
    assert 'key="session_id"' in cookie
    assert 'samesite="lax"' in cookie and "httponly=True" in cookie
