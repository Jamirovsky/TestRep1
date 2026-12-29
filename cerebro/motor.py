"""O motor: decide o que vale mais a pena fazer a seguir, faz, e explica porquê, em português.

Cada mercado (um grupo de pares num timeframe) passa pela mesma vida:

    propor e testar -> medir a sorte -> otimizar -> exame em dados selados -> escolher par e timeframe -> EA

e depois espera por preços novos. As regras de honestidade são as do TradeBrain; aqui juntam-se a
otimização, a matriz de pares e timeframes, o EA e os preços do MT5.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable

import numpy as np

from tradebrain.data import DataError, bars_per_year, iso
from tradebrain.luck import WORN_OUT
from tradebrain.strategy import spec_id

from . import mql5, mt5, pt
from .carteira import Carteira
from .oficina import PASSOU, Oficina
from .otimizar import otimizar
from .palco import Palco

PASSO = 120  # ideias por passo, para se poder interromper em segundos
MIN_IDEIAS, MAX_IDEIAS = 800, 2400
JANELA, PARADO = 300, 0.04  # estudado quando menos desta parte das últimas ideias valeu a pena
EXAMES_LIVRES = 3
CONFERIR = {"1d": 6 * 3600, "4h": 3600, "1h": 1800, "30m": 1200, "15m": 900}
TENTAR_DE_NOVO = 3 * 3600
CAPITAL_FICTICIO = 10_000
PROVADA = 0.95
CONFERIR_ACOES = 6 * 3600
PERMITIDO = {"atualizar": True, "novos_mercados": True, "seguir": True}

GRUPOS = {"forex": (["EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "USDCAD", "USDCHF"], "pares de moedas principais"),
          "metais": (["XAUUSD", "XAGUSD", "XAUEUR", "XAGEUR"], "ouro e prata"),
          "indices": (["US30", "US500", "USTEC", "DE40"], "índices"),
          "cripto": (["BTCUSD", "ETHUSD"], "criptomoedas"),
          "cruzados": (["EURJPY", "GBPJPY", "EURGBP", "AUDCAD"], "pares cruzados")}
FRONTEIRA = [(g, t) for t in ("1h", "4h", "15m", "1d", "30m") for g in GRUPOS]


def nome_mercado(grupo: str, intervalo: str) -> str:
    return f"{grupo}-{mql5.PERIODOS[intervalo]}"


@dataclass
class Acao:
    tipo: str
    porque: str
    mercado: str | None = None
    detalhe: dict = field(default_factory=dict)


@dataclass
class Estudo:
    """Até onde vai o cérebro num mercado."""

    mercado: str
    inventado: bool
    ideias: int
    limite: int
    melhor: float | None
    sorte: float | None
    ideias_sorte: int
    exames: int
    direito: int
    fase: str  # a estudar | a escolher | estudado
    nota: str


def estudo(of: Oficina, u: dict) -> Estudo:
    m, nome, lab = of.memory, u["name"], of.lab(u["name"])
    ideias, limite = m.ideas(nome), int(np.clip(lab.dev_bars, MIN_IDEIAS, MAX_IDEIAS))
    ficaram, janela = m.recent_keepers(nome, JANELA)
    parado = (ideias >= MIN_IDEIAS and ficaram < PARADO * janela) or m.setting(f"exhausted:{nome}") == ideias
    exames = m.looks(nome)
    criado = datetime.fromisoformat(u["created_at"].replace("Z", "+00:00")).timestamp()
    novas = max(int(np.sum(b.ts > criado)) for b in lab.full)
    por_exame = max(60, int(lab.per_year / 4))  # um trimestre de barras novas dá direito a mais um exame
    direito = EXAMES_LIVRES + novas // por_exame
    linha, melhor = of.luck(nome).line(), m.best(nome)
    if exames >= direito:
        fase, nota = "estudado", f"exames gastos; o próximo chega com mais {(exames - direito + 1) * por_exame - novas % por_exame} barras"
    elif ideias < limite and not parado:
        fase, nota = "a estudar", f"{ideias} de {limite} ideias testadas"
    elif m.setting(f"settled:{nome}") == [exames, direito]:
        fase = "estudado"
        nota = "nada do que sobra bate a sorte" if linha and (melhor is None or melhor <= linha.best) else "não há mais nada novo para examinar"
    else:
        fase, nota = "a escolher", "estudado; a verificar as melhores ideias"
    justa = linha and (linha.ideas >= ideias or (melhor is not None and melhor <= linha.best))
    return Estudo(nome, u["source"] == "synthetic", ideias, limite, melhor, linha.best if justa else None, linha.ideas if linha else 0,
                  exames, direito, fase, nota)


class Motor:
    def __init__(self, of: Oficina, palco: Palco, parar: Callable[[], bool] = lambda: False, relogio: Callable[[], float] = time.time):
        self.of, self.m, self.palco, self.parar, self.relogio = of, of.memory, palco, parar, relogio
        of.palco = palco

    def pode(self, o_que: str) -> bool:
        return (self.m.setting("permitido") or {}).get(o_que, PERMITIDO[o_que])

    # -- decidir (só lê)

    def decidir(self) -> Acao:
        us = self.m.universes()
        return (self._precos(us) or self._noticias() or self._seguir(us) or self._estudar(us) or self._montar(us) or self._novo(us) or self._descansar(us))

    def _precos(self, us) -> Acao | None:
        if self.pode("atualizar"):
            for u in us:
                if u["source"] == "mt5" and self._hora(u) <= self.relogio():
                    return Acao("atualizar", "Podem ter fechado barras novas desde a última vez que olhei.", u["name"])
            if Carteira(self.of.home).existe() and self.m.setting("checked:carteira", 0) + CONFERIR_ACOES <= self.relogio():
                return Acao("acoes", "A conta fictícia das ações do Nasdaq 100 precisa das barras diárias novas.")
        return None

    def _hora(self, u) -> float:
        return self.m.setting(f"checked:{u['name']}", 0) + CONFERIR.get(u["interval"], 6 * 3600)

    def _noticias(self) -> Acao | None:
        for p in self.m.papers():
            if p["stop_ts"] is None:
                ultima = max(int(b.ts[-1]) for b in self.of.lab(p["universe"]).full)
                if ultima > max(p["start_ts"], self.m.setting(f"reviewed:{p['id']}", 0)):
                    return Acao("rever", "Chegaram preços novos para uma estratégia que sigo com dinheiro fictício.", p["universe"], {"conta": p["id"], "ultima": ultima})
        return None

    def _seguir(self, us) -> Acao | None:
        if self.pode("seguir"):
            seguidas = {(p["strategy_id"], p["universe"]) for p in self.m.papers()}
            for u in us:
                for estado in ("validated", "promising"):
                    for c in self.m.strategies(u["name"], estado):
                        if (c["id"], u["name"]) not in seguidas:
                            return Acao("seguir", f"{pt.nome(c['spec'])} saiu {pt.ESTADOS[estado].lower()}. Só preços que ainda ninguém viu a podem confirmar.",
                                        u["name"], {"id": c["id"]})
        return None

    def _estudar(self, us) -> Acao | None:
        foco = self.m.setting("focus")
        abertos = [e for e in (estudo(self.of, u) for u in us) if e.fase != "estudado"]
        abertos.sort(key=lambda e: (e.mercado != foco, e.inventado, e.fase != "a escolher", -e.ideias / e.limite, e.mercado))
        for e in abertos:
            if e.fase == "a estudar":
                return Acao("inventar", f"{e.mercado} ainda tem perguntas que valem a pena: {e.nota}.", e.mercado, {"faltam": e.limite - e.ideias})
            c = self.of.brain(e.mercado).candidate()
            if c is None:
                return Acao("arrumar", f"Nenhuma ideia em {e.mercado} ganhou o direito de ver os dados selados.", e.mercado)
            if e.ideias_sorte < e.ideias:
                return Acao("sorte", f"A melhor ideia em {e.mercado} pontua {pt.num(c['score'])}. Antes de acreditar, quero ver o que a mesma procura encontra "
                                     "onde não há nada para encontrar.", e.mercado)
            if self.m.setting(f"otimizacao:{e.mercado}:{c['id']}") is None:
                return Acao("otimizar", f"{pt.nome(c['spec'])} pontua {pt.num(c['score'])} e a sorte só {pt.num(e.sorte)}. Vou procurar os parâmetros mais estáveis, não os que brilham mais.",
                            e.mercado, {"id": c["id"]})
            return Acao("exame", f"Pontua {pt.num(c['score'])}, a sorte só chegou a {pt.num(e.sorte)}, e já foi otimizada. Ganhou um olhar aos dados selados.", e.mercado, {"id": c["id"]})
        return None

    def _montar(self, us) -> Acao | None:
        """Par, timeframe e EA, só para as que passaram no exame."""
        for u in us:
            boas = [c for c in self.m.strategies(u["name"]) if c["status"] in PASSOU]
            for c in boas[:3]:
                feito = self.m.setting(f"dossie:{u['name']}:{c['id']}")
                if feito is None or feito["mercados"] < len(us):
                    return Acao("montar", f"Quero saber em que par e timeframe {pt.nome(c['spec'])} se porta melhor, e deixar o EA pronto.", u["name"], {"id": c["id"]})
        return None

    def _perdidos(self) -> dict[str, float]:
        return self.m.setting("unreachable") or {}

    def _novo(self, us) -> Acao | None:
        if not self.pode("novos_mercados") or not (self.m.setting("mt5") or {}).get("pasta"):
            return None
        tem = {u["name"] for u in us} | {n for n, quando in self._perdidos().items() if quando + TENTAR_DE_NOVO > self.relogio()}
        for grupo, intervalo in FRONTEIRA:
            nome = nome_mercado(grupo, intervalo)
            if nome not in tem:
                porque = "O que tenho está estudado, e insistir só ia ajustar ruído" if us else "Ainda não tenho nenhum mercado para estudar"
                return Acao("mercado", f"{porque}. Vou buscar {GRUPOS[grupo][1]} em {mql5.PERIODOS[intervalo]}.", nome, {"simbolos": GRUPOS[grupo][0], "intervalo": intervalo})
        return None

    def _descansar(self, us) -> Acao:
        horas = [self._hora(u) for u in us if u["source"] == "mt5"] if self.pode("atualizar") else []
        horas += [q + TENTAR_DE_NOVO for n, q in self._perdidos().items() if n not in {u["name"] for u in us}] if self.pode("novos_mercados") else []
        ate = max(min(horas), self.relogio() + 60) if horas else self.relogio() + 3600
        porque = ("Já fiz a estes dados todas as perguntas a que eles podem responder com honestidade. O próximo passo útil são preços novos." if us else
                  "Preciso de um mercado para estudar. Liga o MT5 do cérebro nas Definições.")
        return Acao("descansar", porque, None, {"ate": ate})

    # -- fazer

    def passo(self) -> Acao:
        """Decide, faz e aponta o que resultou."""
        a = self.decidir()
        self.palco.etapa(a.tipo, a.porque, a.mercado, ate=a.detalhe.get("ate"))
        resultado = getattr(self, "_faz_" + a.tipo)(a)
        if resultado:
            self.m.log(a.tipo, a.mercado, a.porque, resultado)
            self.palco.emitir("decisao", etapa=a.tipo, mercado=a.mercado, porque=a.porque, resultado=resultado)
        return a

    def _faz_atualizar(self, a) -> str | None:
        self.m.set(f"checked:{a.mercado}", self.relogio())
        try:
            n = max(self.of.update(a.mercado).values())
        except DataError as erro:
            return f"Não consegui atualizar, tento mais tarde: {erro}"
        return f"{n} {'barra nova' if n == 1 else 'barras novas'}." if n else None

    def _faz_acoes(self, a) -> str | None:
        self.m.set("checked:carteira", self.relogio())
        try:
            r = Carteira(self.of.home).atualizar()
        except DataError as erro:
            return f"Não consegui atualizar as ações, tento mais tarde: {erro}"
        falhas = f" Sem preços: {', '.join(sorted(r['erros']))}." if r["erros"] else ""
        return f"{r['novas']} barras diárias novas de ações.{falhas}" if r["novas"] or falhas else None

    def _faz_rever(self, a) -> str:
        p = next(p for p in self.of.paper_report() if p["id"] == a.detalhe["conta"])
        self.m.set(f"reviewed:{p['id']}", a.detalhe["ultima"])
        spec = self.m.spec(p["strategy_id"])
        pior = self.of.lab(a.mercado).develop(spec).metrics()["max_drawdown"]
        texto = f"{pt.nome(spec)} vai em {p['return']:+.1%} ao fim de {p['bars']} barras"
        if p["bars"] >= 20 and p["max_drawdown"] < 1.5 * pior:
            self.of.stop_paper(p["id"])
            return f"{texto}. Caiu {pt.num(-100 * p['max_drawdown'], 1)}%, muito além dos {pt.num(-100 * pior, 1)}% do histórico, por isso deixei de a seguir."
        if (p["confidence"] or 0) >= PROVADA:
            return f"{texto}. São {p['confidence']:.0%} de confiança em preços que não existiam quando foi inventada."
        return texto + "."

    def _faz_seguir(self, a) -> str:
        self.of.open_paper(a.detalhe["id"], a.mercado, CAPITAL_FICTICIO)
        return "Abri uma conta fictícia de 10 000. Negoceia a partir da próxima barra."

    def _faz_inventar(self, a) -> str:
        antes = self.m.ideas(a.mercado)
        quero = min(PASSO, a.detalhe["faltam"])
        lote = min(40, quero)
        feito = lambda p: self.palco.progresso(p.get("trials", 0), quero, "ideias neste passo")
        s = self.of.brain(a.mercado).research(generations=quero // lote, batch=lote, exams=0, journal=False, should_stop=self.parar, on_progress=feito)
        if s["state"] == "finished" and s["trials"] <= WORN_OUT * quero:
            self.m.set(f"exhausted:{a.mercado}", antes + s["trials"])
        melhor = "ainda nada que valha a pena guardar" if s["best_after"] is None else f"a melhor pontua {pt.num(s['best_after'])}"
        return f"{antes + s['trials']} ideias testadas ao todo; {melhor}."

    def _faz_sorte(self, a) -> str | None:
        feito = lambda p: self.palco.progresso(p["done"], p["of"], "ideias em mercados de cara ou coroa")
        linha = self.of.luck(a.mercado).catch_up(self.m.ideas(a.mercado), self.parar, feito)
        if linha is None:
            return None
        self.palco.emitir("sorte", mercado=a.mercado, linha=linha.best)
        return f"Com {linha.ideas} ideias em cada um de {linha.worlds} mercados de cara ou coroa, a sorte pura chegou a {pt.num(linha.best)}."

    def _faz_otimizar(self, a) -> str | None:
        r = self.otimizar(a.mercado, a.detalhe["id"])
        if r is None:
            return None
        wf = r["walk_forward"]
        texto = f"Testei {r['testadas']} combinações. " + ("Os parâmetros originais já eram os mais estáveis" if r["antes"]["id"] == r["depois"]["id"] else
                f"Fiquei com {pt.nome(self.m.spec(r['depois']['id']))}, no meio de uma zona estável ({pt.num(r['antes']['nota'])} para {pt.num(r['depois']['nota'])})")
        return texto + f". No walk-forward, {wf['positivas']} de {len(wf['janelas'])} janelas deram positivo."

    def otimizar(self, mercado: str, sid: str) -> dict | None:
        spec = self.m.spec(sid)

        def avancar(i, de, ponto):
            self.palco.progresso(i, de, "combinações de parâmetros")
            self.palco.emitir("combinacao", mercado=mercado, id=sid, nota=ponto["nota"], i=i, de=de)

        r = otimizar(self.of.lab(mercado), spec, avancar, self.parar)
        if r is None:
            if not self.parar():
                self.m.set(f"otimizacao:{mercado}:{sid}", {"nada": True})
            return None
        escolhida = r["depois"]["id"]
        for s, nota in r.pop("tentadas"):  # cada combinação é mais uma tentativa, e a sorte tem de ter tantas
            self.m.record(s, mercado, nota, "optimize", spec_id(s) == escolhida, [sid])
        if escolhida != sid and self.m.strategy(sid, mercado)["status"] == "idea":
            self.m.archive(mercado, escolhida)
        for chave in {sid, escolhida}:
            self.m.set(f"otimizacao:{mercado}:{chave}", r)
        self.palco.emitir("otimizada", mercado=mercado, id=escolhida, mapa=r["mapa"], eixos=r["eixos"])
        return r

    def _faz_exame(self, a) -> str | None:
        feito = lambda p: self.palco.progresso(p.get("done", 0), p.get("of", 1), pt.PREPARAR.get(p["stage"], "a preparar o exame"))
        c = self.of.brain(a.mercado).examine(a.detalhe["id"], feito, self.parar)
        if c["status"] == "idea":
            return None
        falha = next((pt.verificacao(g) for g in c["gates"] if not g["passed"]), None)
        self.palco.emitir("exame", mercado=a.mercado, id=c["id"], nome=pt.nome(c["spec"]), estado=c["status"])
        return f"{pt.nome(c['spec'])}: {pt.ESTADOS[c['status']].lower()}" + (f" ({falha['rotulo'].lower()}: {falha['detalhe']})." if falha else ", passou em tudo.")

    def _faz_arrumar(self, a) -> str:
        e = estudo(self.of, self.of.universe(a.mercado))
        self.m.set(f"settled:{a.mercado}", [e.exames, e.direito])
        linha = self.of.luck(a.mercado).line()
        texto = f"Terminei {a.mercado} com {e.ideias} ideias e {e.exames} {'exame' if e.exames == 1 else 'exames'}."
        return texto + (f" A melhor que sobra pontua {pt.num(e.melhor)}; a sorte chegou a {pt.num(linha.best)}." if linha and e.melhor is not None else "")

    def _faz_montar(self, a) -> str | None:
        r = self.montar(a.mercado, a.detalhe["id"])
        if r is None:
            return None
        m = r["matriz"]["melhor"]
        if m is None:
            return "Em nenhum par e timeframe ficou positiva com operações suficientes. Não escrevi EA."
        fim = f"O EA está pronto: {r['ea']}." if r["ea"] else "Não escrevi EA, porque ainda não passou no exame."
        return f"Porta-se melhor em {m['simbolo']} {mql5.PERIODOS[m['intervalo']]} ({m['operacoes']} operações). {fim}"

    def montar(self, mercado: str, sid: str) -> dict | None:
        spec = self.m.spec(sid)
        matriz = self.of.matriz(spec, lambda i, de, nome: self.palco.progresso(i, de, f"a testar em {nome}"), self.parar)
        if matriz is None:
            return None
        ea, m = None, matriz["melhor"]
        if m:
            if self.m.strategy(sid, mercado)["status"] in PASSOU:
                ea = self.escrever_ea(sid, mercado, m["simbolo"], m["intervalo"], m["mercado"])
            if m["mercado"] != mercado and self.m.strategy(sid, m["mercado"]) is None:  # foi dar-se melhor noutra casa: estuda-se lá também
                self.m.record(spec, m["mercado"], self.of.lab(m["mercado"]).dev_score(spec), "transfer", False, [])
        dossie = {"matriz": matriz, "ea": ea, "mercados": len(self.m.universes())}
        self.m.set(f"dossie:{mercado}:{sid}", dossie)
        self.palco.emitir("matriz", mercado=mercado, id=sid, matriz=matriz)
        return dossie

    def escrever_ea(self, sid: str, mercado: str, simbolo: str, intervalo: str, casa: str | None = None) -> str:
        spec, estado = self.m.spec(sid), self.m.strategy(sid, mercado)["status"]
        por_ano = bars_per_year(self.of.lab(casa or mercado).full[0].ts)
        pasta, nome = self.of.home / "eas", mql5.ficheiro(spec, simbolo, intervalo)
        pasta.mkdir(parents=True, exist_ok=True)
        (pasta / f"{nome}.mq5").write_text(mql5.gerar(spec, simbolo, intervalo, por_ano, estado), encoding="utf-8-sig")
        (pasta / f"{nome}.set").write_text(mql5.otimizacao(spec), encoding="utf-8")
        return f"{nome}.mq5"

    def testar_no_mt5(self, mercado: str, sid: str, simbolo: str | None = None) -> dict:
        """Confirma o backtest no testador do MT5. Sem exame feito, para antes dos dados selados."""
        c, u, lab = self.m.strategy(sid, mercado), self.of.universe(mercado), self.of.lab(mercado)
        barras = {b.symbol: b for b in (lab.full if c["holdout"] else lab.dev)}
        melhor = ((self.m.setting(f"dossie:{mercado}:{sid}") or {}).get("matriz") or {}).get("melhor") or {}
        simbolo = simbolo or (melhor["simbolo"] if melhor.get("mercado") == mercado else next(iter(barras)))
        if u["source"] != "mt5" or simbolo not in barras:
            raise ValueError("só dá para testar no MT5 um símbolo que veio do MT5")
        b = barras[simbolo]
        self.palco.etapa("testar_mt5", f"A confirmar {pt.nome(c['spec'])} em {simbolo} no testador do MT5.", mercado)
        inicio = 252
        r = mt5.testar(c["spec"], simbolo, u["interval"], int(b.ts[inicio]), int(b.ts[-1]), lab.per_year)
        nossas = [t for t in lab.run(c["spec"], b, inicio).trades]
        ganho, perda = sum(t.pnl for t in nossas if t.pnl > 0), -sum(t.pnl for t in nossas if t.pnl <= 0)
        barra = int(np.median(np.diff(b.ts)))
        fora = {k: v for k, v in r.items() if k != "entradas"} | {
            "simbolo": simbolo, "de": iso(b.ts[inicio]), "ate": iso(b.ts[-1]), "comparacao": mt5.comparar(r, [int(b.ts[t.entry]) for t in nossas], barra),
            "nosso_fator": ganho / perda if perda > 0 else None}
        self.m.set(f"teste_mt5:{mercado}:{sid}", fora)
        parte = fora["comparacao"]["parte"]
        self.palco.emitir("decisao", etapa="testar_mt5", mercado=mercado, porque=self.palco.agora["porque"],
                          resultado=f"O MT5 fez {fora['comparacao']['mt5']} entradas e o nosso backtest {len(nossas)}; coincidem {(parte or 0):.0%}.")
        return fora

    def _faz_mercado(self, a) -> str:
        try:
            u = self.of.criar_mt5(a.mercado, a.detalhe["simbolos"], a.detalhe["intervalo"])
        except DataError as erro:
            self.m.set("unreachable", {**self._perdidos(), a.mercado: self.relogio()})
            return f"Não consegui, tento mais tarde: {erro}"
        self.m.set(f"checked:{a.mercado}", self.relogio())
        return f"Carreguei {', '.join(u['symbols'])}. Tudo a partir de {iso(u['holdout_start'])[:10]} fica selado."

    def _faz_descansar(self, a) -> None:
        return None
