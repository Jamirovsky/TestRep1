"""Refaz as operações de um backtest com os ticks reais da corretora, só a ler.

O backtest vive de barras: supõe o spread medido por hora e, quando o stop e o alvo cabem na mesma barra, conta o stop.
Aqui cada operação entra e sai ao bid ou ao ask do tick em que isso teria mesmo acontecido. Os sinais e os outros custos são os mesmos.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Callable, Iterable

import numpy as np

from tradebrain.backtest import Trade
from tradebrain.data import Bars, DataError

from . import mt5 as _mt5

DIA = 86400
SEM_TICKS = 15  # operações seguidas sem ticks até concluir que a corretora não guarda mais para trás

# (de, até), em segundos da corretora -> (segundos, bid, ask)
Fonte = Callable[[int, int], tuple[np.ndarray, np.ndarray, np.ndarray]]


@dataclass
class Refeita:
    antes: Trade
    entrada: float
    saida: float
    ts_saida: float
    motivo: str
    pnl: float  # fração do capital à entrada, com os mesmos custos além do spread


def refazer(t: Trade, bars: Bars, movel: bool, ticks: Fonte) -> Refeita | None:
    """A mesma operação, tick a tick. None se faltarem ticks na entrada ou a operação ainda não tiver fim."""
    lado, n = t.side, len(bars)
    fim = t.planned if t.planned is not None else n
    s, bid, ask = ticks(int(bars.ts[t.entry]), int(bars.ts[t.entry + 1]) if t.entry + 1 < n else int(bars.ts[t.entry]) + DIA)
    if not len(s):
        return None
    preco = float((ask if lado > 0 else bid)[0])
    melhor, saida = preco, None
    alvo = None if t.target is None else preco + lado * t.target
    for j in range(t.entry, min(fim, n - 1)):
        if j > t.entry:
            s, bid, ask = ticks(int(bars.ts[j]), int(bars.ts[j + 1]))
        if not len(s):
            continue
        fecho = bid if lado > 0 else ask  # ao que se sai
        parou = tocou = len(s)
        if t.risk is not None:
            nivel = (melhor if movel else preco) - lado * t.risk
            if t.safe is not None and lado * (melhor - preco) >= t.safe:
                nivel = lado * max(lado * nivel, lado * preco)
            onde = np.flatnonzero(lado * fecho <= lado * nivel)
            parou = onde[0] if len(onde) else parou
        if alvo is not None:
            onde = np.flatnonzero(lado * fecho >= lado * alvo)
            tocou = onde[0] if len(onde) else tocou
        if min(parou, tocou) < len(s):
            k = min(parou, tocou)
            saida = (float(fecho[k]), float(s[k]), "stop") if parou <= tocou else (float(alvo), float(s[k]), "target")
            break
        melhor = lado * max(lado * melhor, float((lado * bid).max()))  # como o EA: o stop só mexe na abertura da barra seguinte
    if saida is None:
        if t.planned is None or t.planned >= n:
            return None
        for a in range(5):  # com o mercado fechado, sai no primeiro tick que houver
            s, bid, ask = ticks(int(bars.ts[t.planned]) + a * DIA, int(bars.ts[t.planned]) + (a + 1) * DIA)
            if len(s):
                break
        else:
            return None
        saida = (float((bid if lado > 0 else ask)[0]), float(s[0]), "planned")
    bruto = lambda de, ate: t.size * lado * (ate - de) / de
    outros = bruto(t.entry_price, t.exit_price) - t.pnl  # derrapagem, comissão e swap
    return Refeita(t, preco, saida[0], saida[1], saida[2], bruto(preco, saida[0]) - outros)


def fator_lucro(pnl: Iterable[float]) -> float | None:
    p = np.asarray(list(pnl))
    perdas = -p[p < 0].sum()
    return float(p[p > 0].sum() / perdas) if perdas > 0 else None


def comparar(operacoes: list[Trade], bars: Bars, movel: bool, ticks: Fonte, desde: int = 0, avancar=lambda *_: None) -> dict:
    """Da operação mais recente para trás, até `desde` ou até acabarem os ticks."""
    fechadas = [t for t in operacoes if t.exit is not None and bars.ts[t.entry] >= desde][::-1]
    feitas, falta = [], 0
    for i, t in enumerate(fechadas):
        avancar(i + 1, len(fechadas))
        r = refazer(t, bars, movel, ticks)
        falta = 0 if r else falta + 1
        if r:
            feitas.append(r)
        if falta >= SEM_TICKS:
            break
    if not feitas:
        raise DataError("a corretora não tem ticks para nenhuma destas operações")
    feitas.reverse()
    barras, reais = np.array([r.antes.pnl for r in feitas]), np.array([r.pnl for r in feitas])
    return {"operacoes": len(feitas), "sem_ticks": i + 1 - len(feitas), "de": int(bars.ts[feitas[0].antes.entry]), "ate": int(bars.ts[feitas[-1].antes.entry]),
            "pf_barras": fator_lucro(barras), "pf_ticks": fator_lucro(reais), "media_barras_bps": float(barras.mean() * 1e4), "media_ticks_bps": float(reais.mean() * 1e4),
            "saidas_diferentes": sum((r.motivo in ("stop", "target")) != (r.antes.reason in ("stop", "target")) or (r.motivo != "planned" and r.motivo != r.antes.reason)
                                     for r in feitas),
            "refeitas": feitas}


def do_mt5(mt5, simbolo: str) -> Fonte:
    """Ticks do terminal ligado, pedidos em bocados de um dia no máximo. Guarda só o último bocado."""
    guardado: dict = {}

    def dia(d: int):
        if d not in guardado:
            time.sleep(_mt5.PAUSA)  # o terminal pode ter robôs a trabalhar
            r = mt5.copy_ticks_range(simbolo, d * DIA, (d + 1) * DIA, mt5.COPY_TICKS_INFO)
            if r is None:
                raise DataError(f"{simbolo}: o MT5 não devolveu ticks ({mt5.last_error()[1]})")
            r = r[(r["bid"] > 0) & (r["ask"] >= r["bid"])]
            while len(guardado) >= 8:
                guardado.pop(next(iter(guardado)))
            guardado[d] = r["time_msc"] / 1000, r["bid"].astype(float), r["ask"].astype(float)
        return guardado[d]

    def ticks(de: int, ate: int):
        partes = []
        for d in range(de // DIA, (ate - 1) // DIA + 1):
            s, bid, ask = dia(d)
            a, b = np.searchsorted(s, [de, ate])
            partes.append((s[a:b], bid[a:b], ask[a:b]))
        return tuple(np.concatenate(x) for x in zip(*partes))

    return ticks
