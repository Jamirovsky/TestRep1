import json

import numpy as np
import pytest

from cerebro import catalogo, motor as motor_modulo, mt5, pt
from cerebro.motor import Motor, estudo
from cerebro.oficina import Oficina, mercado_inventado
from cerebro.otimizar import otimizar
from cerebro.palco import Palco
from cerebro.traducoes import TRADUCOES
from tradebrain.brain import CLASSICS
from tradebrain.data import DataError
from tradebrain.evaluate import neighbours
from tradebrain.strategy import BLOCKS, spec_id


@pytest.fixture
def of(tmp_path, monkeypatch):
    monkeypatch.setattr(motor_modulo, "MIN_IDEIAS", 60)
    monkeypatch.setattr(motor_modulo, "MAX_IDEIAS", 80)
    monkeypatch.setattr(motor_modulo, "PASSO", 40)
    oficina = Oficina(tmp_path)
    yield oficina
    oficina.memory.close()


def test_uma_vida_inteira(of):
    """Inventa, mede a sorte, otimiza, examina, escolhe par e timeframe, escreve o EA e descansa."""
    mercado_inventado(of, barras=8000, vantagem=0.9)
    mercado_inventado(of, "demo-H4", "4h", 12, barras=8000, vantagem=0.9)
    palco = Palco()
    m, tipos = Motor(of, palco), []
    for _ in range(80):
        tipos.append(m.passo().tipo)
        if tipos[-1] == "descansar":
            break
    assert tipos[-1] == "descansar" and {"inventar", "sorte", "otimizar", "exame", "seguir", "montar"} <= set(tipos)
    assert tipos.index("otimizar") < tipos.index("exame") < tipos.index("montar")
    vistos = {e["tipo"] for e in palco.desde(0, 5000)["novos"]}
    assert {"etapa", "ideia", "sorte", "combinacao", "otimizada", "exame", "matriz", "decisao"} <= vistos
    assert all(estudo(of, u).fase == "estudado" for u in of.memory.universes())
    # O EA e a ficha existem para a escolhida, e tudo serve para JSON sem NaN.
    cartoes = [of.cartao(c, True) for u in of.memory.universes() for c in of.memory.strategies(u["name"])]
    escolhida = next(c for c in cartoes if c["melhor"])
    assert list((of.home / "eas").glob("*.mq5"))
    ficha = of.ficha(escolhida["id"], escolhida["mercado"])
    json.dumps([ficha, of.grafico(escolhida["id"], escolhida["mercado"], None, None), palco.desde(0, 5000)], allow_nan=False)
    assert ficha["regras"] and ficha["matriz"]["melhor"]["operacoes"] >= 20


def test_a_ideia_por_examinar_nao_mostra_dados_selados(of):
    mercado_inventado(of, barras=6000)
    sid = of.add_strategy("demo-H1", CLASSICS[2])["id"]
    lab, g = of.lab("demo-H1"), of.grafico(spec_id(CLASSICS[2]), "demo-H1", "DEMO2", None)
    assert g["simbolo"] == "DEMO2" and g["t"][-1] < lab.holdout_start
    assert of.ficha(sid, "demo-H1")["curva_selada"] is None


def test_a_otimizacao_so_ve_desenvolvimento_e_conta_as_tentativas(of):
    mercado_inventado(of, barras=6000)
    lab = of.lab("demo-H1")
    r = otimizar(lab, CLASSICS[2])
    assert r["testadas"] == len(r["tentadas"]) > 10 and len(r["walk_forward"]["janelas"]) == 5
    assert {spec_id(s) for s in neighbours(CLASSICS[2])} <= {spec_id(s) for s, _ in r["tentadas"]}
    for b in lab.full:  # estragar os dados selados não pode mudar nada
        k = int(np.searchsorted(b.ts, lab.holdout_start))
        for campo in ("open", "high", "low", "close"):
            getattr(b, campo)[k:] *= 3
        b.cache.clear()
    outra = otimizar(lab, CLASSICS[2])
    assert outra["mapa"] == r["mapa"] and outra["monte_carlo"] == r["monte_carlo"]
    sid, antes = of.add_strategy("demo-H1", CLASSICS[2])["id"], of.memory.ideas("demo-H1")
    Motor(of, Palco()).otimizar("demo-H1", sid)
    assert of.memory.ideas("demo-H1") == antes + r["testadas"] - 1


def test_o_mercado_paga_o_que_a_corretora_cobra(of):
    class Info:
        point, spread, trade_contract_size, swap_mode, swap_long, swap_short, digits = 0.01, 30, 100, 1, -40.0, 12.0, 2
    r = np.zeros(3000, dtype=[("close", float), ("spread", int)])
    r["close"], r["spread"] = 2000.0, 20
    c = mt5.custos(Info, r, 0.5)
    assert c["fill_bps"] == pytest.approx(20 * 0.01 * 0.6 / 2000 * 1e4 + 0.5)
    assert c["long_annual"] == pytest.approx(0.4 / 2000 * 365, abs=1e-5) and c["short_annual"] == 0  # swap a favor não conta
    mercado_inventado(of, barras=6000)
    lab = of.lab("demo-H1")
    caro = type(lab)(lab.full, lab.holdout_start, 5, 0.0, {"DEMO1": {"fill_bps": 50.0, "long_annual": 0.2, "short_annual": 0.2}})
    barato, dele = lab.develop(CLASSICS[2]), caro.develop(CLASSICS[2])
    assert dele.results["DEMO1"].equity[-1] < barato.results["DEMO1"].equity[-1]
    assert dele.results["DEMO2"].equity[-1] == barato.results["DEMO2"].equity[-1]


