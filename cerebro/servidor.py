"""A aplicação web do Cérebro: uma API pequena e uma página, só neste computador.

A segurança (só aceita pedidos desta máquina e desta página) vem do servidor do TradeBrain.
"""

from __future__ import annotations

import errno
import re
import time
import traceback
from dataclasses import asdict

from tradebrain.data import iso
from tradebrain.server import App, Handler, Worker, text
from tradebrain.strategy import EXTRAS, MAX_ENTRY, MAX_EXIT, MAX_HOLD, MODES, STOP_ATR, STOP_KINDS, TAKE_ATR, VOL_TARGET, spec_id

from . import mql5, mt5, pt
from .carteira import Carteira
from .motor import GRUPOS, PERMITIDO, Motor, estudo, nome_mercado
from .oficina import TIMEFRAMES, Oficina, mercado_inventado
from .palco import Palco


class Trabalhador(Worker):
    """A única thread que faz trabalho pesado: primeiro o que o dono pede, depois o motor."""

    workspace = Oficina

    def __init__(self, home):
        self.palco = Palco()
        Oficina.palco = self.palco
        super().__init__(home)

    def _ask_for(self, oficina, trabalho, mercado, foco) -> float:
        super()._ask_for(oficina, trabalho, mercado, foco)
        if self.status.get("error"):
            self.palco.emitir("erro", texto=self.status["error"])
        self.palco.etapa("pensar")
        return 0

    def _autopilot(self, oficina) -> float:
        if not oficina.memory.setting("autopilot", False):
            self.palco.etapa("parado", "O motor está em pausa.")
            return 3600
        motor = Motor(oficina, self.palco, lambda: self.interrupt or self.closing)
        try:
            a = motor.passo()
        except Exception as erro:
            traceback.print_exc()
            oficina.memory.log("erro", None, "Algo se partiu enquanto trabalhava.", f"{erro}. Tento de novo daqui a cinco minutos.")
            self.palco.etapa("erro", str(erro))
            self.palco.emitir("erro", texto=str(erro))
            return 300
        return max(1.0, a.detalhe["ate"] - time.time()) if a.tipo == "descansar" else 0


# ---------------------------------------------------------------- rotas


def _mercado(of, corpo) -> str:
    return of.universe(text(corpo, "mercado", 40))["name"]


def vivo(of, job, q, corpo):
    n = int(q["desde"]) if q.get("desde", "").isdigit() else 0
    return job.palco.desde(n) | {"ligado": of.memory.setting("autopilot", False),
                                 "pedido": {k: job.status.get(k) for k in ("active", "universe", "focus", "error", "o_que")}}


def _cartoes(of) -> list[dict]:
    ordem = {"validated": 0, "promising": 1, "idea": 2, "failed": 3, "rejected": 4}
    todos = [of.cartao(c, True) for u in of.memory.universes() for c in of.memory.strategies(u["name"])]
    return sorted(todos, key=lambda c: (ordem[c["estado"]], -(c["confianca"] or 0), -c["nota"]))


def resumo(of, job, q, corpo):
    m, us = of.memory, of.memory.universes()
    estudos = [asdict(estudo(of, u)) for u in us]
    contagem: dict[str, int] = {}
    cartoes = _cartoes(of)
    for c in cartoes:
        contagem[c["estado"]] = contagem.get(c["estado"], 0) + 1
    return {"estudos": estudos, "contagem": contagem, "ideias": sum(e["ideias"] for e in estudos), "destaques": cartoes[:6],
            "decisoes": [{"etapa": a["kind"], "mercado": a["universe"], "porque": a["why"], "resultado": a["outcome"], "quando": a["at"]} for a in m.activity(40)],
            "permitido": {**PERMITIDO, **(m.setting("permitido") or {})}, "gosto": m.setting("taste") or {}, "foco": m.setting("focus"),
            "mt5": (m.setting("mt5") or {}).get("pasta"), "contas": len([p for p in m.papers() if p["stop_ts"] is None])}


