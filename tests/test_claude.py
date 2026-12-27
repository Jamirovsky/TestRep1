"""Talking through Claude, against a stand-in for Anthropic's service on this computer.

The real library makes the requests, so their shape is checked too. Nothing here reaches Anthropic.
"""

import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from tradebrain import claude, cli, data
from tradebrain.assistant import respond
from tradebrain.brain import CLASSICS
from tradebrain.data import DataError, synthetic
from tradebrain.strategy import BLOCKS

SIGN_IN = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE", "ANTHROPIC_BASE_URL")


def says(text, stop="end_turn"):
    return 200, {"content": [{"type": "text", "text": text}], "stop_reason": stop}


def uses(*calls):
    return 200, {"stop_reason": "tool_use", "content": [{"type": "thinking", "thinking": "", "signature": "s"}] + [
        {"type": "tool_use", "id": f"t{i}", "name": name, "input": given} for i, (name, given) in enumerate(calls)]}


def fails(status, kind="api_error", message="no"):
    return status, {"type": "error", "error": {"type": kind, "message": message}}


class Anthropic(ThreadingHTTPServer):
    """Answers with what the test put in `script`, and keeps what was asked."""

    daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), Asked)
        self.script, self.asked, self.headers = [], [], []


class Asked(BaseHTTPRequestHandler):
    def do_GET(self):
        self.answer(*(self.server.script.pop(0) if self.server.script else (200, {"type": "model", "id": claude.MODEL, "display_name": "Claude", "created_at": "2026-01-01T00:00:00Z"})))

    def do_POST(self):
        self.server.asked.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
        self.server.headers.append(self.headers)
        status, body = self.server.script.pop(0)
        self.answer(status, body if status >= 400 else {"id": "m", "type": "message", "role": "assistant", "model": claude.MODEL, "stop_sequence": None,
                                                        "usage": {"input_tokens": 1, "output_tokens": 1}, **body})

    def answer(self, status, body):
        payload = json.dumps(body).encode()
        self.send_response(status)
        for name, value in {"Content-Type": "application/json", "Content-Length": str(len(payload)), "x-should-retry": "false"}.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args):
        pass


@pytest.fixture
def signed_out(monkeypatch, tmp_path):
    for name in SIGN_IN:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv("ANTHROPIC_CONFIG_DIR", raising=False)
    for name in ("HOME", "USERPROFILE", "APPDATA"):  # where a sign-in is kept
        monkeypatch.setenv(name, str(tmp_path / "nobody"))


@pytest.fixture
def service(monkeypatch, signed_out):
    server = Anthropic()
    threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
    monkeypatch.setenv("ANTHROPIC_API_KEY", "not-a-key")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", f"http://127.0.0.1:{server.server_address[1]}")
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def talk(market, service):
    """Say something to the brain, with Claude on and following a script."""
    claude.switch(market, True)

    def say(said, *script):
        service.script[:] = script
        return respond(market, said, lambda: talk_woke.append(said))

    talk_woke = say.woke = []
    return say


def results(service, i=-1):
    """What the tools answered, as Claude was told."""
    return [(block.get("is_error", False), block["content"]) for block in service.asked[i]["messages"][-1]["content"]]


# ---------------------------------------------------------------- a conversation


def test_claude_acts_through_its_tools(market, service, talk):
    reply = talk("Bom dia! Podes começar?", uses(("overview", {}), ("set_autopilot", {"on": True, "add_markets": False})), says("Bom dia! Já comecei."))
    assert reply["text"] == "Bom dia! Já comecei."
    assert market.memory.setting("autopilot") is True and market.memory.setting("allowed") == {"add_markets": False}
    assert [x["done"] for x in reply["links"]] == ["Piloto automático ligado", "Não pode juntar mercados sozinho"] and talk.woke
    assert [(m["who"], m["text"]) for m in market.memory.messages()] == [("you", "Bom dia! Podes começar?"), ("brain", "Bom dia! Já comecei.")]
    assert market.memory.messages()[1]["links"] == reply["links"]

    first, second = service.asked
    assert first["model"] == claude.MODEL and first["fallbacks"] == "default" and "thread" not in first and "thinking" not in first
    assert "server-side-fallback-2026-07-01" in service.headers[0]["anthropic-beta"]
    assert [t["name"] for t in first["tools"]] == list(claude.Hands.TOOLS)
    assert second["messages"][-2]["content"][0]["signature"] == "s"  # within one answer, its thoughts go back untouched
    (_, state), (_, done) = results(service)
    assert json.loads(state)["markets"][0]["market"] == "sim" and json.loads(state)["autopilot"] == "off" and json.loads(done) == "done"


