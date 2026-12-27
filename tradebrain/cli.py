"""Command line: tradebrain <command>. Run `tradebrain --help`."""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from . import __version__, data
from .strategy import describe
from .workspace import Workspace


def table(rows: list[list], head: list[str]) -> str:
    cells = [head, *[[str(c) for c in r] for r in rows]]
    widths = [max(len(r[i]) for r in cells) for i in range(len(head))]
    return "\n".join("  ".join(c.ljust(w) for c, w in zip(r, widths)).rstrip() for r in [head, ["-" * w for w in widths], *cells[1:]])


def pct(x) -> str:
    return "-" if x is None else f"{x:+.1%}"


def show_card(ws: Workspace, sid: str, universe: str) -> None:
    c = ws.inspect(sid, universe)
    print(f"{c['name']}  [{c['id']}]  {c['status'].upper()} on {universe}")
    for label, words in c["rules"].items():
        print(f"  {label}: {words}")
    print(f"  Invented by: {c['origin']}" + (f" from {', '.join(c['parents'])}" if c["parents"] else ""))
    columns = [("Development", c["dev"])] + ([("Holdout", c["holdout"])] if c["holdout"] else [])
    rows = [[label, *(fmt(m[key]) for _, m in columns)] for label, key, fmt in [
        ("Period", "from", str), ("  to", "to", str), ("Sharpe", "sharpe", "{:.2f}".format),
        ("Sharpe without market exposure", "alpha_sharpe", "{:.2f}".format), ("Yearly return", "cagr", pct),
        ("Worst drawdown", "max_drawdown", pct), ("Trades", "trades", str), ("Time in market", "exposure", "{:.0%}".format),
        ("Buy and hold: yearly return", "market_cagr", pct), ("Buy and hold: Sharpe", "market_sharpe", "{:.2f}".format)]]
    print("\n" + table(rows, ["", *(name for name, _ in columns)]))
    if not c["holdout"]:
        print("\nHoldout results are sealed until this strategy passes its exam: tradebrain exam", c["id"][:6], "-u", universe)
    for g in c["gates"]:
        print(f"  [{'pass' if g['passed'] else 'FAIL'}] {g['label']}: {g['detail']}")


# ---------------------------------------------------------------- commands


def cmd_data_fetch(ws, a):
    u = ws.fetch(a.name, a.source, a.symbols, a.interval, a.start, cost_bps=a.cost_bps, borrow_annual=a.borrow)
    announce(u)


def cmd_data_import(ws, a):
    announce(ws.create(a.name, [data.read_csv(p) for p in a.files], "csv", a.interval, cost_bps=a.cost_bps, borrow_annual=a.borrow))


def cmd_data_demo(ws, a):
    announce(ws.create_synthetic(a.name or f"demo-{a.kind}", a.kind, a.seed))
    print("This is made-up data. It shows how the brain behaves, not how markets do.")


def announce(u):
    print(f"Universe {u['name']!r}: {', '.join(u['symbols'])} ({u['interval']} bars, {u['cost_bps']:g} bps per fill)")
    print(f"Holdout sealed from {data.iso(u['holdout_start'])} on.")


def cmd_data_update(ws, a):
    show_added(ws.update(a.name))


def cmd_data_append(ws, a):
    show_added(ws.append(a.name, [data.read_csv(p) for p in a.files]))


def show_added(added):
    print("New bars: " + ", ".join(f"{s} +{n}" for s, n in added.items()))


def cmd_data_list(ws, a):
    rows = [[u["name"], u["source"], u["interval"], ",".join(u["symbols"]), data.iso(u["holdout_start"]), u["trials"], u["looks"]]
            for u in ws.memory.universes()]
    print(table(rows, ["universe", "source", "bars", "symbols", "holdout from", "ideas tried", "holdout looks"]) if rows else
          "No market data yet. Try: tradebrain data demo")


def cmd_research(ws, a):
    focus = ws.memory.find(a.develop) if a.develop else None

    def progress(p):
        if p["stage"] == "inventing":
            print(f"\rgeneration {p['generation']}/{p['generations']}  ideas {p['trials']}  best {p['best']:.2f}  "
                  f"kinds {p['kinds']}   ", end="", flush=True)
        elif p["stage"] == "luck":
            print(f"\rmeasuring luck on coin-flip markets  {p['done']:,}/{p['of']:,} ideas   ", end="", flush=True)
        else:
            print(f"\nexam: {p['last']}", end="", flush=True)

    try:
        brain = ws.brain(a.universe, a.seed)
        brain.research(a.generations, a.batch, (1 if focus else 3) if a.exams is None else a.exams, focus, progress)
    except KeyboardInterrupt:
        print("\nInterrupted. Everything tested so far is remembered.")
        return 130
    print("\n\n" + ws.memory.journal(a.universe, 1)[0]["text"])