def mandar(of, job, q, corpo):
    m = of.memory
    if "ligado" in corpo:
        m.set("autopilot", corpo["ligado"] is True)
    if "permitido" in corpo:
        novo = corpo["permitido"]
        if not isinstance(novo, dict) or not set(novo) <= set(PERMITIDO) or not all(isinstance(v, bool) for v in novo.values()):
            raise ValueError("permissões desconhecidas")
        m.set("permitido", {**(m.setting("permitido") or {}), **novo})
    if "foco" in corpo:
        m.set("focus", of.universe(corpo["foco"])["name"] if corpo["foco"] else None)
    if "gosto" in corpo:
        gosto = corpo["gosto"]
        blocos = pt.vocabulario()
        familias = {b["familia"] for b in blocos}
        if not isinstance(gosto, dict) or not set(gosto) <= {"favour", "avoid"} or not all(isinstance(v, list) and set(v) <= familias for v in gosto.values()):
            raise ValueError("preferências desconhecidas")
        if {b["familia"] for b in blocos if b["direcional"]} <= set(gosto.get("avoid", [])):
            raise ValueError("assim não sobrava nada com que montar estratégias")
        m.set("taste", gosto)
    job.nudge()
    return {"ok": True}


def mercados(of, job, q, corpo):
    out = []
    for u in of.memory.universes():
        lab = of.lab(u["name"])
        out.append({"nome": u["name"], "origem": u["source"], "intervalo": u["interval"], "selado_desde": iso(u["holdout_start"])[:10], "estudo": asdict(estudo(of, u)),
                    "simbolos": [{"nome": b.symbol, "barras": len(b), "de": iso(b.ts[0])[:10], "ate": iso(b.ts[-1]), "ultimo": float(b.close[-1]),
                                  "linha": [round(float(x / b.close[-1]), 4) for x in b.close[-120:]],
                                  "custo_bps": lab.costs.get(b.symbol, {}).get("fill_bps", lab.cost * 1e4), "swap_compra": lab.costs.get(b.symbol, {}).get("long_annual"),
                                  **{k: lab.costs.get(b.symbol, {}).get(k) for k in ("spread_pontos", "pior_spread", "pior_hora")},
                                  "swap_venda": lab.costs.get(b.symbol, {}).get("short_annual")} for b in lab.full]})
    return {"mercados": out, "grupos": {g: {"simbolos": s, "nome": n} for g, (s, n) in GRUPOS.items()}, "intervalos": TIMEFRAMES}


def novo_mercado(of, job, q, corpo):
    intervalo = corpo.get("intervalo", "1h")
    if intervalo not in TIMEFRAMES:
        raise ValueError(f"o timeframe tem de ser um de: {', '.join(TIMEFRAMES)}")
    if corpo.get("demo"):
        nome = f"demo-{mql5.PERIODOS[intervalo]}"
        mercado_inventado(of, nome, intervalo, barras={"4h": 8000, "1d": 3000}.get(intervalo, 24_000))
        job.nudge()
        return {"nome": nome}
    grupo, simbolos = corpo.get("grupo"), corpo.get("simbolos")
    if grupo in GRUPOS:
        nome, simbolos = nome_mercado(grupo, intervalo), GRUPOS[grupo][0]
    elif isinstance(simbolos, list) and 1 <= len(simbolos) <= 12 and all(isinstance(s, str) and re.fullmatch(r"[A-Za-z0-9._#-]{2,20}", s) for s in simbolos):
        simbolos = [s.upper() for s in simbolos]
        nome = re.sub(r"[^A-Za-z0-9-]", "", "-".join(simbolos[:3]))[:30] + f"-{mql5.PERIODOS[intervalo]}"
    else:
        raise ValueError("escolhe um grupo ou escreve entre 1 e 12 símbolos")

    def trabalho(own, avancar, parar):
        job.palco.etapa("mercado", f"A buscar {', '.join(simbolos)} em {mql5.PERIODOS[intervalo]} ao MT5.", nome)
        own.criar_mt5(nome, simbolos, intervalo)
        return {}

    return _pedir(job, nome, None, "buscar preços", trabalho)


def _pedir(job, mercado, foco, o_que, trabalho):
    job.ask(mercado, foco, trabalho)
    job.status["o_que"] = o_que
    return {"ok": True}


