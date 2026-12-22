"""The web app: a small JSON API and one page, on the standard library's HTTP server.

It is a single-user tool. It listens on this computer only, and refuses requests that a
web page from another site could forge.
"""

from __future__ import annotations

import json
import re
import sys
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from urllib.parse import parse_qs, urlsplit

from . import data
from .strategy import MAX_ENTRY, MAX_EXIT, MAX_HOLD, MODES, STOP_ATR, STOP_KINDS, TAKE_ATR, VOL_TARGET
from .workspace import Workspace, vocabulary

MAX_BODY = 64 * 1024
LIMITS = {"generations": (1, 500), "batch": (1, 500), "exams": (0, 20)}


class Research:
    """The one research run the server may have going, in a background thread."""

    def __init__(self, home):
        self.home, self.lock, self.stop = home, threading.Lock(), threading.Event()
        self.thread: threading.Thread | None = None
        self.status: dict = {"active": False}

    def start(self, universe: str, focus: str | None, **settings) -> None:
        with self.lock:
            if self.thread and self.thread.is_alive():
                raise ValueError("a research run is already going; wait for it or stop it first")
            self.stop.clear()
            self.status = {"active": True, "universe": universe, "focus": focus, "stage": "starting"}
            self.thread = threading.Thread(target=self._work, args=(universe, focus, settings), daemon=True)
            self.thread.start()

    def _work(self, universe, focus, settings) -> None:
        workspace = Workspace(self.home)
        try:
            summary = workspace.brain(universe).research(
                focus=focus, on_progress=lambda p: self.status.update(p), should_stop=self.stop.is_set, **settings)
            self.status = {**self.status, "active": False, "stage": summary["state"], "run_id": summary["run_id"],
                           "examined": [{k: c[k] for k in ("id", "name", "status")} for c in summary["examined"]]}
        except Exception as err:
            traceback.print_exc()
            self.status = {**self.status, "active": False, "stage": "error", "error": str(err)}
        finally:
            workspace.memory.close()


def whole(body: dict, key: str, default: int) -> int:
    value, (low, high) = body.get(key, default), LIMITS[key]
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ValueError(f"{key} must be a whole number from {low} to {high}")
    return value


def text(body: dict, key: str, limit: int = 200) -> str:
    value = body.get(key)
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ValueError(f"{key} is required (at most {limit} characters)")
    return value.strip()


# ---------------------------------------------------------------- routes: (method, pattern) -> function


def list_universes(ws, job, query, body):
    out = []
    for u in ws.memory.universes():
        lab = ws.lab(u["name"])
        out.append(u | {"holdout_from": data.iso(u["holdout_start"]),
                        "from": data.iso(min(b.ts[0] for b in lab.full)), "to": data.iso(max(b.ts[-1] for b in lab.full))})
    return out


def create_universe(ws, job, query, body):
    name, source = text(body, "name", 40), text(body, "source", 20)
    if source in ("trend", "noise"):
        return ws.create_synthetic(name, source)
    symbols = body.get("symbols")
    if not isinstance(symbols, list) or not 1 <= len(symbols) <= 30:
        raise ValueError("list between 1 and 30 symbols")
    return ws.fetch(name, source, symbols, text(body, "interval", 5), text(body, "start", 30))


def get_vocabulary(ws, job, query, body):
    return {"blocks": vocabulary(), "modes": MODES, "stop_kinds": STOP_KINDS, "stop_atr": STOP_ATR, "take_atr": TAKE_ATR,
            "max_hold": MAX_HOLD, "vol_target": VOL_TARGET, "max_entry": MAX_ENTRY, "max_exit": MAX_EXIT}


def brain_state(ws, job, query, body):
    u = ws.universe(query.get("universe", ""))["name"]
    return {"lessons": ws.memory.lessons(u), "methods": [{"op": op, "kept": won, "tried": n} for op, (won, n)
                                                         in sorted(ws.memory.op_record(u).items())],
            "teachers": ws.memory.teachers(u), "runs": ws.memory.runs(u), "journal": ws.memory.journal(u)}


def start_research(ws, job, query, body):
    universe = ws.universe(text(body, "universe", 40))["name"]
    focus = ws.memory.find(text(body, "focus", 10)) if body.get("focus") else None
    job.start(universe, focus, generations=whole(body, "generations", 20), batch=whole(body, "batch", 40),
              exams=whole(body, "exams", 1 if focus else 3))
    return job.status


def stop_research(ws, job, query, body):
    job.stop.set()
    return job.status


def add_note(ws, job, query, body):
    ws.memory.write_journal(text(body, "text", 4000), ws.universe(text(body, "universe", 40))["name"], author="you")
    return {"ok": True}


def open_paper(ws, job, query, body):
    capital = body.get("capital", 10000)
    if isinstance(capital, bool) or not isinstance(capital, (int, float)):
        raise ValueError("capital must be a number")
    return {"id": ws.open_paper(ws.memory.find(text(body, "strategy", 10)), text(body, "universe", 40), float(capital))}


