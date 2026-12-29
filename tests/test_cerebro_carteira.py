"""A conta fictícia das ações: regras, divisões, preços impossíveis e nada de operações para trás."""

import json

import numpy as np
import pytest

from cerebro.carteira import Acao, Carteira, limpar, seguir
from cerebro.cli import main
from tradebrain.data import Bars, DataError, write_csv

DIA = 86400


def acao(j, n=700, inicio=1_600_041_600):
    r = np.random.default_rng(j)
    c = 100 * np.exp(np.cumsum(r.normal(0.0004, 0.01 + 0.002 * j, n)))
    o = np.concatenate([[100.0], c[:-1]]) * (1 + r.normal(0, 0.004, n))
    h, l = np.maximum(o, c) * (1 + abs(r.normal(0, 0.006, n))), np.minimum(o, c) * (1 - abs(r.normal(0, 0.006, n)))
    dias = np.array([d for d in range(2 * n) if (inicio // DIA + d + 3) % 7 < 5][:n])
    return Bars(f"A{j}.NAS", inicio + dias * DIA, o, h, l, c, np.ones(n))


def grupo(n=8, muda=lambda b: b):
    return [Acao(b.symbol, *limpar(muda(b)), {}) for b in map(acao, range(n))]


@pytest.fixture(scope="module")
def solta():
    return seguir(grupo(), None, 0, posicoes=None)


def test_cada_operacao_cumpre_as_regras(solta):
    por_nome = {a.nome: a.barras for a in grupo()}
    assert len(solta.fechadas) > 20 and {x["porque"] for x in solta.fechadas} <= {"alvo", "tempo"}
    for x in solta.fechadas:
        b = por_nome[x["acao"]]
        i, z = np.searchsorted(b.ts, [x["entrou"], x["saiu"]])
        assert x["entrada"] == pytest.approx(min(0.99 * b.low[i - 1], b.open[i])) and b.low[i] <= 0.99 * b.low[i - 1]
        assert z > i and all(b.high[k] < 1.0175 * b.close[k - 1] for k in range(i + 1, z))
        if x["porque"] == "alvo":
            assert x["saida"] == pytest.approx(max(1.0175 * b.close[z - 1], b.open[z]))
        assert x["ganho_dobro"] < x["ganho"] < x["saida"] / x["entrada"] - 1


def test_doze_lugares_e_primeiro_as_mais_caidas():
    r = seguir(grupo(), None, 0, posicoes=1)
    vezes = sorted((x["entrou"], x["saiu"]) for x in r.fechadas)
    assert vezes and all(b[0] > a[1] for a, b in zip(vezes, vezes[1:]))
    livre = seguir(grupo(), None, 0, posicoes=100)
    assert r.de_fora and not livre.de_fora


def test_so_entra_depois_do_arranque_e_o_futuro_nao_muda_o_passado(solta):
    acoes = grupo()
    meio = int(acoes[0].barras.ts[400])
    tarde = seguir(acoes, None, meio)
    assert all(x["entrou"] > meio for x in tarde.fechadas + tarde.abertas) and tarde.curva[0][0] > meio
    corta = grupo(muda=lambda b: b.head(500))
    antes = seguir(corta, None, 0, posicoes=None)
    fim = int(corta[0].barras.ts[-1])
    assert antes.fechadas == [x for x in solta.fechadas if x["saiu"] <= fim]


def test_uma_divisao_com_a_posicao_aberta_nao_muda_o_resultado(solta):
    alvo = max(solta.fechadas, key=lambda x: x["saiu"] - x["entrou"])

    def divide(b):
        if b.symbol != alvo["acao"]:
            return b
        k = int(np.searchsorted(b.ts, alvo["saiu"]))
        partes = [np.concatenate([getattr(b, c)[:k], getattr(b, c)[k:] / 10]) for c in ("open", "high", "low", "close")]
        return Bars(b.symbol, b.ts, *partes, b.volume)

    acoes = grupo(muda=divide)
    assert [len(a.divisoes) for a in acoes if a.nome == alvo["acao"]] == [1]
    outra = seguir(acoes, None, 0, posicoes=None)
    assert [x["ganho"] for x in outra.fechadas] == pytest.approx([x["ganho"] for x in solta.fechadas])


def test_numa_vela_impossivel_nada_executa(solta):
    x = solta.fechadas[5]

    def estraga(b):
        if b.symbol == x["acao"]:
            b.low[np.searchsorted(b.ts, x["entrou"])] *= 0.4
        return b

    r = seguir(grupo(muda=estraga), None, 0, posicoes=None)
    assert {"acao": x["acao"], "ts": x["entrou"], "o_que": "compra"} in r.por_confirmar
    assert (x["acao"], x["entrou"]) not in {(y["acao"], y["entrou"]) for y in r.fechadas}


def test_so_conta_quem_esta_no_indice():
    acoes = grupo()
    meio = int(acoes[0].barras.ts[350])
    r = seguir(acoes, {f"A{j}": [[0, meio if j == 7 else 1 << 40]] for j in range(8)}, 0, posicoes=None)
    assert any(x["acao"] == "A7.NAS" for x in r.fechadas) and all(x["entrou"] <= meio + 4 * DIA for x in r.fechadas if x["acao"] == "A7.NAS")


def test_a_conta_guardada(tmp_path, monkeypatch, capsys):
    c = Carteira(tmp_path)
    membros = {f"A{j}": [[0, 1 << 40]] for j in range(8)}
    with pytest.raises(DataError, match="faltam os preços"):
        c.abrir(membros)
    todas = [acao(j) for j in range(8)]
    for b in todas:
        write_csv(b.head(600), c.precos / f"{b.symbol}.csv")
    c.abrir(membros, agora=int(todas[0].ts[600]) - 4 * 3600)
    with pytest.raises(DataError, match="já está aberta"):
        c.abrir(membros)
    r = c.relatorio()
    assert r["dias"] == 0 and r["capital"] == 10_000 and r["faltam"] == 50

    def novas(ultimas, intervalo):
        assert set(ultimas) == {b.symbol for b in todas} and ultimas["A0.NAS"] == todas[0].ts[599]
        return {b.symbol: Bars(b.symbol, *(getattr(b, k)[600:] for k in ("ts", "open", "high", "low", "close", "volume"))) for b in todas[1:]}, {"A0.NAS": "sem resposta"}

    monkeypatch.setattr("cerebro.mt5.barras_novas", novas)
    assert c.atualizar() == {"novas": 700, "erros": {"A0.NAS": "sem resposta"}}
    r = c.relatorio()
    json.dumps(r, allow_nan=False)
    assert r["dias"] == 100 and r["fechadas"] and r["capital"] != 10_000 and all(v == ["A0.NAS"] for v in r["dias_em_falta"].values()) and len(r["dias_em_falta"]) == 100
    assert main(["--pasta", str(tmp_path), "carteira"]) == 0 and "operações fechadas" in capsys.readouterr().out


def test_o_mt5_da_so_o_que_falta_e_fica_como_estava(monkeypatch):
    from contextlib import nullcontext
    from types import SimpleNamespace

    from cerebro import mt5

    visiveis, tudo = {"A1.NAS"}, {b.symbol: b for b in (acao(0), acao(1))}

    class Falso:
        ligado = True
        TIMEFRAME_D1 = 1

        def symbol_info(self, s):
            return SimpleNamespace(visible=s in visiveis, time=int(tudo[s].ts[610]) + 60) if s in tudo and self.ligado else None

        def terminal_info(self):
            return self.ligado or None

        def symbol_select(self, s, sim):
            (visiveis.add if sim else visiveis.discard)(s)
            return True

        def copy_rates_from_pos(self, s, periodo, de, quantas):
            b = tudo[s].head(611 - de)
            r = np.zeros(len(b), dtype=[("time", "i8"), *((k, "f8") for k in ("open", "high", "low", "close")), ("tick_volume", "i8")])
            r["time"], r["tick_volume"] = b.ts, 1
            for k in ("open", "high", "low", "close"):
                r[k] = getattr(b, k)
            return r[-quantas:]

    falso = Falso()
    monkeypatch.setattr(mt5, "ligado", lambda: nullcontext(falso))
    monkeypatch.setattr(mt5, "PAUSA", 0)
    ultimas = {"A0.NAS": int(tudo["A0.NAS"].ts[607]), "A1.NAS": int(tudo["A1.NAS"].ts[608]), "X.NAS": 0}
    novas, erros = mt5.barras_novas(ultimas, "1d")
    assert {k: len(b) for k, b in novas.items()} == {"A0.NAS": 2, "A1.NAS": 1} and set(erros) == {"X.NAS"} and visiveis == {"A1.NAS"}
    falso.ligado = False
    with pytest.raises(DataError, match="caiu a meio"):
        mt5.barras_novas(ultimas, "1d")
