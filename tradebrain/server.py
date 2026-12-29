"""The web app: a small JSON API and one page, on the standard library's HTTP server.

It is a single-user tool. It listens on this computer only, and refuses requests that a
web page from another site could forge.
"""

from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
import traceback
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from urllib.parse import parse_qs, urlsplit

from . import claude, data
from .assistant import respond
from .autopilot import ALLOWED, Autopilot, briefing, study
from .memory import now
from .strategy import (EXTRAS, MAX_ENTRY, MAX_EXIT, MAX_HOLD, MODES, STOP_ATR, STOP_KINDS, TAKE_ATR,
                       VOL_TARGET)
from .workspace import Workspace, vocabulary

MAX_BODY = 64 * 1024
RECOVER = 60  # seconds before trying again when the memory file cannot be used
FIELDS = {"name": "o nome", "text": "o texto", "start": "a data de início", "universe": "o mercado"}  # as the page calls them
LIMITS = {"generations": (1, 500), "batch": (1, 500), "exams": (0, 20)}


class Worker:
    """The one thread that does the heavy work: what you ask for first, the autopilot otherwise.

    The autopilot steps aside as soon as you ask for something; its results so far are kept.
    """

    workspace = Workspace

    def __init__(self, home):
        self.home, self.wake = home, threading.Condition()
        self.job: tuple | None = None  # what you asked for: (function, universe, focus)
        self.status: dict = {"active": False}  # of what you asked for
        self.autopilot: dict = {"stage": "idle"}  # what the autopilot is doing
        self.closing = self.cancel = self.interrupt = False
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    # -- called by requests

    def ask(self, universe: str, focus: str | None, work) -> None:
        with self.wake:
            if self.status["active"]:
                raise ValueError("Já estou a trabalhar numa coisa que pediste; espera que acabe ou para-a primeiro")
            self.cancel, self.interrupt = False, True
            self.status = {"active": True, "universe": universe, "focus": focus, "stage": "starting"}
            self.job = (work, universe, focus)
            self.wake.notify_all()

    def nudge(self) -> None:
        """Settings changed: drop the current step and think again."""
        with self.wake:
            self.interrupt = True
            self.wake.notify_all()

    def close(self) -> None:
        self.closing = self.cancel = True
        self.nudge()
        self.thread.join(30)

    # -- the thread

    def _run(self) -> None:
        """Keep the thread alive when even the memory file cannot be used, e.g. locked or on a full disk."""
        while not self.closing:
            try:
                self._loop()
            except Exception as err:
                traceback.print_exc()
                with self.wake:
                    if self.status["active"] and self.job is None:  # it was taken, and is lost
                        self.status = {**self.status, "active": False, "stage": "error", "error": str(err)}
                    self.autopilot = {"stage": "error", "why": str(err)}
                    self.wake.wait_for(lambda: self.closing or self.interrupt, RECOVER)

    def _loop(self) -> None:
        pause = 0.0
        while not self.closing:
            with self.wake:
                if self.job is None and not self.interrupt and pause > 0:
                    self.wake.wait(min(pause, 3600))
                job, self.job, self.interrupt = self.job, None, False
            if self.closing:
                return
            workspace = self.workspace(self.home)
            try:
                pause = self._ask_for(workspace, *job) if job else self._autopilot(workspace)
            finally:
                workspace.memory.close()

    def _ask_for(self, workspace, work, universe, focus) -> float:
        try:
            done = work(workspace, lambda p: self.status.update(p), lambda: self.cancel)
            self.status = {**self.status, "active": False, **done}
        except Exception as err:
            traceback.print_exc()
            self.status = {**self.status, "active": False, "stage": "error", "error": str(err)}
        return 0

    def _autopilot(self, workspace) -> float:
        if not workspace.memory.setting("autopilot", False):
            self.autopilot = {"stage": "off"}
            return 3600
        pilot = Autopilot(workspace, lambda: self.interrupt or self.closing, lambda p: self.autopilot.update(p))
        try:
            self.autopilot = {"stage": "thinking"}
            action = pilot.step()
        except Exception as err:
            traceback.print_exc()
            workspace.memory.log("error", None, "Algo se avariou enquanto eu trabalhava.", f"{err}. Tento outra vez daqui a uns minutos.")
            words = f"Algo se avariou enquanto eu trabalhava: {err}. Vou tentando de novo, de poucos em poucos minutos."
            if words not in (m["text"] for m in workspace.memory.messages(5)):  # once is enough
                workspace.memory.say("news", words)
            self.autopilot = {"stage": "error", "why": str(err)}
            return 300
        return max(1.0, action.detail["until"] - time.time()) if action.kind == "rest" else 0


