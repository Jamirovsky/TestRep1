"""Otimização com desconfiança: procura o planalto, não o pico.

Tudo aqui usa só dados de desenvolvimento. Cada combinação testada fica na memória como mais uma
tentativa, por isso a fasquia da sorte sobe com a otimização, como tem de ser.
"""

from __future__ import annotations

import itertools
from typing import Callable

import numpy as np

from tradebrain.evaluate import Lab, edge, grid_step, knobs, look_up, max_drawdown, neighbours, turn
from tradebrain.strategy import SpecError, normalize, spec_id

COMBINACOES = 90
JANELAS = 5  # trechos do walk-forward; o primeiro só serve de treino
SIMULACOES = 1000

NOMES = {"stop.atr": "Stop (ATR)", "take_atr": "Alvo (ATR)", "max_hold": "Barras no máximo", "vol_target": "Volatilidade visada",
         "exit_hour": "Hora de fecho", "breakeven": "Stop na entrada após (ATR)", "take_r": "Alvo (vezes o risco)",
         "breakeven_r": "Stop na entrada após (vezes o risco)", "daily_max": "Operações por dia"}


def rotulo(spec: dict, caminho: tuple) -> str:
    """Nome de um parâmetro para mostrar, por exemplo 'Entrada 1 · n'."""
    from tradebrain.strategy import BLOCKS
    if caminho[0] in ("entry", "exit"):
        return f"{BLOCKS[spec[caminho[0]][caminho[1]]['block']].label} · {caminho[3]}" + (" (saída)" if caminho[0] == "exit" else "")
    return NOMES[".".join(map(str, caminho))]


def _valores(spec: dict, caminho: tuple, grelha: list, passos: int) -> list:
    achados = [grid_step(look_up(spec, caminho), grelha, p) for p in range(-passos, passos + 1)]
    return [v for v in achados if v is not None]


def _com(spec: dict, escolhas) -> dict | None:
    for caminho, valor in escolhas:
        spec = turn(spec, caminho, valor)
    try:
        return normalize(spec)
    except SpecError:
        return None


def _sensibilidade(lab: Lab, spec: dict, base: float) -> tuple[list[tuple[float, tuple, list]], dict[str, tuple[dict, float]]]:
    """(os botões da estratégia, do que mais mexe no resultado para o que menos mexe, o que se tentou para o saber)"""
    out, sondas = [], {}
    for caminho, grelha in knobs(spec):
        perto = [s for v in _valores(spec, caminho, grelha, 1) if (s := _com(spec, [(caminho, v)]))]
        notas = [lab.dev_score(s) for s in perto]
        sondas |= {spec_id(s): (s, n) for s, n in zip(perto, notas)}
        out.append((max((abs(n - base) for n in notas), default=0.0), caminho, grelha))
    return sorted(out, key=lambda x: -x[0]), sondas


def otimizar(lab: Lab, spec: dict, avancar: Callable[[int, int, dict], None] = lambda *_: None,
             parar: Callable[[], bool] = lambda: False) -> dict | None:
    """Mapa de parâmetros, walk-forward e Monte Carlo. None se foi mandado parar.

    Devolve também `tentadas`: todas as (spec, pontuação), para quem chama as guardar na memória.
    """
    spec = normalize(spec)
    base = lab.dev_score(spec)
    botoes, sondas = _sensibilidade(lab, spec, base)
    if not botoes:
        return None
    eixos = botoes[:2]
    largos = [_valores(spec, c, g, 3) for _, c, g in eixos]
    plano = [list(zip([c for _, c, _ in eixos], valores)) for valores in itertools.product(*largos)]
    # Os restantes botões variam à volta do ponto de partida, sem encher o mapa.
    for _, c, g in botoes[2:]:
        plano += [[(c, v)] for v in _valores(spec, c, g, 2)]
    plano = plano[:COMBINACOES]
    faixas: dict[str, tuple] = {}
    mapa = []
    for i, escolhas in enumerate(plano):
        if parar():
            return None
        s = _com(spec, escolhas)
        if s is None:
            continue
        sid = spec_id(s)
        if sid not in faixas:
            t = lab.develop(s)
            faixas[sid] = (s, lab.score(s, t), t.returns, t.market, t.per_year)
        nota = faixas[sid][1]
        if len(escolhas) == len(eixos):
            mapa.append({"valores": [v for _, v in escolhas], "nota": nota, "id": sid})
        avancar(i + 1, len(plano), {"id": sid, "nota": nota})
    if spec_id(spec) not in faixas:
        t = lab.develop(spec)
        faixas[spec_id(spec)] = (spec, base, t.returns, t.market, t.per_year)

    tentadas = sondas | {sid: (s, nota) for sid, (s, nota, *_) in faixas.items()}

    # O planalto: cada combinação vale metade o que pontua e metade o que pontuam as vizinhas testadas.
    robustas = {}
    for sid, (s, nota, *_) in faixas.items():
        perto = [faixas[v][1] for v in (spec_id(x) for x in neighbours(s)) if v in faixas]
        robustas[sid] = 0.5 * nota + 0.5 * (float(np.median(perto)) if perto else min(nota, 0.0))
    escolhida = max(robustas, key=robustas.get)
    if robustas[escolhida] < robustas[spec_id(spec)] + 0.05:
        escolhida = spec_id(spec)  # um ganho destes é ruído
    pico = max(faixas, key=lambda k: faixas[k][1])
    for celula in mapa:
        celula["robusta"] = robustas[celula["id"]]
    return {"antes": {"id": spec_id(spec), "nota": base}, "depois": {"id": escolhida, "nota": faixas[escolhida][1], "spec": faixas[escolhida][0]},
            "pico": {"id": pico, "nota": faixas[pico][1]}, "testadas": len(tentadas),
            "eixos": [{"nome": rotulo(spec, c), "valores": v} for (_, c, _), v in zip(eixos, largos)], "mapa": mapa,
            "walk_forward": walk_forward(faixas, spec_id(spec)), "monte_carlo": monte_carlo(lab, faixas[escolhida][0]),
            "tentadas": list(tentadas.values())}


