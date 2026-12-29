"""A oficina: o espaço de trabalho do TradeBrain, com MT5, catálogo e escolha do par e do timeframe."""

from __future__ import annotations

import json
import time
from pathlib import Path

import numpy as np

from tradebrain.brain import Brain
from tradebrain.data import Bars, iso
from tradebrain.evaluate import FOLDS, MIN_DEV_TRADES, WARMUP, edge, gate
from tradebrain.strategy import INTRADAY, families, niche, spec_id
from tradebrain.workspace import Workspace, curve, trade_list

from . import catalogo, mt5, pt
from .avisos import avisos
from .palco import Palco

PASSOU = ("validated", "promising")  # estados de quem fez o exame e não chumbou; só estas têm EA

TIMEFRAMES = ["15m", "30m", "1h", "4h", "1d"]
MIN_OPERACOES_CELULA = 20
VELAS = 110  # velas mostradas ao vivo
ENTRE_AMOSTRAS = 1.2  # segundos entre gráficos ao vivo


class Cerebro(Brain):
    """O inventor, com quem o queira ver a trabalhar."""

    palco: Palco | None = None
    _ultima = 0.0

    def _try(self, spec, op, parents, run_id):
        ficou = super()._try(spec, op, parents, run_id)
        if self.palco:
            sid = spec_id(spec)
            nota, _ = self.lab.measure(spec)
            dados = {"id": sid, "nome": pt.nome(spec), "regras": pt.descrever(spec), "origem": pt.ORIGENS.get(op, op), "pais": parents,
                     "nota": nota, "ficou": ficou, "familias": families(spec), "modo": spec["mode"], "mercado": self.universe}
            sid_medido, faixa = self.lab.latest or (None, None)
            if sid_medido == sid:
                onde = np.linspace(0, len(faixa.returns) - 1, 70).astype(int)
                dados["curva"] = [round(float(x), 4) for x in np.cumprod(1 + faixa.returns)[onde]]
                if ficou or time.time() - Cerebro._ultima > ENTRE_AMOSTRAS:
                    Cerebro._ultima = time.time()
                    dados["amostra"] = amostra(faixa, self.lab.dev, self.rng_visual)
            self.palco.emitir("ideia", **dados)
        return ficou

    rng_visual = np.random.default_rng()  # à parte, para ver não mudar o que se inventa


