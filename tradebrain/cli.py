"""Command line: tradebrain <command>. Run `tradebrain --help`."""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from . import __version__, data
from .strategy import families
from .words import FAMILIES, MODES, STATUS, change, count, num, signed, sure, whole
from .workspace import Workspace


ORIGINS = {"classic": "clássico dos manuais", "transfer": "trazida de outro mercado", "tune": "afinação", "swap": "troca de bloco", "add": "bloco acrescentado",
           "drop": "simplificação", "reshape": "mudança de gestão", "cross": "cruzamento", "fresh": "ideia nova", "user": "montada por ti"}
DOING = {"update": "preços novos", "paper-review": "rever conta fictícia", "paper-open": "abrir conta fictícia", "research": "inventar", "luck": "medir a sorte",
         "exam": "exame", "settle": "terminar", "explore": "mercado novo", "rest": "descanso"}
HOLDING = {"long": "comprado", "short": "vendido", "flat": "fora"}
NEXT = {"buy": "comprar", "sell short": "vender a descoberto", "exit": "fechar", "hold": "manter", "wait": "ficar de fora"}


def table(rows: list[list], head: list[str]) -> str:
    cells = [head, *[[str(c) for c in r] for r in rows]]
    widths = [max(len(r[i]) for r in cells) for i in range(len(head))]
    return "\n".join("  ".join(c.ljust(w) for c, w in zip(r, widths)).rstrip() for r in [head, ["-" * w for w in widths], *cells[1:]])


def pct(x) -> str:
    return "-" if x is None else change(x)


def show_card(ws: Workspace, sid: str, universe: str) -> None:
    c = ws.inspect(sid, universe)
    print(f"{c['name']}  [{c['id']}]  {STATUS[c['status']].upper()} em {universe}")
    for label, words in c["rules"].items():
        print(f"  {label}: {words}")
    print(f"  Origem: {ORIGINS[c['origin']]}" + (f", a partir de {', '.join(c['parents'])}" if c["parents"] else ""))
    columns = [("Desenvolvimento", c["dev"])] + ([("Dados selados", c["holdout"])] if c["holdout"] else [])
    rows = [[label, *(fmt(m[key]) for _, m in columns)] for label, key, fmt in [
        ("Período", "from", str), ("  até", "to", str), ("Sharpe", "sharpe", num),
        ("Sharpe sem a exposição ao mercado", "alpha_sharpe", num), ("Retorno anual", "cagr", pct),
        ("Maior queda", "max_drawdown", pct), ("Operações", "trades", str), ("Tempo no mercado", "exposure", "{:.0%}".format),
        ("Comprar e manter: retorno anual", "market_cagr", pct), ("Comprar e manter: Sharpe", "market_sharpe", num)]]
    print("\n" + table(rows, ["", *(name for name, _ in columns)]))
    if not c["holdout"]:
        print("\nOs dados selados só se abrem se esta estratégia merecer o exame: tradebrain exam", c["id"][:6], "-u", universe)
    for g in c["gates"]:
        print(f"  [{'sim' if g['passed'] else 'NÃO'}] {g['label']}: {g['detail']}")


# ---------------------------------------------------------------- commands


def cmd_data_fetch(ws, a):
    u = ws.fetch(a.name, a.source, a.symbols, a.interval, a.start, cost_bps=a.cost_bps, borrow_annual=a.borrow)
    announce(u)


def cmd_data_import(ws, a):
    announce(ws.create(a.name, [data.read_csv(p) for p in a.files], "csv", a.interval, cost_bps=a.cost_bps, borrow_annual=a.borrow))


def cmd_data_demo(ws, a):
    announce(ws.create_synthetic(a.name or f"demo-{a.kind}", a.kind, a.seed))
    print("São dados inventados. Mostram como o cérebro se comporta, não como os mercados se comportam.")