def cmd_list(ws, a):
    ws.universe(a.universe)
    rows = [[c["id"][:6], c["status"], f"{c['score']:.2f}", "-" if c["confidence"] is None else f"{c['confidence']:.0%}",
             f"{c['holdout']['sharpe']:.2f}" if c["holdout"] else "-", c["niche"], c["origin"]]
            for c in ws.memory.strategies(a.universe, a.status)]
    print(table(rows[:a.limit], ["id", "status", "dev score", "confidence", "holdout sharpe", "kind", "origin"]) if rows else
          f"Nothing to show. Try: tradebrain research -u {a.universe}")
    if len(rows) > a.limit:
        print(f"... and {len(rows) - a.limit} more; use --limit or --status to see them")


def cmd_show(ws, a):
    sid = ws.memory.find(a.id)
    if a.json:
        print(json.dumps(ws.memory.spec(sid), indent=2))
    else:
        show_card(ws, sid, a.universe or ws.memory.homes(sid)[0])


def cmd_add(ws, a):
    card = ws.add_strategy(a.universe, json.loads(sys.stdin.read() if a.file == "-" else Path(a.file).read_text()))
    show_card(ws, card["id"], a.universe)


def cmd_exam(ws, a):
    sid = ws.memory.find(a.id)
    ws.brain(a.universe).examine(sid)
    show_card(ws, sid, a.universe)


def cmd_lessons(ws, a):
    ws.universe(a.universe)
    print(table([[x["role"], x["label"], x["family"], x["trials"], f"{x['lift']:+.2f}"] for x in ws.memory.lessons(a.universe)],
                ["role", "block", "family", "trials", "score vs average"]))
    print("\nLearned from: " + ", ".join(ws.memory.teachers(a.universe)))


def cmd_journal(ws, a):
    if a.note:
        ws.memory.write_journal(a.note, a.universe and ws.universe(a.universe)["name"], author="you")
    for entry in reversed(ws.memory.journal(a.universe, a.limit)):
        print(f"[{entry['at']}] {entry['author']}\n{entry['text']}\n")


def cmd_paper_start(ws, a):
    pid = ws.open_paper(ws.memory.find(a.id), a.universe, a.capital)
    print(f"Paper account {pid} opened. It trades from the next new bar; run `tradebrain data update {a.universe}` to bring bars in.")


def cmd_paper_stop(ws, a):
    ws.stop_paper(a.account)
    print(f"Paper account {a.account} stopped.")


def cmd_paper_status(ws, a):
    report = ws.paper_report()
    if not report:
        print("No paper accounts. Try: tradebrain paper start <strategy id> -u <universe>")
    for p in report:
        print(f"#{p['id']} {p['name']} on {p['universe']} since {p['since']}" + (f", stopped {p['stopped']}" if p["stopped"] else ""))
        print(f"  equity {p['equity']:,.2f} ({pct(p['return'])}, buy and hold {pct(p['market_return'])}) over {p['bars']} bars")
        if p["positions"]:
            print("  " + table([[x["symbol"], x["as_of"], x["holding"], f"{x['exposure']:+.0%}", x["next_open"]] for x in p["positions"]],
                               ["symbol", "as of", "holding", "exposure", "at next open"]).replace("\n", "\n  "))


def cmd_autopilot(ws, a):
    from .autopilot import Autopilot
    pilot, steps = Autopilot(ws), 0
    try:
        while a.steps is None or steps < a.steps:
            action = pilot.step()
            steps += 1
            if action.kind == "rest":
                print(f"{action.why}")
                if not a.forever:
                    break
                time.sleep(max(1, action.detail["until"] - time.time()))
                continue
            done = ws.memory.activity(1)
            print(f"[{action.kind}{' ' + action.universe if action.universe else ''}] {action.why}\n    {done[0]['outcome'] if done else ''}", flush=True)
    except KeyboardInterrupt:
        print("\nStopped. Everything so far is remembered.")


def cmd_ask(ws, a):
    from .assistant import respond
    reply = respond(ws, " ".join(a.words))
    print("\n".join([reply["text"], *(f"  [{x['done']}]" for x in reply["links"] if "done" in x)]))


def cmd_claude(ws, a):
    from .claude import switch
    switch(ws, a.state == "on")
    print("Now you can talk freely. What you say, and what Claude looks up here to answer, is sent to Anthropic on your own account." if a.state == "on" else
          "Off. What you say stays on this computer.")


def cmd_serve(ws, a):
    from .server import serve
    ws.memory.close()
    serve(ws.home, a.port)