def amostra(faixa, barras: list[Bars], sorte) -> dict | None:
    """Um trecho do gráfico onde esta ideia negociou, só com dados de desenvolvimento."""
    com = [b for b in barras if faixa.results.get(b.symbol) and faixa.results[b.symbol].trades]
    if not com:
        return None
    b = com[int(sorte.integers(len(com)))]
    ops = faixa.results[b.symbol].trades
    alvo = ops[int(sorte.integers(len(ops)))]
    de = max(0, min(alvo.entry - VELAS // 3, len(b) - VELAS))
    return velas(b, ops, de, de + VELAS)


def velas(b: Bars, ops: list, de: int, ate: int) -> dict:
    ate = min(ate, len(b))
    return {"simbolo": b.symbol, "de": iso(b.ts[de]), "ate": iso(b.ts[ate - 1]), "t": b.ts[de:ate].tolist(),
            "velas": [[float(f"{x:.7g}") for x in linha] for linha in zip(b.open[de:ate], b.high[de:ate], b.low[de:ate], b.close[de:ate])],
            "ops": [{"e": t.entry - de, "s": None if t.exit is None else t.exit - de, "lado": t.side, "pe": float(t.entry_price),
                     "ps": float(t.exit_price), "ganho": float(t.pnl)} for t in ops if t.entry < ate and (t.exit is None or t.exit >= de)]}


class Oficina(Workspace):
    palco: Palco | None = None  # comum a todas as threads
    comparing = False  # um EA negoceia um símbolo e não vê os outros

    def __init__(self, home=None):
        super().__init__(home)
        guardado = self.memory.setting("mt5") or {}
        mt5.usar(guardado.get("pasta"), guardado.get("so_ler", False))

    def catalogo(self) -> list[dict]:
        return catalogo.ler(self.caminho_catalogo())

    def caminho_catalogo(self) -> Path:
        return Path(self.memory.setting("catalogo") or self.home / "estrategias.json")

    def brain(self, name: str, seed: int | None = None) -> Cerebro:
        c = Cerebro(self.memory, self.lab(name), name, seed, self.luck(name), self.again(name))
        c.palco, c.alone = self.palco, True
        diario = self.memory.universe(name)["interval"] == "1d"
        c.seeds = [s for s in catalogo.sementes(self.catalogo()) if not (diario and _so_intradiaria(s))]
        c.again.seeds = c.seeds
        return c

    def criar_mt5(self, nome: str, simbolos: list[str], intervalo: str) -> dict:
        """Um mercado novo com preços e custos da corretora."""
        barras, cobra = mt5.mercado(simbolos, intervalo, (self.memory.setting("mt5") or {}).get("comissao_bps", 0.0))
        linha = np.unique(np.concatenate([b.ts for b in barras]))
        corte = linha[int(len(linha) * 0.75)]
        # Um símbolo com pouca história antes do corte não ensina nada e estragava a comparação.
        barras = [b for b in barras if len(b) >= 600 and np.searchsorted(b.ts, corte) > WARMUP + 300] or barras
        return self.create(nome, barras, "mt5", intervalo, int(min(b.ts[0] for b in barras)),
                           costs={b.symbol: cobra[b.symbol] for b in barras})

    def reavaliar(self, nome: str, custos: dict | None = None, avancar=lambda *_: None) -> dict:
        """Volta a pontuar tudo o que já se tentou num mercado, com custos novos, e corrige os exames já feitos.

        Os olhares aos dados selados continuam contados. A linha da sorte mede-se de novo, com os mesmos custos.
        """
        m, u = self.memory, self.universe(nome)
        if custos:
            (self.folder(nome) / "costs.json").write_text(json.dumps(custos, indent=1), encoding="utf-8")
        antes = {c["id"]: c["status"] for c in m.strategies(nome) if c["holdout"]}
        c, lab, feitas = Brain(m, self.lab(nome), nome), self.lab(nome), []
        c.focus, c.pool = None, {}
        specs = m.specs(nome)
        for i, (sid, spec) in enumerate(specs.items()):  # pela ordem em que foram inventadas
            nota, forma = lab.measure(spec)
            e = {"id": sid, "spec": spec, "score": nota, "shape": forma}
            ficou, _ = c._admit(e)
            if ficou:
                c.pool[niche(spec)] = e
            feitas.append((nota, int(ficou), sid))
            if i % 50 == 0:
                avancar("ideias", i, len(specs))
        m.rejudge(nome, feitas, {k: e["id"] for k, e in c.pool.items()})
        for pasta in ("luck", "again"):
            for f in (self.home / pasta).glob(f"{nome}-[0-9].db*"):
                f.unlink()
        m.set(f"again:{nome}", None)
        for chave in (f"settled:{nome}", f"otimizacao:{nome}:", f"dossie:{nome}:"):
            m.forget(chave)
        linha = self.luck(nome).catch_up(len(specs), on_progress=lambda p: avancar("sorte", p["done"], p["of"])) if antes else None
        for sid in antes:
            spec, nota = m.spec(sid), next(n for n, _, s in feitas if s == sid)
            provas = lab.dev_gates(spec) + [gate("Bate a sorte pura", nota > linha.best,
                                                 f"pontuação {pt.num(nota)}; a mesma procura em {linha.worlds} mercados de cara ou coroa chegou a {pt.num(linha.best)}")]
            m.regrade(sid, nome, provas, *lab.holdout_exam(spec))
        return {"ideias": len(specs), "melhor": m.best(nome), "sorte": linha.best if linha else None, "intervalo": u["interval"],
                "exames": [(sid, estado, m.strategy(sid, nome)) for sid, estado in antes.items()]}

    # -- escolher o par e o timeframe

    def matriz(self, spec: dict, avancar=lambda *_: None, parar=lambda: False) -> dict | None:
        """Como se porta a estratégia em cada par e timeframe, só com dados de desenvolvimento."""
        celulas = []
        inventados = self.memory.universes()
        mercados = [u for u in inventados if u["source"] == "mt5"] or [u for u in inventados if u["source"] != "mt5"]
        for i, u in enumerate(mercados):
            if parar():
                return None
            avancar(i, len(mercados), u["name"])
            if u["interval"] == "1d" and _so_intradiaria(spec):
                continue
            lab = self.lab(u["name"])
            faixa = lab.develop(spec)
            for simbolo, (nossa, mercado) in faixa.by_symbol.items():
                ops = [t for t in faixa.results[simbolo].trades if t.exit is not None]
                certos = ~np.isnan(nossa)
                nossa, mercado = nossa[certos], mercado[certos]
                partes = [edge(a, b, faixa.per_year) for a, b in zip(np.array_split(nossa, FOLDS), np.array_split(mercado, FOLDS))]
                nota = float(np.mean(partes) - 0.5 * np.std(partes))
                if len(ops) < MIN_OPERACOES_CELULA:
                    nota = min(nota, 0.0)
                ganho, perda = sum(t.pnl for t in ops if t.pnl > 0), -sum(t.pnl for t in ops if t.pnl <= 0)
                curva = np.cumprod(1 + nossa)
                celulas.append({"simbolo": simbolo, "intervalo": u["interval"], "mercado": u["name"], "nota": nota, "operacoes": len(ops),
                                "fator": ganho / perda if perda > 0 else None, "retorno": float(curva[-1] ** (faixa.per_year / len(nossa)) - 1),
                                "queda": float(np.min(curva / np.maximum(np.maximum.accumulate(curva), 1.0)) - 1),
                                "custo_bps": lab.costs.get(simbolo, {}).get("fill_bps", lab.cost * 1e4)})
        # Uma célula boa rodeada de más é acaso: conta também o mesmo par noutros timeframes e os outros pares no mesmo.
        for c in celulas:
            mesmo = [x["nota"] for x in celulas if x["simbolo"] == c["simbolo"] and x is not c]
            vizinhos = [x["nota"] for x in celulas if x["mercado"] == c["mercado"] and x is not c]
            c["robusta"] = 0.6 * c["nota"] + 0.2 * (np.mean(mesmo) if mesmo else 0.0) + 0.2 * (np.mean(vizinhos) if vizinhos else 0.0)
            c["robusta"] = float(c["robusta"])
        boas = [c for c in celulas if c["nota"] > 0 and c["operacoes"] >= MIN_OPERACOES_CELULA]
        melhor = max(boas, key=lambda c: c["robusta"], default=None)
        return {"celulas": celulas, "melhor": melhor, "intervalos": [t for t in TIMEFRAMES if any(c["intervalo"] == t for c in celulas)],
                "simbolos": list(dict.fromkeys(c["simbolo"] for c in celulas))}

    # -- cartões para a interface

    def cartao(self, c: dict, resumo: bool = False) -> dict:
        """Uma estratégia em português."""
        sid, u = c["id"], c["universe"]
        dossie = self.memory.setting(f"dossie:{u}:{sid}") or {}
        out = {"id": sid, "nome": pt.nome(c["spec"]), "estado": c["status"], "estado_pt": pt.ESTADOS[c["status"]], "nota": c["score"],
               "confianca": c["confidence"], "mercado": u, "intervalo": self.memory.universe(u)["interval"], "modo": c["spec"]["mode"],
               "origem": pt.ORIGENS.get(c["origin"], c["origin"]), "melhor": (dossie.get("matriz") or {}).get("melhor"),
               "otimizada": self.memory.setting(f"otimizacao:{u}:{sid}") is not None, "familias": families(c["spec"])}
        if not resumo:
            out |= {"spec": c["spec"], "regras": pt.descrever(c["spec"]), "verificacoes": [pt.verificacao(g) for g in c["gates"]], "pais": c["parents"],
                    "matriz": dossie.get("matriz"), "ea": dossie.get("ea") if c["status"] in PASSOU else None, "teste_mt5": self.memory.setting(f"teste_mt5:{u}:{sid}"),
                    "otimizacao": self.memory.setting(f"otimizacao:{u}:{sid}"), "selado": c["holdout"]}
        return out

    def ficha(self, sid: str, universo: str) -> dict:
        """Tudo sobre uma estratégia, com gráficos. Os dados selados só aparecem depois do exame."""
        c = self.memory.strategy(sid, universo)
        if c is None:
            raise KeyError("essa estratégia ainda não foi testada nesse mercado")
        lab = self.lab(universo)
        dev = lab.develop(c["spec"])
        out = self.cartao(c) | {"dev": dev.metrics(), "curva": curve(dev), "operacoes": trade_list(dev), "selado_desde": iso(lab.holdout_start),
                                "curva_selada": None, "simbolos": list(dev.by_symbol)}
        visto = dev
        if c["holdout"]:
            visto = lab.holdout(c["spec"])
            out |= {"curva_selada": curve(visto), "operacoes": out["operacoes"] + trade_list(visto)}
        out["operacoes"] = out["operacoes"][-150:][::-1]
        out["avisos"] = avisos(c["spec"], visto, lab.costs, float(np.median(np.diff(lab.full[0].ts))))
        return out

    def grafico(self, sid: str, universo: str, simbolo: str | None, fim: int | None, quantas: int = 260) -> dict:
        """Velas com as operações da estratégia. Antes do exame, acaba onde começam os dados selados."""
        c = self.memory.strategy(sid, universo)
        if c is None:
            raise KeyError("essa estratégia ainda não foi testada nesse mercado")
        lab = self.lab(universo)
        barras = lab.full if c["holdout"] else lab.dev
        b = next((b for b in barras if b.symbol == simbolo), barras[0])
        ops = lab.run(c["spec"], b, WARMUP).trades
        ate = len(b) if fim is None else max(quantas, min(int(fim), len(b)))
        de = max(0, ate - quantas)
        return velas(b, ops, de, ate) | {"fim": ate, "total": len(b), "simbolos": [x.symbol for x in barras],
                                         "marcas": [[t.entry, t.side, float(t.pnl)] for t in ops[-400:]]}

    def experimentar(self, universo: str, spec: dict) -> dict:
        """Backtest imediato de uma estratégia que está a ser montada, sem a guardar."""
        from tradebrain.strategy import normalize
        spec, lab = normalize(spec), self.lab(universo)
        faixa = lab.develop(spec)
        return {"id": spec_id(spec), "nome": pt.nome(spec), "regras": pt.descrever(spec), "nota": lab.score(spec, faixa), "dev": faixa.metrics(),
                "curva": curve(faixa, 260), "spec": spec, "por_simbolo": [{"simbolo": s, "vantagem": edge(r[~np.isnan(r)], m[~np.isnan(r)], faixa.per_year),
                "operacoes": len(faixa.results[s].trades)} for s, (r, m) in faixa.by_symbol.items()]}


def _so_intradiaria(spec: dict) -> bool:
    return "exit_hour" in spec or any(c["block"] in INTRADAY for c in spec["entry"] + spec["exit"])


def mercado_inventado(oficina: Oficina, nome: str = "demo-H1", intervalo: str = "1h", semente: int = 11, vantagem: float = 0.5,
                      barras: int = 24_000) -> dict:
    """Um mercado de barras curtas inventado, para experimentar a plataforma sem MT5.

    Junta uma tendência escondida e ruído. A `vantagem` normal é a que uma boa procura encontra, mas à justa; com 0 não há nada.
    """
    from tradebrain.data import synthetic
    passo = {"15m": 900, "30m": 1800, "1h": 3600, "4h": 14400, "1d": 86400}[intervalo]
    por_dia, tamanho = 86400 // passo, 0.2 * (passo / 3600) ** 0.5
    k = np.arange(20_454 * por_dia)  # barras desde 1970 até ao fim de 2025
    k = k[(k // por_dia + 3) % 7 < 5][-barras:]
    feitas = []
    for i in range(4):
        a, b = (synthetic(f"DEMO{i + 1}", semente * 100 + i + 50 * j, n=barras, trending=j == 0) for j in range(2))
        junta = lambda campo: 100 * np.exp(tamanho * (vantagem * np.log(getattr(a, campo) / a.open[0])
                                                      + (1 - vantagem**2) ** 0.5 * np.log(getattr(b, campo) / b.open[0])))
        feitas.append(Bars(a.symbol, k * passo, *(junta(c) for c in ("open", "high", "low", "close")), np.round(a.volume)))
    return oficina.create(nome, feitas, "synthetic", intervalo)
