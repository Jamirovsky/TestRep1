import http.client
import json
import sqlite3
import threading
import time

import pytest

from tradebrain import server
from tradebrain.brain import CLASSICS
from tradebrain.memory import Memory
from tradebrain.server import App, Worker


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
    app.shutdown()
    app.server_close()


def finished(call):
    deadline = time.time() + 30
    while call("GET", "/api/research")[1]["active"] and time.time() < deadline:
        time.sleep(0.05)
    return call("GET", "/api/research")[1]


def test_full_session(call):
    status, page = call("GET", "/")
    assert status == 200 and "<!doctype html>" in page.lower()
    assert call("GET", "/api/universes")[1][0]["name"] == "sim"
    assert call("GET", "/api/vocabulary")[1]["blocks"]
    status, card = call("POST", "/api/strategies", {"universe": "sim", "spec": CLASSICS[2]})
    assert status == 200 and card["origin"] == "user"
    status, full = call("GET", f"/api/strategies/{card['id']}?universe=sim")
    assert status == 200 and full["holdout_curve"] is None and full["rules"]
    assert call("POST", f"/api/strategies/{card['id']}/exam", {"universe": "sim"})[0] == 200
    assert finished(call)["stage"] == "finished"
    assert call("GET", f"/api/strategies/{card['id']}?universe=sim")[1]["status"] != "idea"
    assert call("POST", "/api/research", {"universe": "sim", "generations": 2, "batch": 5, "exams": 0})[0] == 200
    job = finished(call)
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
    assert "Já estou a trabalhar" in call("POST", "/api/research", big)[1]["error"]
    call("POST", "/api/research/stop", {})
    assert finished(call)["stage"] == "stopped"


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


def test_autopilot_through_the_page(call, monkeypatch):
    from tradebrain import autopilot
    monkeypatch.setattr(autopilot, "FRONTIER", [])
    monkeypatch.setattr(autopilot, "MIN_IDEAS", 60)
    monkeypatch.setattr(autopilot, "IDEAS_PER_BAR", 0)
    monkeypatch.setattr(autopilot, "STEP_IDEAS", 40)
    first = call("GET", "/api/home")[1]
    assert first["on"] is False and first["studies"][0]["stage"] == "studying" and first["allowed"]["add_markets"] is True
    assert call("POST", "/api/hello", {})[1]["text"] and call("POST", "/api/hello", {})[1]["text"] is None  # greets once
    assert call("POST", "/api/autopilot", {"add_markets": False})[0] == 200
    assert call("GET", "/api/home")[1]["allowed"]["add_markets"] is False
    for bad in ({"on": "yes"}, {"real_money": True}):
        assert call("POST", "/api/autopilot", bad)[0] == 400

    assert "Piloto automático ligado" in call("POST", "/api/say", {"text": "start"})[1]["text"]
    deadline = time.time() + 60
    while call("GET", "/api/home")[1]["now"].get("stage") != "rest" and time.time() < deadline:
        time.sleep(0.1)
    done = call("GET", "/api/home")[1]
    assert done["now"]["stage"] == "rest" and done["now"]["until"] > time.time() and done["studies"][0]["stage"] == "done"
    assert {"research", "settle", "rest"} <= {a["kind"] for a in done["activity"]}

    # What you ask for goes first, even while the autopilot is on, and it carries on afterwards.
    assert call("POST", "/api/research", {"universe": "sim", "generations": 1, "batch": 5, "exams": 0})[0] == 200
    assert finished(call)["stage"] == "finished"
    assert call("POST", "/api/say", {"text": "pause"})[1]["intent"] == "pause"
    assert call("GET", "/api/home")[1]["on"] is False  # at once, though the batch in hand is finished first
    deadline = time.time() + 30
    while call("GET", "/api/home")[1]["now"]["stage"] != "off" and time.time() < deadline:
        time.sleep(0.05)
    assert call("GET", "/api/home")[1]["now"]["stage"] == "off"
    assert call("POST", "/api/say", {"text": ""})[0] == 400


def test_the_page_hears_of_news(call, market, monkeypatch):
    start = call("GET", "/api/messages?after=0")[1]
    assert start == {"last": 0, "said": [], "claude": False} and call("GET", "/api/messages")[0] == 400
    call("POST", "/api/say", {"text": "help"})
    heard = call("GET", "/api/messages?after=0")[1]
    assert [m["who"] for m in heard["said"]] == ["brain"] and heard["last"] == 2

    monkeypatch.setattr("tradebrain.autopilot.Autopilot.step", lambda self: 1 / 0)
    news = lambda: call("GET", "/api/messages?after=2")[1]["said"]
    for on in (True, False, True, False, True):
        call("POST", "/api/autopilot", {"on": on})
        time.sleep(0.2)
    assert [m["who"] for m in news()] == ["news"] and "division by zero" in news()[0]["text"]  # told once, not every time


def test_the_worker_outlives_a_locked_memory(tmp_path, monkeypatch):
    setting, failures = Memory.setting, [sqlite3.OperationalError("database is locked")]

    def locked_once(self, *args):
        if failures:
            raise failures.pop()
        return setting(self, *args)

    monkeypatch.setattr(Memory, "setting", locked_once)
    monkeypatch.setattr(server, "RECOVER", 0.01)
    worker, done = Worker(tmp_path), threading.Event()
    try:
        worker.ask("sim", None, lambda *args: done.set() or {"stage": "finished"})
        assert done.wait(10) and not failures and worker.thread.is_alive()
    finally:
        worker.close()