def stop_paper(ws, job, query, body, paper_id):
    ws.stop_paper(int(paper_id))
    return {"ok": True}


ID = r"([0-9a-f]{4,10})"
ROUTES = [(method, re.compile(pattern), fn) for method, pattern, fn in [
    ("GET", r"/api/universes", list_universes),
    ("POST", r"/api/universes", create_universe),
    ("POST", r"/api/universes/([A-Za-z0-9_-]+)/update", lambda ws, job, q, b, name: ws.update(name)),
    ("GET", r"/api/vocabulary", get_vocabulary),
    ("GET", r"/api/strategies", lambda ws, job, q, b: ws.memory.strategies(ws.universe(q.get("universe", ""))["name"])),
    ("POST", r"/api/strategies", lambda ws, job, q, b: ws.add_strategy(text(b, "universe", 40), b.get("spec"))),
    ("GET", rf"/api/strategies/{ID}", lambda ws, job, q, b, sid: ws.inspect(ws.memory.find(sid), q.get("universe", ""))),
    ("POST", rf"/api/strategies/{ID}/exam",
     lambda ws, job, q, b, sid: ws.brain(text(b, "universe", 40)).examine(ws.memory.find(sid))),
    ("GET", r"/api/brain", brain_state),
    ("POST", r"/api/journal", add_note),
    ("GET", r"/api/research", lambda ws, job, q, b: job.status),
    ("POST", r"/api/research", start_research),
    ("POST", r"/api/research/stop", stop_research),
    ("GET", r"/api/paper", lambda ws, job, q, b: ws.paper_report()),
    ("POST", r"/api/paper", open_paper),
    ("POST", r"/api/paper/(\d{1,9})/stop", stop_paper),
]]


class Handler(BaseHTTPRequestHandler):
    server: "App"
    protocol_version = "HTTP/1.1"

    def do_GET(self):
        self._serve("GET")

    def do_POST(self):
        self._serve("POST")

    def _trusted(self, method: str) -> bool:
        """Only this computer's own page may call us, whatever site the browser is visiting."""
        port = self.server.server_address[1]
        ours = {f"{host}:{port}" for host in ("127.0.0.1", "localhost")}
        if self.headers.get("Host") not in ours:
            return False
        origin = self.headers.get("Origin")
        if origin is not None and origin not in {f"http://{h}" for h in ours}:
            return False
        return method == "GET" or self.headers.get("Content-Type", "").split(";")[0] == "application/json"

    def _serve(self, method: str) -> None:
        url = urlsplit(self.path)
        size = self.headers.get("Content-Length", "0")
        if not size.isdigit() or int(size) > MAX_BODY:
            self.close_connection = True
            return self._reply(413, {"error": "request too large"})
        raw = self.rfile.read(int(size))
        if not self._trusted(method):
            return self._reply(403, {"error": "request refused"})
        if method == "GET" and url.path == "/":
            page = files("tradebrain").joinpath("web/index.html").read_bytes()
            return self._reply(200, page, "text/html; charset=utf-8")
        for verb, pattern, fn in ROUTES:
            match = pattern.fullmatch(url.path)
            if verb == method and match:
                return self._call(fn, match.groups(), {k: v[0] for k, v in parse_qs(url.query).items()}, raw)
        self._reply(404, {"error": "not found"})

    def _call(self, fn, groups, query, raw) -> None:
        workspace = Workspace(self.server.home)
        try:
            body = json.loads(raw) if raw else {}
            if not isinstance(body, dict):
                raise ValueError("the request body must be a JSON object")
            status, answer = 200, fn(workspace, self.server.job, query, body, *groups)
        except KeyError as err:
            status, answer = 404, {"error": str(err.args[0]) if err.args else "not found"}
        except ValueError as err:  # includes DataError, SpecError and bad JSON
            status, answer = 400, {"error": str(err)}
        except Exception:
            traceback.print_exc()
            status, answer = 500, {"error": "something broke on the server; see its console"}
        finally:
            workspace.memory.close()
        self._reply(status, answer)

    def _reply(self, status: int, answer, kind: str = "application/json") -> None:
        payload = answer if isinstance(answer, bytes) else json.dumps(answer, allow_nan=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'none'; img-src data:; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
                                                    "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, format, *args) -> None:
        if len(args) > 1 and str(args[1]) >= "400":
            sys.stderr.write(f"{self.command} {self.path} -> {args[1]}\n")


class App(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, home, port: int):
        super().__init__(("127.0.0.1", port), Handler)
        self.home, self.job = home, Research(home)


def serve(home, port: int) -> None:
    app = App(home, port)
    print(f"TradeBrain is at http://127.0.0.1:{app.server_address[1]}  (Ctrl-C to stop)")
    try:
        app.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped. Everything learned is saved.")
    finally:
        app.job.stop.set()
        app.server_close()