def acao(of, job, q, corpo, sid, o_que):
    mercado, sid = _mercado(of, corpo), of.memory.find(sid)
    if of.memory.strategy(sid, mercado) is None:
        raise KeyError("essa estratégia ainda não foi testada nesse mercado")
    nome = pt.nome(of.memory.spec(sid))

    def trabalho(own, avancar, parar):
        motor = Motor(own, job.palco, parar)
        if o_que == "otimizar":
            job.palco.etapa("otimizar", f"Pediste para otimizar {nome}.", mercado)
            r = motor.otimizar(mercado, sid)
            return {"id": r["depois"]["id"]} if r else {}
        if o_que == "montar":
            job.palco.etapa("montar", f"Pediste o melhor par e timeframe para {nome}.", mercado)
            motor.montar(mercado, sid)
        if o_que == "exame":
            job.palco.etapa("exame", f"Pediste para examinar {nome}.", mercado)
            c = own.brain(mercado).examine(sid, lambda p: job.palco.progresso(p.get("done", 0), p.get("of", 1), "a medir a sorte"), parar)
            job.palco.emitir("exame", mercado=mercado, id=sid, nome=nome, estado=c["status"])
        if o_que == "testar":
            motor.testar_no_mt5(mercado, sid, corpo.get("simbolo"))
        return {}

    return _pedir(job, mercado, sid, o_que, trabalho)


def guardar(of, job, q, corpo):
    c = of.add_strategy(_mercado(of, corpo), corpo.get("spec"))
    return of.cartao(c, True)


def sugerir(of, job, q, corpo):
    """Uma proposta do cérebro, com o que ele já aprendeu neste mercado."""
    mercado = _mercado(of, corpo)
    c = of.brain(mercado)
    c.palco = None
    c.learn()
    c.pool = {e["niche"]: e for e in of.memory.elites(mercado)}
    spec, op, pais = c.propose()
    return {"spec": spec, "id": spec_id(spec), "origem": pt.ORIGENS.get(op, op), "pais": pais}


def vocabulario(of, job, q, corpo):
    blocos = pt.vocabulario()
    return {"blocos": blocos, "modos": MODES, "stops": STOP_KINDS, "stop_atr": STOP_ATR, "alvo_atr": TAKE_ATR, "max_barras": MAX_HOLD,
            "volatilidade": VOL_TARGET, "extras": EXTRAS, "max_entrada": MAX_ENTRY, "max_saida": MAX_EXIT, "familias": {f: n for f, n in pt.FAMILIAS.items() if f in {b["familia"] for b in blocos}}}


def ver_catalogo(of, job, q, corpo):
    entradas = of.catalogo()
    testadas = {}
    for u in of.memory.universes():
        for e in entradas:
            if e["spec_id"] and (c := of.memory.strategy(e["spec_id"], u["name"])):
                testadas.setdefault(e["spec_id"], []).append({"mercado": u["name"], "nota": c["score"], "estado": c["status"], "estado_pt": pt.ESTADOS[c["status"]]})
    return {"caminho": str(of.caminho_catalogo()), "estrategias": [e | {"testes": testadas.get(e["spec_id"], [])} for e in entradas]}


def contas(of, job, q, corpo):
    return [p | {"nome": pt.nome(of.memory.spec(p["strategy_id"]))} for p in of.paper_report()]


def carteira(of, job, q, corpo):
    c = Carteira(of.home)
    return c.relatorio() if c.existe() else None


def parar_conta(of, job, q, corpo, n):
    of.stop_paper(int(n))
    return {"ok": True}


def ver_mt5(of, job, q, corpo):
    guardado = of.memory.setting("mt5") or {}
    return {"pasta": guardado.get("pasta"), "so_ler": guardado.get("so_ler", False), "comissao_bps": guardado.get("comissao_bps", 0.0), "estado": of.memory.setting("mt5_estado")}