def announce(u):
    print(f"Mercado {u['name']!r}: {', '.join(u['symbols'])} (barras de {u['interval']}, custo de {num(u['cost_bps'] / 100)}% por ordem)")
    print(f"Dados selados a partir de {data.iso(u['holdout_start'])}.")


def cmd_data_update(ws, a):
    show_added(ws.update(a.name))


def cmd_data_append(ws, a):
    show_added(ws.append(a.name, [data.read_csv(p) for p in a.files]))


def show_added(added):
    print("Barras novas: " + ", ".join(f"{s} +{n}" for s, n in added.items()))


def cmd_data_list(ws, a):
    rows = [[u["name"], u["source"], u["interval"], ",".join(u["symbols"]), data.iso(u["holdout_start"]), u["trials"], u["looks"]]
            for u in ws.memory.universes()]
    print(table(rows, ["mercado", "fonte", "barras", "símbolos", "selado desde", "ideias testadas", "consultas aos selados"]) if rows else
          "Ainda não há mercados. Experimenta: tradebrain data demo")


def cmd_research(ws, a):
    focus = ws.memory.find(a.develop) if a.develop else None

    def progress(p):
        if p["stage"] == "inventing":
            print(f"\rgeração {p['generation']}/{p['generations']}  ideias {p['trials']}  melhor {num(p['best'])}  "
                  f"tipos {p['kinds']}   ", end="", flush=True)
        elif p["stage"] == "luck":
            print(f"\ra medir a sorte em mercados de cara ou coroa  {whole(p['done'])}/{whole(p['of'])} ideias   ", end="", flush=True)
        elif p["stage"] == "again":
            print(f"\ra procurar outra vez, do zero  {whole(p['done'])}/{whole(p['of'])} ideias   ", end="", flush=True)
        else:
            print(f"\nexame: {p['last']}", end="", flush=True)

    try:
        brain = ws.brain(a.universe, a.seed)
        brain.research(a.generations, a.batch, (1 if focus else 3) if a.exams is None else a.exams, focus, progress)
    except KeyboardInterrupt:
        print("\nInterrompido. Tudo o que foi testado até agora está guardado.")
        return 130
    print("\n\n" + ws.memory.journal(a.universe, 1)[0]["text"])


def cmd_list(ws, a):
    ws.universe(a.universe)
    rows = [[c["id"][:6], STATUS[c["status"]], num(c["score"]), "-" if c["confidence"] is None else sure(c["confidence"]),
             num(c["holdout"]["sharpe"]) if c["holdout"] else "-", f"{MODES[c['spec']['mode']]}: {' + '.join(FAMILIES[f] for f in families(c['spec']))}",
             ORIGINS[c["origin"]]]
            for c in ws.memory.strategies(a.universe, a.status)]
    print(table(rows[:a.limit], ["id", "estado", "pontuação", "confiança", "sharpe nos selados", "tipo", "origem"]) if rows else
          f"Nada para mostrar. Experimenta: tradebrain research -u {a.universe}")
    if len(rows) > a.limit:
        print(f"... e mais {len(rows) - a.limit}; usa --limit ou --status para as ver")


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
    print(table([[{"entry": "entrada", "exit": "saída"}[x["role"]], x["label"], FAMILIES[x["family"]], x["trials"], signed(x["lift"])] for x in ws.memory.lessons(a.universe)],
                ["papel", "bloco", "família", "testes", "pontuação face à média"]))
    print("\nAprendido com: " + ", ".join(ws.memory.teachers(a.universe)))


def cmd_journal(ws, a):
    if a.note:
        ws.memory.write_journal(a.note, a.universe and ws.universe(a.universe)["name"], author="you")
    for entry in reversed(ws.memory.journal(a.universe, a.limit)):
        print(f"[{entry['at']}] {'tu' if entry['author'] == 'you' else 'cérebro'}\n{entry['text']}\n")


def cmd_paper_start(ws, a):
    pid = ws.open_paper(ws.memory.find(a.id), a.universe, a.capital)
    print(f"Conta fictícia {pid} aberta. Negoceia a partir da próxima barra nova; corre `tradebrain data update {a.universe}` para as ir buscar.")