def walk_forward(faixas: dict, original: str) -> dict:
    """Escolhe os parâmetros só com o passado de cada janela e mede-os na janela seguinte.

    Os sinais só usam dados até à própria barra, por isso cortar a série já calculada equivale a
    correr de novo em cada janela.
    """
    ids = list(faixas)
    por_ano = faixas[original][4]
    n = len(faixas[original][2])
    cortes = np.linspace(0, n, JANELAS + 2).astype(int)
    nota = lambda sid, a, b: edge(faixas[sid][2][a:b], faixas[sid][3][a:b], por_ano)
    janelas, junto, fixo = [], [], []
    for k in range(1, JANELAS + 1):
        fim, seguinte = cortes[k], cortes[k + 1]
        melhor = max(ids, key=lambda sid: nota(sid, 0, fim))
        janelas.append({"treino": nota(melhor, 0, fim), "teste": nota(melhor, fim, seguinte), "original": nota(original, fim, seguinte), "id": melhor})
        junto.append(faixas[melhor][2][fim:seguinte])
        fixo.append(faixas[original][2][fim:seguinte])
    treino, teste = np.mean([j["treino"] for j in janelas]), np.mean([j["teste"] for j in janelas])
    pontos = lambda r: [round(float(x), 5) for x in np.cumprod(1 + np.concatenate(r))[np.linspace(0, sum(map(len, r)) - 1, 160).astype(int)]]
    return {"janelas": janelas, "eficiencia": float(teste / treino) if treino > 0 else None, "positivas": sum(j["teste"] > 0 for j in janelas),
            "curva": pontos(junto), "curva_original": pontos(fixo)}


def monte_carlo(lab: Lab, spec: dict, semente: int = 7) -> dict | None:
    """Baralha as operações com reposição: que quedas eram possíveis com a mesma vantagem?"""
    resultado = lab.develop(spec)
    ganhos = np.array([t.pnl for r in resultado.results.values() for t in r.trades if t.exit is not None]) / len(resultado.results)
    if len(ganhos) < 20:
        return None
    ganhos = ganhos[:2000]
    dados = np.random.default_rng(semente).choice(ganhos, (SIMULACOES, len(ganhos)))
    curvas = np.cumprod(1 + np.maximum(dados, -0.999), axis=1)
    topo = np.maximum(np.maximum.accumulate(curvas, axis=1), 1.0)
    quedas = (curvas / topo - 1).min(axis=1)
    onde = np.unique(np.linspace(0, len(ganhos) - 1, 60).astype(int))
    faixa = lambda p: [round(float(x), 4) for x in np.percentile(curvas[:, onde], p, axis=0)]
    return {"operacoes": len(ganhos), "p5": faixa(5), "p50": faixa(50), "p95": faixa(95), "queda_tipica": float(np.median(quedas)),
            "queda_ma": float(np.percentile(quedas, 5)), "queda_vivida": max_drawdown(resultado.returns),
            "perder": float(np.mean(curvas[:, -1] < 1))}