def parser() -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(prog="tradebrain", description="Invents trading strategies, tests them honestly, remembers what it learned.")
    top.add_argument("--home", help="workspace folder (default: $TRADEBRAIN_HOME or ./workspace)")
    top.add_argument("--version", action="version", version=__version__)
    commands = top.add_subparsers(dest="command", required=True, metavar="command")

    def add(to, name, fn, words):
        p = to.add_parser(name, help=words, description=words)
        p.set_defaults(fn=fn)
        return p

    def market(p, required=True):
        p.add_argument("-u", "--universe", required=required, help="which market data to work on")

    def costs(p):
        p.add_argument("--cost-bps", type=float, help="cost of each fill, commission plus slippage, in hundredths of a percent")
        p.add_argument("--borrow", type=float, help="yearly cost of being short, e.g. 0.01")

    d = commands.add_parser("data", help="load market data").add_subparsers(dest="data_command", required=True, metavar="action")
    p = add(d, "fetch", cmd_data_fetch, "download a universe from Yahoo or Binance")
    p.add_argument("name"), p.add_argument("symbols", nargs="+")
    p.add_argument("--source", choices=sorted(data.FETCHERS), default="yahoo")
    p.add_argument("--interval", default="1d"), p.add_argument("--start", default="2005-01-01"), costs(p)
    p = add(d, "import", cmd_data_import, "build a universe from your own CSV files, one per symbol")
    p.add_argument("name"), p.add_argument("files", nargs="+", type=Path), p.add_argument("--interval", default="1d"), costs(p)
    p = add(d, "demo", cmd_data_demo, "build a made-up universe to try things on")
    p.add_argument("--kind", choices=["trend", "noise"], default="trend", help="trend hides a real edge; noise has none")
    p.add_argument("--name"), p.add_argument("--seed", type=int, default=7)
    add(d, "update", cmd_data_update, "download new bars").add_argument("name")
    p = add(d, "append", cmd_data_append, "replace CSV histories with longer versions")
    p.add_argument("name"), p.add_argument("files", nargs="+", type=Path)
    add(d, "list", cmd_data_list, "list universes")

    p = add(commands, "autopilot", cmd_autopilot, "let it decide what to do, until there is nothing useful left")
    p.add_argument("--steps", type=int, help="do at most this many things")
    p.add_argument("--forever", action="store_true", help="when done, wait for new prices and carry on")
    add(commands, "ask", cmd_ask, "talk to it, e.g. tradebrain ask what have you learned").add_argument("words", nargs="+")
    add(commands, "claude", cmd_claude, "talk freely, through Claude and your own Anthropic account").add_argument("state", choices=["on", "off"])
    p = add(commands, "research", cmd_research, "invent and test new strategies")
    market(p), p.add_argument("--generations", type=int, default=20), p.add_argument("--batch", type=int, default=40)
    p.add_argument("--exams", type=int, help="most holdout looks to spend (default 3, or 1 with --develop)")
    p.add_argument("--develop", metavar="ID", help="improve this strategy instead of searching widely")
    p.add_argument("--seed", type=int, help="make the run repeatable")
    p = add(commands, "list", cmd_list, "list remembered strategies")
    market(p), p.add_argument("--status", choices=["validated", "promising", "idea", "failed", "rejected"])
    p.add_argument("--limit", type=int, default=30)
    p = add(commands, "show", cmd_show, "explain one strategy")
    p.add_argument("id"), market(p, False), p.add_argument("--json", action="store_true", help="print only its definition")
    p = add(commands, "add", cmd_add, "remember your own strategy from a JSON file (- for stdin)")
    p.add_argument("file"), market(p)
    p = add(commands, "exam", cmd_exam, "run a strategy's checks; opens the holdout if it earns that")
    p.add_argument("id"), market(p)
    market(add(commands, "lessons", cmd_lessons, "which building blocks have helped or hurt"))
    p = add(commands, "journal", cmd_journal, "read the brain's diary, or add a note")
    market(p, False), p.add_argument("--note"), p.add_argument("--limit", type=int, default=10)
    d = commands.add_parser("paper", help="follow strategies with pretend money").add_subparsers(dest="paper_command", required=True, metavar="action")
    p = add(d, "start", cmd_paper_start, "open a paper account")
    p.add_argument("id"), market(p), p.add_argument("--capital", type=float, default=10000)
    add(d, "stop", cmd_paper_stop, "stop a paper account").add_argument("account", type=int)
    add(d, "status", cmd_paper_status, "show accounts, positions and next orders")
    add(commands, "serve", cmd_serve, "open the web app").add_argument("--port", type=int, default=8765)
    return top


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        return args.fn(Workspace(args.home), args) or 0
    except (KeyError, ValueError, OSError) as err:
        print(f"tradebrain: {err.args[0] if isinstance(err, KeyError) and err.args else err}", file=sys.stderr)
        return 1