def cmd_paper_stop(ws, a):
    ws.stop_paper(a.account)
    print(f"Conta fictícia {a.account} fechada.")


def cmd_paper_status(ws, a):
    report = ws.paper_report()
    if not report:
        print("Não há contas fictícias. Experimenta: tradebrain paper start <id da estratégia> -u <mercado>")
    for p in report:
        print(f"#{p['id']} {p['name']} em {p['universe']} desde {p['since']}" + (f", fechada em {p['stopped']}" if p["stopped"] else ""))
        print(f"  vale {whole(p['equity'])} ({pct(p['return'])}; comprar e manter, {pct(p['market_return'])}) em {count(p['bars'], 'barra', 'barras')}")
        if p["positions"]:
            print("  " + table([[x["symbol"], x["as_of"], HOLDING[x["holding"]], f"{x['exposure']:+.0%}", NEXT[x["next_open"]]] for x in p["positions"]],
                               ["símbolo", "data", "posição", "exposição", "na próxima abertura"]).replace("\n", "\n  "))


def cmd_autopilot(ws, a):
    from .autopilot import Autopilot
    pilot, steps = Autopilot(ws), 0
    try:
        while a.steps is None or steps < a.steps:
            action = pilot.step()
            steps += 1
            if action.kind == "rest":
                print(action.why)
                if not a.forever:
                    break
                time.sleep(max(1, action.detail["until"] - time.time()))
                continue
            done = ws.memory.activity(1)
            print(f"[{DOING[action.kind]}{', ' + action.universe if action.universe else ''}] {action.why}\n    {done[0]['outcome'] if done else ''}", flush=True)
    except KeyboardInterrupt:
        print("\nParado. Tudo até agora está guardado.")


def cmd_ask(ws, a):
    from .assistant import respond
    reply = respond(ws, " ".join(a.words))
    print("\n".join([reply["text"], *(f"  [{x['done']}]" for x in reply["links"] if "done" in x)]))


def cmd_claude(ws, a):
    from .claude import switch
    switch(ws, a.state == "on")
    print("Agora podes falar à vontade. O que dizes, e o que o Claude consulta aqui para responder, é enviado à Anthropic na tua conta." if a.state == "on" else
          "Desligado. O que dizes fica neste computador.")


def cmd_serve(ws, a):
    from .server import serve
    ws.memory.close()
    serve(ws.home, a.port)