def test_it_is_shown_the_recent_talk_and_the_owners_notes(market, service, talk):
    market.memory.say("news", "Welcome back.")
    talk("one", uses(("remember", {"note": "I dislike oil"})), says("first"))
    talk("two", says("second"))
    *past, last = service.asked[-1]["messages"]
    assert [(m["role"], m["content"]) for m in past] == [("user", "(I opened the app.)"), ("assistant", "Welcome back."), ("user", "one"), ("assistant", "first")]
    assert last["content"][0]["text"] == "two" and "- I dislike oil" in last["content"][1]["text"] and "autopilot is off" in last["content"][1]["text"]


def test_old_talk_is_dropped_in_blocks(market):
    starts = []
    for i in range(100):
        market.memory.say("you" if i % 2 == 0 else "brain", str(i))
        shown = claude.conversation(market, "now")
        assert len(shown) <= claude.WINDOW + 1 and shown[0]["role"] == "user" and shown[-2]["content"] == str(i)
        starts.append(shown[0]["content"])
    assert len(set(starts)) == 5  # so most messages find the earlier ones cached


def test_strategies_it_mentions_are_linked(market, service, talk):
    card = market.add_strategy("sim", CLASSICS[2])
    market.add_strategy("sim", CLASSICS[1])
    reply = talk("what is best?", uses(("list_strategies", {"market": "sim"})), says(f"{card['name']} looks best, in 2024."))
    assert reply["links"] == [{"label": card["name"], "strategy": card["id"], "universe": "sim"}]


# ---------------------------------------------------------------- when it does not work


@pytest.mark.parametrize("answer, words", [
    (fails(401, "authentication_error"), "não aceitou a sessão"), (fails(402, "billing_error"), "faturação"),
    (fails(400, "invalid_request_error", "Your credit balance is too low"), "Your credit balance is too low"),
    (fails(429, "rate_limit_error"), "limite de pedidos"), (fails(529, "overloaded_error"), "com problemas"),
])
def test_when_claude_cannot_be_reached_nothing_is_guessed(market, service, talk, answer, words):
    reply = talk("start", answer)
    assert words in reply["text"] and not reply["links"]
    assert not market.memory.setting("autopilot")  # the built-in commands would have started it
    assert market.memory.messages()[-1]["text"] == reply["text"]


def test_what_was_done_before_a_failure_is_told(market, service, talk):
    reply = talk("start and tell me how it goes", uses(("set_autopilot", {"on": True})), fails(500))
    assert "Piloto automático ligado" in reply["text"] and reply["links"] == [{"done": "Piloto automático ligado"}]