def definir_mt5(of, job, q, corpo):
    guardado = of.memory.setting("mt5") or {}
    if corpo.get("pasta") and corpo["pasta"] != guardado.get("pasta"):  # um MT5 do dono só se autoriza na linha de comandos
        guardado |= {"pasta": str(mt5.verificar(text(corpo, "pasta", 260))), "so_ler": False}
    if "comissao_bps" in corpo:
        c = corpo["comissao_bps"]
        if isinstance(c, bool) or not isinstance(c, (int, float)) or not 0 <= c <= 100:
            raise ValueError("a comissão tem de estar entre 0 e 100 pontos base")
        guardado["comissao_bps"] = float(c)
    of.memory.set("mt5", guardado)

    def trabalho(own, avancar, parar):
        job.palco.etapa("mt5", "A verificar a ligação ao MT5.")
        own.memory.set("mt5_estado", mt5.estado())
        own.memory.set("unreachable", {})
        return {}

    return _pedir(job, "", None, "verificar o MT5", trabalho)


ID = r"([0-9a-f]{4,10})"
ROTAS = [(metodo, re.compile(padrao), fn) for metodo, padrao, fn in [
    ("GET", r"/api/vivo", vivo),
    ("GET", r"/api/resumo", resumo),
    ("POST", r"/api/motor", mandar),
    ("POST", r"/api/parar", lambda of, job, q, c: (setattr(job, "cancel", True), {"ok": True})[1]),
    ("GET", r"/api/mercados", mercados),
    ("POST", r"/api/mercados", novo_mercado),
    ("GET", r"/api/vocabulario", vocabulario),
    ("GET", r"/api/estrategias", lambda of, job, q, c: _cartoes(of)),
    ("POST", r"/api/estrategias", guardar),
    ("GET", rf"/api/estrategias/{ID}", lambda of, job, q, c, sid: of.ficha(of.memory.find(sid), q.get("mercado", ""))),
    ("GET", rf"/api/estrategias/{ID}/grafico", lambda of, job, q, c, sid: of.grafico(
        of.memory.find(sid), q.get("mercado", ""), q.get("simbolo"), int(q["fim"]) if q.get("fim", "").isdigit() else None)),
    ("POST", rf"/api/estrategias/{ID}/(otimizar|montar|exame|testar)", acao),
    ("POST", r"/api/experimentar", lambda of, job, q, c: of.experimentar(_mercado(of, c), c.get("spec"))),
    ("POST", r"/api/sugerir", sugerir),
    ("GET", r"/api/catalogo", ver_catalogo),
    ("GET", r"/api/contas", contas),
    ("GET", r"/api/carteira", carteira),
    ("POST", r"/api/contas/(\d{1,9})/parar", parar_conta),
    ("GET", r"/api/mt5", ver_mt5),
    ("POST", r"/api/mt5", definir_mt5),
]]


class Pedido(Handler):
    routes, package, workspace = ROTAS, "cerebro", Oficina

    def _serve(self, metodo: str) -> None:
        ea = re.fullmatch(r"/eas/([A-Za-z0-9_-]{1,80}\.(?:mq5|set))", self.path)
        if metodo == "GET" and ea and self._trusted(metodo):
            caminho = self.server.home / "eas" / ea[1]
            return self._reply(200, caminho.read_bytes(), "application/octet-stream") if caminho.exists() else self._reply(404, {"error": "esse EA não existe"})
        super()._serve(metodo)


def criar(home, porta: int) -> App:
    return App(home, porta, Pedido, Trabalhador)


def servir(home, porta: int, abrir: bool = True) -> None:
    try:
        app = criar(home, porta)
    except OSError as erro:
        if erro.errno != errno.EADDRINUSE:
            raise
        print(f"A porta {porta} já está ocupada. Se for o Cérebro, está em http://127.0.0.1:{porta}")
        if abrir:
            import webbrowser
            webbrowser.open(f"http://127.0.0.1:{porta}")
        return
    morada = f"http://127.0.0.1:{app.server_address[1]}"
    print(f"O Cérebro está em {morada}  (Ctrl+C para parar)")
    if abrir:
        import webbrowser
        webbrowser.open(morada)
    try:
        app.serve_forever()
    except KeyboardInterrupt:
        print("\nParado. Tudo o que aprendeu está guardado.")
    finally:
        app.server_close()
