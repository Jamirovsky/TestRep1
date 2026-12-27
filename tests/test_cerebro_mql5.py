"""O EA tem de decidir o mesmo que o backtest: compila-se o código dos sinais em C++ e compara-se."""

import re
import shutil
import subprocess

import numpy as np
import pytest

from cerebro import mql5
from tradebrain.brain import CLASSICS, CLASSICS_INTRADAY
from tradebrain.data import Bars, synthetic
from tradebrain.strategy import BLOCKS, compares

CASCA = r"""
#include <vector>
#include <cmath>
#include <cfloat>
#include <cstdio>
#include <algorithm>
typedef long long datetime;
struct MqlRates { datetime time; double open, high, low, close; long long tick_volume; };
template<class A> void ArrayResize(std::vector<A>& x, int n) { x.resize(n); }
#define MathMax std::max
#define MathMin std::min
#define MathSqrt std::sqrt
#define MathAbs std::fabs
"""


def em_cpp(codigo):
    codigo = re.sub(r"double &(\w+)\[\]", r"std::vector<double> &\1", codigo)
    codigo = re.sub(r"\bMqlRates (\w+)\[\]", r"std::vector<MqlRates> \1", codigo)
    return re.sub(r"\bdouble ((?:\w+\[\],?)+);", lambda m: "std::vector<double> " + m[1].replace("[]", "") + ";", codigo)


def intradiario(n=2600):
    """Barras de uma hora, cinco dias por semana, com horas em falta."""
    b = synthetic("X", 5, n=n)
    horas = np.array([h for h in range(3 * n) if h // 24 % 7 < 5 and h % 24 not in (0, 23)][:n])
    volume = np.round(b.volume)
    return Bars("X", 1_700_006_400 // 86400 * 86400 + horas * 3600, b.open, b.high, b.low, b.close, volume)


@pytest.mark.skipif(not shutil.which("g++"), reason="precisa de um compilador de C++")
def test_os_sinais_do_ea_sao_os_do_backtest(tmp_path):
    b = intradiario()
    casos = [(k, s, combo) for k, bloco in BLOCKS.items() if not bloco.compares for s in (1, -1)
             for combo in ([{p: g[j % len(g)] for p, g in bloco.params.items()} for j in (0, 1, 3)])]
    onde = list(range(0, 400, 9)) + list(range(400, len(b), 23))
    linhas = "\n".join(f"for(int i : onde) putchar(B_{k}({s},i,{','.join(str(v) for v in c.values())})?'1':'0'); putchar('\\n');" for k, s, c in casos)
    barras = ",".join(f"{{{t},{o!r},{h!r},{l!r},{c!r},{int(v)}}}" for t, o, h, l, c, v in
                      zip(b.ts.tolist(), b.open.tolist(), b.high.tolist(), b.low.tolist(), b.close.tolist(), b.volume.tolist()))
    fonte = tmp_path / "sinais.cpp"
    fonte.write_text(CASCA + em_cpp(mql5.SINAIS) + f"\nstatic MqlRates dados[]={{{barras}}};\nint main(){{R.assign(dados,dados+{len(b)});T={len(b)};"
                     f"std::vector<int> onde={{{','.join(map(str, onde))}}};\n{linhas}\n}}")
    subprocess.run(["g++", "-O1", "-o", str(tmp_path / "sinais"), str(fonte)], check=True, capture_output=True)
    saida = subprocess.run([str(tmp_path / "sinais")], capture_output=True, text=True, check=True).stdout.split()
    acesos = 0
    for (k, s, c), linha in zip(casos, saida, strict=True):
        certo = "".join("1" if x else "0" for x in BLOCKS[k].test(b, s, **c)[onde])
        assert linha == certo, (k, s, c)
        acesos += "1" in certo
    assert acesos > 0.8 * len(casos)  # a comparação só vale se as condições acontecem


def test_o_ea_traz_as_regras_e_recusa_conta_real():
    sozinhas = [s for s in CLASSICS + CLASSICS_INTRADAY if not compares(s)]
    for spec in sozinhas:
        codigo = mql5.gerar(spec, "XAUUSD", "1h", 6000)
        assert "__" not in codigo and codigo.count("{") == codigo.count("}") and codigo.count("(") == codigo.count(")")
        assert "input bool PermitirContaReal=false" in codigo and "ACCOUNT_TRADE_MODE_REAL && !PermitirContaReal" in codigo
        for papel in ("entry", "exit"):
            for c in spec[papel]:
                assert f"B_{c['block']}(s,i," in codigo
        assert "||Y" in mql5.otimizacao(spec)
    for spec in CLASSICS:
        if spec not in sozinhas:  # um EA não vê os outros símbolos
            with pytest.raises(ValueError, match="compara símbolos"):
                mql5.gerar(spec, "XAUUSD", "1h", 6000)
    assert mql5.ficheiro(CLASSICS[0], "EURUSD.r", "4h").endswith("_EURUSDr_H4")