def test_no_connection(market, service, talk, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://127.0.0.1:9")
    monkeypatch.setattr("anthropic._base_client.BaseClient._calculate_retry_timeout", lambda *a: 0)
    assert "ligação à internet" in talk("hello")["text"]


def test_answers_that_end_early(market, service, talk):
    assert talk("a", says("half a tho", "max_tokens"))["text"] == "half a tho (A minha resposta ficou cortada.)"
    assert talk("b", says("", "refusal"))["text"] == "O Claude recusou responder a isso."
    assert talk("c", says(""))["text"]
    assert "mais passos" in talk("d", *[uses(("overview", {}))] * claude.STEPS)["text"]


def test_one_answer_at_a_time(market, service, talk):
    with claude.answering, pytest.raises(ValueError, match="Ainda estou a responder"):
        talk("hello?")
    assert not market.memory.messages()


# ---------------------------------------------------------------- the switch


def test_off_until_asked_for(market, monkeypatch):
    monkeypatch.setitem(sys.modules, "anthropic", None)  # importing it would fail
    assert respond(market, "help")["intent"] == "help"
    with pytest.raises(ValueError, match="pip install"):
        claude.switch(market, True)
    assert not market.memory.setting("claude")


def test_needs_a_sign_in(market, signed_out, monkeypatch, tmp_path):
    with pytest.raises(ValueError, match="ant auth login"):
        claude.switch(market, True)
    monkeypatch.setenv("ANTHROPIC_CONFIG_DIR", str(tmp_path / "gone"))
    with pytest.raises(ValueError, match="não pode ser usada"):
        claude.switch(market, True)
    assert not market.memory.setting("claude")


def test_the_switch_asks_first_whether_it_would_work(market, service, monkeypatch, capsys):
    monkeypatch.setenv("TRADEBRAIN_HOME", str(market.home))
    service.script[:] = [fails(404, "not_found_error", "model: not for you")]
    assert cli.main(["claude", "on"]) == 1 and "not for you" in capsys.readouterr().err
    assert not market.memory.setting("claude")
    assert cli.main(["claude", "on"]) == 0 and market.memory.setting("claude") is True
    service.script[:] = [uses(("set_autopilot", {"on": True})), says("Olá.")]
    capsys.readouterr()
    assert cli.main(["ask", "olá"]) == 0 and capsys.readouterr().out == "Olá.\n  [Piloto automático ligado]\n"
    assert cli.main(["claude", "off"]) == 0 and respond(market, "help")["intent"] == "help"


# ---------------------------------------------------------------- the tools


def test_every_question_tool_answers(market, service, talk):
    market.brain("sim", 1).research(generations=3, batch=20, exams=1)
    best = market.memory.strategies("sim")[0]
    market.open_paper(best["id"], "sim", 1000)
    talk("tell me everything", uses(("overview", {}), ("list_strategies", {"market": "sim"}), ("show_strategy", {"code": best["id"][:6]}),
                                    ("show_lessons", {"market": "sim"}), ("read_journal", {"market": "sim"}), ("building_blocks", {})), says("Well."))
    told = results(service)
    assert not any(failed for failed, _ in told)
    state, listed, shown, lessons, journal, blocks = (json.loads(text) for _, text in told)
    assert state["paper_accounts"][0]["name"] == best["name"] and state["markets"][0]["ideas"] == 60 and state["would_do_next"]["why"]
    assert listed["shown"][0]["id"] == best["id"] and listed["ideas_tried_in_all"] == 60
    assert shown["rules"] and shown["development"]["trades"] and lessons["blocks"] and journal and len(blocks["blocks"]) == len(BLOCKS)


def test_the_owner_can_have_a_strategy_tested_but_not_examined(market, service, talk):
    rules = {"market": "sim", "mode": "long", "entry": [{"block": "donchian", "params": {"n": 20}}], "max_hold": 20}
    reply = talk("buy a 20-day high, sell after 20 days", uses(("test_strategy", rules)), says("Tested."))
    [card] = market.memory.strategies("sim")
    assert card["origin"] == "user" and card["status"] == "idea" and market.memory.looks("sim") == 0
    assert reply["links"] == [{"done": f"{card['name']} testada em sim"}]
    [(failed, told)] = results(service)
    assert not failed and "sealed" in json.loads(told)["unseen_data"] and "holdout" not in told

    many = [("test_strategy", {**rules, "max_hold": n}) for n in (5, 10, 40, 80)]
    talk("try every length", uses(*many), says("Three."))
    assert [failed for failed, _ in results(service)] == [False] * 3 + [True] and market.memory.ideas("sim") == 4
    talk("nonsense", uses(("test_strategy", {**rules, "entry": [{"block": "tea leaves"}]})), says("I cannot."))
    assert results(service)[0][0] and market.memory.ideas("sim") == 4


def test_steering(market, service, talk):
    talk("more breakouts, no shorts, sim first", uses(("steer", {"favour": ["breakout"], "avoid": ["short"], "study_first": "sim"})), says("Done."))
    assert market.memory.setting("taste") == {"favour": ["breakout"], "avoid": ["both", "short"]} and market.memory.setting("focus") == "sim"
    talk("mars first", uses(("steer", {"avoid": ["trend"], "study_first": "mars"}), ("steer", {"favour": ["luck"]})), says("No such market."))
    assert all(failed for failed, _ in results(service))
    assert market.memory.setting("taste")["avoid"] == ["both", "short"] and market.memory.setting("focus") == "sim"
    reply = talk("forget all that", uses(("steer", {"forget_all": True})), says("Forgotten."))
    assert not market.memory.setting("taste") and market.memory.setting("focus") is None and reply["links"] == [{"done": "Preferências esquecidas"}]


def test_markets_and_paper_accounts(market, service, talk, monkeypatch):
    monkeypatch.setattr(data, "fetch", lambda source, symbols, *a: [synthetic(s, 1, n=900) for s in symbols])
    reply = talk("add now and agilent", uses(("add_market", {"symbols": ["NOW", "a"]})), says("Loaded."))
    assert market.universe("now-a")["symbols"] == ["NOW", "A"] and reply["links"] == [{"done": "Mercado now-a adicionado"}]
    talk("add crypto", uses(("add_market", {"ready_made": "crypto-majors"}), ("add_market", {})), says("Loaded."))
    assert market.universe("crypto-majors")["source"] == "binance" and [failed for failed, _ in results(service)] == [False, True]
    monkeypatch.setattr(data, "fetch", lambda *a: (_ for _ in ()).throw(DataError("Yahoo has never heard of it")))
    reply = talk("add ZZZZ", uses(("add_market", {"symbols": ["ZZZZ"]})), says("Not found."))
    assert "never heard of it" in results(service)[0][1] and not reply["links"]

    card = market.add_strategy("sim", CLASSICS[2])
    reply = talk("follow it", uses(("follow_on_paper", {"code": card["id"][:4], "capital": 500})), says(f"Following {card['name']}."))
    [account] = market.memory.papers()
    assert account["capital"] == 500 and [x.get("done") or x["strategy"] for x in reply["links"]] == [f"A seguir {card['name']} com dinheiro fictício", card["id"]]
    talk("stop that", uses(("stop_following", {"account": account["id"]}), ("stop_following", {"account": 99})), says("Stopped."))
    assert market.memory.papers()[0]["stop_ts"] and [failed for failed, _ in results(service)] == [False, True]
