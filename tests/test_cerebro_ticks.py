"""Refazer com ticks: se os ticks forem os quatro preços da barra, tem de dar o mesmo que o backtest."""

import numpy as np
import pytest

from cerebro.ticks import comparar, do_mt5
from tradebrain.backtest import run
from tradebrain.data import Bars, DataError
from tradebrain.strategy import normalize, signals

REGRAS = {"mode": "both", "entry": [{"block": "hour_range", "params": {"start": 3, "hours": 5}}], "max_hold": 30}
SPECS = [normalize(REGRAS | x) for x in (
    {"stop": {"kind": "range", "atr": 5}, "take_r": 2, "breakeven_r": 1, "exit_hour": 21, "daily_max": 1},
    {"stop": {"kind": "trail", "atr": 2}}, {"stop": {"kind": "fixed", "atr": 1}, "take_atr": 2, "breakeven": 1}, {})]


def precos(n=6000, semente=3):
    r = np.random.default_rng(semente)
    c = 2000 * np.exp(np.cumsum(r.normal(0, 0.002, n)))
    o = np.concatenate([[2000.0], c[:-1]])
    h, l = np.maximum(o, c) * (1 + abs(r.normal(0, 0.001, n))), np.minimum(o, c) * (1 - abs(r.normal(0, 0.001, n)))
    return Bars("XAUUSD", 1_600_000_000 // 3600 * 3600 + np.arange(n) * 3600, o, h, l, c, np.ones(n))


def ticks_de(b, meio, lado_pior=None, desde=0):
    """Quatro ticks por barra: abertura, o extremo que chega primeiro, o outro e o fecho."""
    def ticks(de, ate):
        a, z = np.searchsorted(b.ts, [max(de, desde), ate])
        s, p = [], []
        for j in range(a, z):
            s += [b.ts[j], b.ts[j] + 900, b.ts[j] + 1800, b.ts[j] + 3599]
            p += [b.open[j], *([b.low[j], b.high[j]] if lado_pior == 1 else [b.high[j], b.low[j]]), b.close[j]]
        return np.array(s, float), np.array(p, float), np.array(p, float) * (1 + meio)
    return ticks


@pytest.mark.parametrize("spec", SPECS)
def test_com_os_ticks_da_barra_da_o_mesmo_que_o_backtest(spec):
    b = precos()
    largura = np.full(len(b), 2e-4)
    ops = run(b, signals(spec, b, 6000), spec, 1e-4, 1e-6, 300, 1e-6, (largura, largura)).trades
    movel = bool(spec["stop"]) and spec["stop"]["kind"] == "trail"
    for lado in (1, -1):  # o extremo pior primeiro, como o backtest supõe
        minhas = [t for t in ops if t.side == lado]
        r = comparar(minhas, b, movel, ticks_de(b, 2e-4, lado))
        assert r["operacoes"] > 30 and r["saidas_diferentes"] == 0
        for x in r["refeitas"]:
            assert x.entrada == pytest.approx(x.antes.entry_price)
            if x.motivo == "stop":  # executa no tick, que passa o nível, mas nunca além do extremo da barra
                extremo = b.low[x.antes.exit] if lado > 0 else b.high[x.antes.exit] * (1 + 2e-4)
                assert lado * extremo - 1e-9 <= lado * x.saida <= lado * x.antes.exit_price + 1e-9
            else:
                assert x.saida == pytest.approx(x.antes.exit_price)
            assert x.pnl <= x.antes.pnl + 1e-9
    assert comparar(ops, b, movel, ticks_de(b, 2e-3))["pf_ticks"] < comparar(ops, b, movel, ticks_de(b, 2e-4))["pf_ticks"]


def test_para_quando_acabam_os_ticks():
    b, spec = precos(), SPECS[0]
    ops = run(b, signals(spec, b, 6000), spec, 1e-4, 0, 300).trades
    r = comparar(ops, b, False, ticks_de(b, 0, desde=int(b.ts[4000])))
    assert r["de"] >= b.ts[4000] and r["sem_ticks"] >= 15
    with pytest.raises(DataError):
        comparar(ops, b, False, lambda de, ate: (np.zeros(0),) * 3)


def test_ticks_do_mt5_cortados_ao_intervalo(monkeypatch):
    monkeypatch.setattr("cerebro.mt5.PAUSA", 0)
    class Falso:
        COPY_TICKS_INFO, pedidos = 1, 0
        def copy_ticks_range(self, simbolo, de, ate, tipo):
            self.pedidos += 1
            s = np.arange(de, ate, 600)
            return np.array([(x * 1000, 1.0, 1.1 if x % 1200 else 0.9) for x in s], dtype=[("time_msc", int), ("bid", float), ("ask", float)])
    falso = Falso()
    ticks = do_mt5(falso, "X")
    s, bid, ask = ticks(86400 * 5 - 1800, 86400 * 5 + 1800)
    assert s.min() >= 86400 * 5 - 1800 and s.max() < 86400 * 5 + 1800 and (ask > bid).all()
    ticks(86400 * 5, 86400 * 5 + 60)
    assert falso.pedidos == 2


def test_a_rutura_do_ouro_so_entra_no_dia_do_intervalo():
    from cerebro.traducoes import TRADUCOES
    b, spec = precos(), normalize(TRADUCOES["WEB-031"][0])
    ops = run(b, signals(spec, b, 6000), spec, 1e-4, 0, 300).trades
    horas = [int(b.ts[t.entry] // 3600 % 24) for t in ops]
    assert len(ops) > 30 and min(horas) >= 9 and max(horas) <= 20
    assert len({int(b.ts[t.entry] // 86400) for t in ops}) == len(ops)