def whole(body: dict, key: str, default: int) -> int:
    value, (low, high) = body.get(key, default), LIMITS[key]
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ValueError(f"{key} tem de ser um número inteiro de {low} a {high}")
    return value


def text(body: dict, key: str, limit: int = 200) -> str:
    value = body.get(key)
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ValueError(f"falta preencher {FIELDS.get(key, key)} ({limit} caracteres no máximo)")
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
        raise ValueError("indica entre 1 e 30 símbolos")
    return ws.fetch(name, source, symbols, text(body, "interval", 5), text(body, "start", 30))


def get_vocabulary(ws, job, query, body):
    return {"blocks": vocabulary(), "modes": MODES, "stop_kinds": STOP_KINDS, "stop_atr": STOP_ATR, "take_atr": TAKE_ATR,
            "max_hold": MAX_HOLD, "vol_target": VOL_TARGET, **EXTRAS, "max_entry": MAX_ENTRY, "max_exit": MAX_EXIT}


def brain_state(ws, job, query, body):
    u = ws.universe(query.get("universe", ""))["name"]
    return {"lessons": ws.memory.lessons(u), "methods": [{"op": op, "kept": won, "tried": n} for op, (won, n)
                                                         in sorted(ws.memory.op_record(u).items())],
            "teachers": ws.memory.teachers(u), "runs": ws.memory.runs(u), "journal": ws.memory.journal(u)}


def start_research(ws, job, query, body):
    universe = ws.universe(text(body, "universe", 40))["name"]
    focus = ws.memory.find(text(body, "focus", 10)) if body.get("focus") else None
    settings = {"generations": whole(body, "generations", 20), "batch": whole(body, "batch", 40),
                "exams": whole(body, "exams", 1 if focus else 3)}

    def work(own, on_progress, should_stop):
        s = own.brain(universe).research(focus=focus, on_progress=on_progress, should_stop=should_stop, **settings)
        return {"stage": s["state"], "run_id": s["run_id"], "examined": [{k: c[k] for k in ("id", "name", "status")} for c in s["examined"]]}

    job.ask(universe, focus, work)
    return job.status


def start_exam(ws, job, query, body, sid):
    universe, sid = ws.universe(text(body, "universe", 40))["name"], ws.memory.find(sid)

    def work(own, on_progress, should_stop):
        card = own.brain(universe).examine(sid, on_progress, should_stop)
        return {"stage": "stopped" if card["status"] == "idea" else "finished"}

    job.ask(universe, None, work)
    return job.status


def stop_research(ws, job, query, body):
    job.cancel = True
    return job.status


def home(ws, job, query, body):
    memory = ws.memory
    return {"on": memory.setting("autopilot", False), "now": job.autopilot, "asked": job.status,
            "allowed": {**ALLOWED, **(memory.setting("allowed") or {})}, "taste": memory.setting("taste") or {}, "focus": memory.setting("focus"),
            "studies": [asdict(study(ws, u)) for u in memory.universes()], "activity": memory.activity(25), "messages": memory.messages(30),
            "reality": memory.reality(), "claude": memory.setting("claude", False)}


def set_autopilot(ws, job, query, body):
    if not set(body) <= {"on", *ALLOWED} or not all(isinstance(v, bool) for v in body.values()):
        raise ValueError(f"envia true ou false para: on, {', '.join(ALLOWED)}")
    if "on" in body:
        ws.memory.set("autopilot", body["on"])
    ws.memory.set("allowed", {**(ws.memory.setting("allowed") or {}), **{k: v for k, v in body.items() if k != "on"}})
    job.nudge()
    return {"ok": True}


def say(ws, job, query, body):
    return respond(ws, text(body, "text", 4000), job.nudge)