def parser() -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(prog="tradebrain", description="Inventa estratégias de trading, testa-as com honestidade e guarda o que aprendeu.")
    top.add_argument("--home", help="pasta de trabalho (por omissão: $TRADEBRAIN_HOME ou ./workspace)")
    top.add_argument("--version", action="version", version=__version__)
    commands = top.add_subparsers(dest="command", required=True, metavar="comando")

    def add(to, name, fn, words):
        p = to.add_parser(name, help=words, description=words)
        p.set_defaults(fn=fn)
        return p

    def market(p, required=True):
        p.add_argument("-u", "--universe", required=required, help="em que mercado trabalhar")

    def costs(p):
        p.add_argument("--cost-bps", type=float, help="custo de cada ordem, comissão mais deslize, em centésimos de um por cento")
        p.add_argument("--borrow", type=float, help="custo anual de estar vendido, por exemplo 0.01")

    d = commands.add_parser("data", help="carregar mercados").add_subparsers(dest="data_command", required=True, metavar="ação")
    p = add(d, "fetch", cmd_data_fetch, "descarregar um mercado do Yahoo ou da Binance")
    p.add_argument("name"), p.add_argument("symbols", nargs="+")
    p.add_argument("--source", choices=sorted(data.FETCHERS), default="yahoo")
    p.add_argument("--interval", default="1d"), p.add_argument("--start", default="2005-01-01"), costs(p)
    p = add(d, "import", cmd_data_import, "criar um mercado com os teus ficheiros CSV, um por símbolo")
    p.add_argument("name"), p.add_argument("files", nargs="+", type=Path), p.add_argument("--interval", default="1d"), costs(p)
    p = add(d, "demo", cmd_data_demo, "criar um mercado inventado para experimentar")
    p.add_argument("--kind", choices=["trend", "noise"], default="trend", help="trend esconde uma vantagem real; noise não tem nenhuma")
    p.add_argument("--name"), p.add_argument("--seed", type=int, default=7)
    add(d, "update", cmd_data_update, "descarregar barras novas").add_argument("name")
    p = add(d, "append", cmd_data_append, "trocar históricos CSV por versões mais longas")
    p.add_argument("name"), p.add_argument("files", nargs="+", type=Path)
    add(d, "list", cmd_data_list, "listar os mercados")

    p = add(commands, "autopilot", cmd_autopilot, "deixá-lo decidir o que fazer, até não haver nada de útil")
    p.add_argument("--steps", type=int, help="fazer no máximo este número de coisas")
    p.add_argument("--forever", action="store_true", help="quando acabar, esperar por preços novos e continuar")
    add(commands, "ask", cmd_ask, "falar com ele, por exemplo: tradebrain ask o que aprendeste").add_argument("words", nargs="+")
    add(commands, "claude", cmd_claude, "falar à vontade, através do Claude e da tua conta da Anthropic").add_argument("state", choices=["on", "off"])
    p = add(commands, "research", cmd_research, "inventar e testar estratégias novas")
    market(p), p.add_argument("--generations", type=int, default=20), p.add_argument("--batch", type=int, default=40)
    p.add_argument("--exams", type=int, help="máximo de consultas aos dados selados (por omissão 3, ou 1 com --develop)")
    p.add_argument("--develop", metavar="ID", help="melhorar esta estratégia em vez de procurar em geral")
    p.add_argument("--seed", type=int, help="tornar a pesquisa repetível")
    p = add(commands, "list", cmd_list, "listar as estratégias guardadas")
    market(p), p.add_argument("--status", choices=["validated", "promising", "idea", "failed", "rejected"])
    p.add_argument("--limit", type=int, default=30)
    p = add(commands, "show", cmd_show, "explicar uma estratégia")
    p.add_argument("id"), market(p, False), p.add_argument("--json", action="store_true", help="mostrar só a definição")
    p = add(commands, "add", cmd_add, "guardar uma estratégia tua a partir de um ficheiro JSON (- para stdin)")
    p.add_argument("file"), market(p)
    p = add(commands, "exam", cmd_exam, "verificar uma estratégia; abre os dados selados se ela merecer")
    p.add_argument("id"), market(p)
    market(add(commands, "lessons", cmd_lessons, "que blocos ajudaram ou prejudicaram"))
    p = add(commands, "journal", cmd_journal, "ler o diário do cérebro, ou juntar uma nota")
    market(p, False), p.add_argument("--note"), p.add_argument("--limit", type=int, default=10)
    d = commands.add_parser("paper", help="seguir estratégias com dinheiro fictício").add_subparsers(dest="paper_command", required=True, metavar="ação")
    p = add(d, "start", cmd_paper_start, "abrir uma conta fictícia")
    p.add_argument("id"), market(p), p.add_argument("--capital", type=float, default=10000)
    add(d, "stop", cmd_paper_stop, "fechar uma conta fictícia").add_argument("account", type=int)
    add(d, "status", cmd_paper_status, "mostrar contas, posições e próximas ordens")
    add(commands, "serve", cmd_serve, "abrir a aplicação no navegador").add_argument("--port", type=int, default=8765)
    return top


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        return args.fn(Workspace(args.home), args) or 0
    except (KeyError, ValueError, OSError) as err:
        print(f"tradebrain: {err.args[0] if isinstance(err, KeyError) and err.args else err}", file=sys.stderr)
        return 1