def test_so_abre_o_mt5_do_cerebro(tmp_path):
    robos = tmp_path / "MT5-CP-Forward"
    (robos / "MQL5" / "Include" / "Trade").mkdir(parents=True)
    (robos / "Config").mkdir()
    for nome in ("terminal64.exe", "metatester64.exe", "MetaEditor64.exe", "Config/servers.dat", "Config/accounts.dat", "MQL5/Include/Trade/Trade.mqh"):
        (robos / nome).write_text("x")
    with pytest.raises(DataError, match="não é o MT5 do cérebro"):
        mt5.verificar(robos)
    meu = mt5.preparar(robos, tmp_path / "MT5-Cerebro")
    assert mt5.verificar(meu) == meu and (meu / "MQL5/Include/Trade/Trade.mqh").exists() and (meu / "Config/servers.dat").exists()
    assert not (meu / "Config/accounts.dat").exists() and not (robos / mt5.MARCA).exists()
    with pytest.raises(DataError, match="não está vazia"):
        mt5.preparar(robos, meu)


def test_um_mt5_do_dono_so_e_lido_e_so_se_estiver_aberto(tmp_path, monkeypatch):
    (tmp_path / "terminal64.exe").write_text("x")
    chamadas = []

    class Falso:
        ACCOUNT_TRADE_MODE_REAL = 2
        initialize = staticmethod(lambda **k: chamadas.append(k) or True)
        shutdown = staticmethod(lambda: None)
        account_info = staticmethod(lambda: type("Conta", (), {"trade_mode": 0, "company": "c", "server": "s", "currency": "EUR"}))

    monkeypatch.setattr(mt5, "_modulo", lambda: Falso)
    monkeypatch.setattr(mt5, "_abertos", lambda: [])
    mt5.usar(tmp_path, True)
    try:
        assert "fechado" in mt5.estado()["texto"] and not chamadas  # não o abre
        with pytest.raises(DataError, match="só para ler"):
            mt5.testar(CLASSICS[2], "EURUSD", "1h", 0, 86400, 6000)
        monkeypatch.setattr(mt5, "_abertos", lambda: [(7, str((tmp_path / "terminal64.exe").resolve()))])
        assert mt5.estado()["ligado"] and "portable" not in chamadas[0]
        mt5.usar(tmp_path)
        assert "não é o MT5 do cérebro" in mt5.estado()["texto"] and len(chamadas) == 1
    finally:
        mt5.usar(None)


def test_o_modulo_do_mt5_nao_envia_ordens():
    fonte = open(mt5.__file__, encoding="utf-8").read()
    assert "order_send" not in fonte and "order_check" not in fonte
    assert "AllowLiveTrading=0" in mt5.configuracao("x", "EURUSD", "1h", 0, 86400, 1000, "USD")


def test_nomes_da_corretora_e_resultado_do_testador(tmp_path):
    assert mt5.encontrar(["EURUSD", "XAUUSD", "US30"], ["EURUSD.r", "EURUSD.raw2", "XAUUSD", "XAUUSD.r"]) == {"EURUSD": "EURUSD.r", "XAUUSD": "XAUUSD"}
    csv = tmp_path / "r.csv"
    csv.write_text("#;lucro;5;fator;1.2;operacoes;1;queda_pct;2;sharpe;0.4;deposito;1000\n1000;0;0;0.1;1.1;-1\n9000;1;1;0.1;1.2;6\n")
    r = mt5.ler_resultado(csv)
    assert r["curva"] == [[9000, 1006.0]] and mt5.comparar(r, [1000, 5000], 3600) == {"nossas": 2, "mt5": 1, "iguais": 1, "parte": 0.5}


def test_as_traducoes_da_base_comum_sao_estrategias_validas(tmp_path):
    ficheiro = tmp_path / "c.json"
    ficheiro.write_text(json.dumps([{"id": k, "nome": k} for k in TRADUCOES] + [{"id": "X", "nome": "sem tradução"}]))
    lidas = catalogo.ler(ficheiro)
    assert all(e["spec"] and e["traducao"] and not e["erro"] for e in lidas[:-1]) and lidas[-1]["spec"] is None
    assert len(catalogo.sementes(lidas)) == len(TRADUCOES)


def test_catalogo_aguenta_entradas_estragadas(of):
    boa = {"id": "A", "nome": "Canal", "origem": "pesquisa", "spec": CLASSICS[2], "mercados": "XAUUSD", "extra": 1}
    of.caminho_catalogo().write_text(json.dumps({"estrategias": [boa, boa, {"nome": "sem id"}, 7, {"id": "B", "nome": "Má", "spec": {"mode": "x"}}]}))
    entradas = of.catalogo()
    assert [e["id"] for e in entradas] == ["A", "B"] and entradas[0]["mercados"] == ["XAUUSD"] and entradas[1]["erro"]
    mercado_inventado(of, barras=6000)
    assert spec_id(CLASSICS[2]) in {spec_id(s) for s in of.brain("demo-H1").seeds}


def test_tudo_tem_nome_em_portugues():
    assert set(pt.BLOCOS) == set(BLOCKS) and {b.family for b in BLOCKS.values()} == set(pt.FAMILIAS)
    for spec in CLASSICS:
        assert all(x["texto"] for x in pt.descrever(spec)) and pt.nome(spec)


def test_o_palco_recomeca_quando_o_programa_reinicia():
    p = Palco()
    for i in range(5):
        p.emitir("x", i=i)
    assert [e["i"] for e in p.desde(3)["novos"]] == [3, 4] and len(p.desde(99)["novos"]) == 5