def set_claude(ws, job, query, body):
    if not isinstance(body.get("on"), bool):
        raise ValueError("on tem de ser true ou false")
    claude.switch(ws, body["on"])
    return {"ok": True}


def hello(ws, job, query, body):
    """The owner is here. After an absence, open with a briefing."""
    seen, ago = ws.memory.setting("seen_at"), datetime.now(timezone.utc) - timedelta(minutes=30)
    if seen and datetime.fromisoformat(seen.replace("Z", "+00:00")) > ago:
        ws.memory.set("seen_at", now())
        return {"text": None}
    words = briefing(ws, seen)
    ws.memory.set("seen_at", now())
    ws.memory.say("news", words)
    return {"text": words}


def messages(ws, job, query, body):
    """What the brain has said after a message the page knows of, to read it out or show a notification."""
    recent, after = ws.memory.messages(1), query.get("after", "")
    if not after.isdecimal():
        raise ValueError("after tem de ser o número de uma mensagem")
    return {"last": recent[0]["id"] if recent else 0, "claude": ws.memory.setting("claude", False),
            "said": [m for m in ws.memory.messages(20, int(after)) if m["who"] != "you"]}


def add_note(ws, job, query, body):
    ws.memory.write_journal(text(body, "text", 4000), ws.universe(text(body, "universe", 40))["name"], author="you")
    return {"ok": True}


def open_paper(ws, job, query, body):
    capital = body.get("capital", 10000)
    if isinstance(capital, bool) or not isinstance(capital, (int, float)):
        raise ValueError("o capital tem de ser um número")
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
    ("POST", rf"/api/strategies/{ID}/exam", start_exam),
    ("GET", r"/api/home", home),
    ("POST", r"/api/autopilot", set_autopilot),
    ("POST", r"/api/say", say),
    ("POST", r"/api/claude", set_claude),
    ("POST", r"/api/hello", hello),
    ("GET", r"/api/messages", messages),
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
    routes, package, workspace = ROUTES, "tradebrain", Workspace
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
            return self._reply(413, {"error": "pedido demasiado grande"})
        raw = self.rfile.read(int(size))
        if not self._trusted(method):
            return self._reply(403, {"error": "pedido recusado"})
        if method == "GET" and url.path == "/":
            page = files(self.package).joinpath("web/index.html").read_bytes()
            return self._reply(200, page, "text/html; charset=utf-8")
        for verb, pattern, fn in self.routes:
            match = pattern.fullmatch(url.path)
            if verb == method and match:
                return self._call(fn, match.groups(), {k: v[0] for k, v in parse_qs(url.query).items()}, raw)
        self._reply(404, {"error": "não encontrado"})

    def _call(self, fn, groups, query, raw) -> None:
        workspace = self.workspace(self.server.home)
        try:
            body = json.loads(raw) if raw else {}
            if not isinstance(body, dict):
                raise ValueError("o corpo do pedido tem de ser um objeto JSON")
            status, answer = 200, fn(workspace, self.server.job, query, body, *groups)
        except KeyError as err:
            status, answer = 404, {"error": str(err.args[0]) if err.args else "não encontrado"}
        except ValueError as err:  # includes DataError, SpecError and bad JSON
            status, answer = 400, {"error": str(err)}
        except Exception:
            traceback.print_exc()
            status, answer = 500, {"error": "algo se avariou no programa; vê a janela onde ele está a correr"}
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
    allow_reuse_address = os.name != "nt"  # on Windows it would let a second brain share the port and the database
    job = None

    def __init__(self, home, port: int, handler=Handler, worker=Worker):
        super().__init__(("127.0.0.1", port), handler)
        self.home, self.job = home, worker(home)

    def server_close(self) -> None:
        super().server_close()
        if self.job:  # there is none when the port was already taken
            self.job.close()


def serve(home, port: int) -> None:
    app = App(home, port)
    print(f"O TradeBrain está em http://127.0.0.1:{app.server_address[1]}  (Ctrl-C para parar)")
    try:
        app.serve_forever()
    except KeyboardInterrupt:
        print("\nParado. Tudo o que aprendi está guardado.")
    finally:
        app.server_close()
