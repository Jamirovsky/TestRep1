"""O processo que lê do terminal do dono: passa os dados, não aceita mais nada e, no Windows, não abre programas."""

import platform

import pytest

from cerebro import mt5
from cerebro.leitor import Leitor
from tradebrain.data import DataError

FALSO = '''
import collections, os, subprocess, sys
import numpy as np
ACCOUNT_TRADE_MODE_REAL, TIMEFRAME_H1 = 2, 16385
Ficha = collections.namedtuple("Ficha", "name point")
def initialize(path=None, **k):
    try:  # como o verdadeiro: abre o terminal que não encontra
        return subprocess.run([sys.executable, "-c", f"open({path!r} + '.aberto', 'w')"]).returncode == 0
    except OSError:
        return False
def last_error(): return (-10003, "IPC initialize failed")
def account_info(): return None
def symbol_info(nome): return Ficha(nome, 0.01)
def symbols_get(filtro): return (Ficha("A", 1.0), Ficha("B", 2.0))
def copy_rates_from_pos(*a):
    print("barulho")
    return np.array([(1, 2.0)], dtype=[("time", int), ("close", float)])
def copy_ticks_from(*a): raise RuntimeError("não há")
def copy_ticks_range(*a): os._exit(1)
def order_send(x): open("ordem", "w")
'''


@pytest.fixture
def falso(tmp_path, monkeypatch):
    (tmp_path / "MetaTrader5.py").write_text(FALSO, encoding="utf-8")
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))
    return tmp_path


def test_passa_as_leituras_e_mais_nada(falso):
    leitor = Leitor()
    try:
        assert leitor.symbol_info("X").point == 0.01 and [s.name for s in leitor.symbols_get("*")] == ["A", "B"]
        assert leitor.TIMEFRAME_H1 == 16385 and leitor.copy_rates_from_pos("X", 1, 0, 1)["close"].tolist() == [2.0]
        with pytest.raises(DataError, match="não há"):
            leitor.copy_ticks_from("X", 0, 1, 1)
        for proibida in ("order_send", "Ficha", "os"):
            with pytest.raises(DataError, match="não é uma leitura"):
                getattr(leitor, proibida)
        with pytest.raises(DataError, match="não é uma leitura"):
            leitor._pede("order_send", ({},), {})
        with pytest.raises(DataError, match="parou a meio"):
            leitor.copy_ticks_range("X", 0, 1, 1)
    finally:
        leitor.shutdown()
    assert leitor._p.poll() is not None


@pytest.mark.skipif(platform.system() != "Windows", reason="a proibição é do Windows")
def test_se_o_terminal_fechar_antes_de_ligar_ninguem_o_abre(falso, monkeypatch):
    terminal = falso / "terminal64.exe"
    terminal.write_text("x")
    monkeypatch.setattr(mt5, "_abertos", lambda: [(7, str(terminal.resolve()))])  # estava aberto quando se verificou
    mt5.usar(falso, True)
    try:
        assert "não respondeu" in mt5.estado()["texto"]
    finally:
        mt5.usar(None)
    assert not (falso / "terminal64.exe.aberto").exists()
