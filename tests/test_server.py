import http.client
import json
import threading
import time

import pytest

from tradebrain.brain import CLASSICS
from tradebrain.server import App


@pytest.fixture
def call(market):
    app = App(market.home, 0)
    threading.Thread(target=app.serve_forever, daemon=True).start()
    port = app.server_address[1]

    def request(method, path, body=None, **headers):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
        payload = None if body is None else body if isinstance(body, str) else json.dumps(body)
        conn.request(method, path, payload, {"Content-Type": "application/json", **headers})
        reply = conn.getresponse()
        raw = reply.read()
        conn.close()
        return reply.status, json.loads(raw) if reply.getheader("Content-Type") == "application/json" else raw.decode()

    request.port = port
    yield request
    app.job.stop.set()
    if app.job.thread:
        app.job.thread.join(30)
    app.shutdown()
    app.server_close()


def test_full_session(call):
    status, page = call("GET", "/")
    assert status == 200 and "<!doctype html>" in page.lower()
    assert call("GET", "/api/universes")[1][0]["name"] == "sim"
    assert call("GET", "/api/vocabulary")[1]["blocks"]
    status, card = call("POST", "/api/strategies", {"universe": "sim", "spec": CLASSICS[2]})
    assert status == 200 and card["origin"] == "user"
    status, full = call("GET", f"/api/strategies/{card['id']}?universe=sim")
    assert status == 200 and full["holdout_curve"] is None and full["rules"]
    assert call("POST", f"/api/strategies/{card['id']}/exam", {"universe": "sim"})[1]["status"] != "idea"
    assert call("POST", "/api/research", {"universe": "sim", "generations": 2, "batch": 5, "exams": 0})[0] == 200
    deadline = time.time() + 30
    while call("GET", "/api/research")[1]["active"] and time.time() < deadline:
        time.sleep(0.05)
    job = call("GET", "/api/research")[1]
    assert job["stage"] == "finished" and job["trials"] == 10
    state = call("GET", "/api/brain?universe=sim")[1]
    assert state["journal"] and state["lessons"] and state["runs"][0]["trials"] == 10
    account = call("POST", "/api/paper", {"strategy": card["id"], "universe": "sim", "capital": 1000})[1]["id"]
    assert call("GET", "/api/paper")[1][0]["equity"] == 1000
    assert call("POST", f"/api/paper/{account}/stop", {})[0] == 200
    assert call("POST", "/api/journal", {"universe": "sim", "text": "note"})[0] == 200


def test_only_one_run_at_a_time_and_it_can_be_stopped(call):
    big = {"universe": "sim", "generations": 500, "batch": 50}
    assert call("POST", "/api/research", big)[0] == 200
    assert "already going" in call("POST", "/api/research", big)[1]["error"]
    call("POST", "/api/research/stop", {})
    deadline = time.time() + 30
    while call("GET", "/api/research")[1]["active"] and time.time() < deadline:
        time.sleep(0.05)
    assert call("GET", "/api/research")[1]["stage"] == "stopped"


def test_other_sites_cannot_drive_it(call):
    body = {"universe": "sim", "text": "forged"}
    assert call("POST", "/api/journal", body, Origin="https://evil.example")[0] == 403
    assert call("GET", "/api/universes", Host="evil.example")[0] == 403
    assert call("POST", "/api/journal", body, **{"Content-Type": "text/plain"})[0] == 403
    assert call("POST", "/api/journal", body, Origin=f"http://127.0.0.1:{call.port}")[0] == 200


@pytest.mark.parametrize("method, path, body, code", [
    ("GET", "/api/nothing", None, 404),
    ("GET", "/../../etc/passwd", None, 404),
    ("GET", "/api/strategies?universe=nope", None, 404),
    ("GET", "/api/strategies/ffffffffff?universe=sim", None, 404),
    ("POST", "/api/strategies", "not json", 400),
    ("POST", "/api/strategies", "[1]", 400),
    ("POST", "/api/strategies", {"universe": "sim", "spec": {"mode": "long"}}, 400),
    ("POST", "/api/strategies", {"universe": "sim"}, 400),
    ("POST", "/api/research", {"universe": "sim", "generations": 10**9}, 400),
    ("POST", "/api/paper", {"universe": "sim", "strategy": "ffff", "capital": 1}, 404),
    ("POST", "/api/journal", {"universe": "sim", "text": "x" * 100000}, 413),
])
def test_bad_requests_get_clear_answers(call, method, path, body, code):
    status, answer = call(method, path, body)
    assert status == code and answer["error"]
