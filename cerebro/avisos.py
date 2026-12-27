"""Razões para desconfiar de uma estratégia que as verificações não chumbam."""

from __future__ import annotations

from itertools import combinations

import numpy as np

from .pt import num

MAIORES = 5
MIN_OPERACOES = 20
JUNTOS = 0.7  # correlação a partir da qual dois pares contam quase como um


def avisos(spec: dict, track, custos: dict, segundos: float) -> list[dict]:
    """`track` é o que a estratégia fez; `custos`, o que a corretora cobra por símbolo; `segundos`, a duração da barra."""
    out = []
    aviso = lambda rotulo, detalhe: out.append({"rotulo": rotulo, "detalhe": detalhe})
    if spec["stop"] is None:
        aviso("Não tem stop", "Uma operação má pode perder muito mais do que qualquer uma do histórico.")
    feitas = [(s, t) for s, r in track.results.items() for t in r.trades if t.exit is not None]
    if len(feitas) >= MIN_OPERACOES:
        ganhos = np.sort([t.pnl for _, t in feitas])[::-1]
        if ganhos.sum() > 0 and ganhos[MAIORES:].sum() <= 0:
            aviso("Lucro concentrado", f"Sem as {MAIORES} maiores das {len(ganhos)} operações, o conjunto perdia dinheiro.")
        por_data = [t.pnl for _, t in sorted(feitas, key=lambda x: track.stamps[x[0]][x[1].entry])]
        ultimas = por_data[-max(MIN_OPERACOES, len(por_data) // 5):]
        if sum(por_data) > 0 and sum(ultimas) < 0:
            aviso("A perder ultimamente", f"As últimas {len(ultimas)} operações, somadas, dão prejuízo.")
    if feitas and segundos <= 3600:
        quartos = np.array([int(track.stamps[s][t.entry]) // 900 % 96 for s, t in feitas])
        horas = np.bincount(quartos // 4, minlength=24)
        janela = horas + np.roll(horas, -1) + np.roll(horas, -2)
        h = int(np.argmax(janela))
        if janela[h] >= 0.8 * len(feitas):
            aviso("Presa a umas horas", f"{100 * janela[h] / len(feitas):.0f}% das entradas são entre as {h:02d}h e as {(h + 3) % 24:02d}h da corretora.")
        caras = 0
        for (s, _), q in zip(feitas, quartos):
            dia = custos.get(s, {}).get("spread_day")
            caras += dia is not None and dia[q] > 3 * float(np.median(dia))
        if caras >= 0.2 * len(feitas):
            aviso("Entra com o spread aberto", f"{100 * caras / len(feitas):.0f}% das entradas pagam mais do triplo do spread normal. O custo está contado, mas em dias maus é pior.")
    correl = []
    mexeu = {s: (track.stamps[s][-len(m):], m) for s, (_, m) in track.by_symbol.items()}  # comprar e manter, com a hora de cada barra
    for (ta, a), (tb, b) in combinations(mexeu.values(), 2):
        _, ia, ib = np.intersect1d(ta, tb, assume_unique=True, return_indices=True)  # cada par tem as suas barras em falta
        if len(ia) > 100:
            correl.append(abs(float(np.corrcoef(a[ia], b[ib])[0, 1])))
    if correl and np.mean(correl) >= JUNTOS:
        aviso("Pares quase iguais", f"Os {len(track.by_symbol)} pares movem-se juntos (correlação média de {num(np.mean(correl))}), por isso provam menos do que parecem.")
    return out
