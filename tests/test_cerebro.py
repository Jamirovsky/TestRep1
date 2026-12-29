import json
from types import SimpleNamespace

import numpy as np
import pytest

from cerebro import catalogo, motor as motor_modulo, mt5, pt
from cerebro.avisos import avisos
from cerebro.motor import Motor, estudo
from cerebro.oficina import Oficina, mercado_inventado
from cerebro.otimizar import otimizar
from cerebro.palco import Palco
from cerebro.traducoes import TRADUCOES
from tradebrain.backtest import Trade
from tradebrain.brain import CLASSICS
from tradebrain.data import DataError
from tradebrain.evaluate import neighbours
from tradebrain.luck import explore
from tradebrain.memory import Memory
from tradebrain.strategy import BLOCKS, SpecError, compares, spec_id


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


def test_as_sondas_da_otimizacao_tambem_contam(of, monkeypatch):
    mercado_inventado(of, barras=6000)
    monkeypatch.setattr("cerebro.otimizar.COMBINACOES", 3)
    r = otimizar(of.lab("demo-H1"), CLASSICS[2])
    assert {spec_id(s) for s in neighbours(CLASSICS[2])} <= {spec_id(s) for s, _ in r["tentadas"]} and r["testadas"] == len(r["tentadas"])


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


def info(**mais):
    return SimpleNamespace(**{"point": 0.01, "spread": 30, "trade_contract_size": 100, "swap_mode": 1, "swap_long": -40.0, "swap_short": 12.0, "digits": 2,
                              "currency_base": "XAU", "currency_profit": "USD", "currency_margin": "XAU", "trade_tick_value": 0.9, "trade_tick_size": 0.01} | mais)


def barras_mt5(preco, spread):
    r = np.zeros(3000, dtype=[("time", int), ("close", float), ("spread", int)])
    r["time"], r["close"], r["spread"] = np.arange(3000) * 3600, preco, spread
    return r


def test_spread_quando_as_barras_trazem_zeros():
    r = barras_mt5(1.0, 0)
    r["spread"][::25] = 17  # como no EURUSD da Capital Point: quase todas a 0 e umas poucas a 17
    par = info(point=1e-5, currency_base="EUR", currency_margin="EUR")
    assert mt5.custos(par, r, 0, [1.0] * 96)["spread_pontos"] == 1
    assert mt5.custos(par, r, 0, [None] * 96)["spread_pontos"] == 30  # sem ticks, o spread de agora
    assert mt5.custos(info(), barras_mt5(4000.0, 5), 0, [7.0] * 96)["spread_pontos"] == 7


def test_em_barras_diarias_conta_o_preco_de_agora():
    r = barras_mt5(200.0, 14)
    r["time"] *= 24
    r["close"][:-300], r["spread"][:-300] = 20.0, 400
    assert mt5.custos(info(), r, 0)["fill_bps"] == pytest.approx(14 * 0.01 * 0.6 / 200 * 1e4)


def test_espera_pelas_barras_que_o_terminal_ainda_nao_descarregou(monkeypatch):
    monkeypatch.setattr(mt5.time, "sleep", lambda s: None)
    pedidos = []

    def barras(simbolo, periodo, de, quantas):
        pedidos.append(de)
        r = barras_mt5(1.0, 0)
        return (r[:-40] if len(pedidos) < 3 else r)[-quantas:]

    falso = SimpleNamespace(TIMEFRAME_H1=1, copy_rates_from_pos=barras, symbol_info=lambda s: info(visible=True, time=2999 * 3600 + 5))
    r = mt5._barras(falso, "XAUUSD", "1h", 100)
    assert len(pedidos) == 3 and len(r) == 100 and r["time"][-1] == 2998 * 3600  # sem a barra por fechar
    falso.symbol_info = lambda s: info(visible=True, time=4000 * 3600)  # nunca chega: fica com o que há
    assert len(mt5._barras(falso, "XAUUSD", "1h", 100)) == 100 and len(pedidos) == 9


def test_o_spread_e_medido_por_quarto_de_hora(monkeypatch):
    monkeypatch.setattr(mt5, "PAUSA", 0)
    def ticks(simbolo, t, quantos, tipo):
        largo = 45e-5 if t // 3600 % 24 == 1 else 2e-5
        if t // 3600 % 24 == 5:
            t += 3600  # mercado parado: o MT5 devolve o tick seguinte, que não conta
        return np.array([(t, 1.0, 1.0 + largo), (t, 0.0, 1.0)], dtype=[("time", int), ("bid", float), ("ask", float)])
    falso = SimpleNamespace(COPY_TICKS_INFO=1, copy_ticks_from=ticks, symbol_info=lambda s: info(point=1e-5))
    dia = mt5._spread_dos_ticks(falso, "GBPUSD", barras_mt5(1.0, 0))
    assert dia[4:8] == pytest.approx([45] * 4) and dia[0] == pytest.approx(2) and dia[20:24] == [None] * 4
    falso.copy_ticks_from = lambda s, t, *a: np.array([(t, 1.0, 1.00049), (t + 9, 1.0, 1.00001), (t + 20, 1.0, 1.00001)], dtype=[("time", int), ("bid", float), ("ask", float)])
    assert mt5._spread_dos_ticks(falso, "EURUSD", barras_mt5(1.0, 0))[4] == pytest.approx(49)  # o primeiro tick é o que se paga
    c = mt5.custos(info(point=1e-5), barras_mt5(1.0, 0), 0.1, dia)
    fechado = mt5.custos(info(point=1e-5), barras_mt5(1.0, 0), 0.1, [None] * 4 + dia[4:])
    assert fechado["spread_day"][:4] == [c["spread_day"][4]] * 4  # à meia-noite não há preços: paga-se o spread da abertura
    assert c["pior_hora"] == "01:00" and c["spread_day"][4] == pytest.approx(4.5) and c["spread_day"][20] == pytest.approx(0.2)
    assert c["other_bps"] == pytest.approx(0.02 + 0.1) and c["fill_bps"] == pytest.approx(0.12 + 0.1)


def test_entrar_na_mudanca_do_dia_paga_o_spread_dessa_hora(of):
    mercado_inventado(of, barras=6000)
    lab, plano = of.lab("demo-H1"), [2.0] * 96
    spec = CLASSICS[2] | {"entry": [{"block": "sma_side", "params": {"n": 20}}, {"block": "session", "params": {"start": 0, "hours": 1}}], "exit": [], "max_hold": 5}
    corre = lambda dia: type(lab)(lab.full, lab.holdout_start, 5, 0.0, {"DEMO1": {"fill_bps": 1.0, "other_bps": 0.0, "spread_day": dia}}).develop(spec).results["DEMO1"]
    normal, a_uma, ao_meio_dia = corre(plano), corre(plano[:4] + [90.0] * 4 + plano[8:]), corre(plano[:48] + [90.0] * 4 + plano[52:])
    assert {int(lab.dev[0].ts[t.entry]) // 3600 % 24 for t in normal.trades} == {1}
    assert a_uma.equity[-1] < 0.9 * normal.equity[-1] and ao_meio_dia.equity[-1] == pytest.approx(normal.equity[-1], rel=0.05)


@pytest.mark.parametrize("modo, mais, preco, swap, anual", [
    (2, {"trade_contract_size": 1, "currency_base": "USD", "currency_margin": "USD"}, 7000.0, -2.036, 2.036 * 365 / 7000),  # índice
    (2, {"trade_contract_size": 100_000, "currency_base": "EUR", "currency_margin": "EUR"}, 1.1, -10.0, 10 * 365 / 100_000),  # par de moedas
    (3, {"trade_contract_size": 1, "currency_base": "USD", "currency_margin": "USD"}, 45_000.0, -12.0, 12 * 365 / 45_000),
    (4, {"trade_contract_size": 100_000, "currency_base": "USD", "currency_margin": "USD", "trade_tick_value": 0.6, "trade_tick_size": 0.001},
     150.0, -9.0, 9 * 365 / 90_000),  # USDJPY numa conta em EUR: um lote vale 90 000 EUR
])
def test_swap_em_cada_moeda(modo, mais, preco, swap, anual):
    c = mt5.custos(info(swap_mode=modo, swap_long=swap, **mais), barras_mt5(preco, 5))
    assert c["long_annual"] == pytest.approx(anual, abs=1e-5)


def test_o_mercado_paga_o_que_a_corretora_cobra(of):
    c = mt5.custos(info(), barras_mt5(2000.0, 20), 0.5)
    assert c["fill_bps"] == pytest.approx(20 * 0.01 * 0.6 / 2000 * 1e4 + 0.5)
    assert c["long_annual"] == pytest.approx(0.4 / 2000 * 365, abs=1e-5) and c["short_annual"] == 0  # swap a favor não conta
    mercado_inventado(of, barras=6000)
    lab = of.lab("demo-H1")
    caro = type(lab)(lab.full, lab.holdout_start, 5, 0.0, {"DEMO1": {"fill_bps": 50.0, "long_annual": 0.2, "short_annual": 0.2}})
    barato, dele = lab.develop(CLASSICS[2]), caro.develop(CLASSICS[2])
    assert dele.results["DEMO1"].equity[-1] < barato.results["DEMO1"].equity[-1]
    assert dele.results["DEMO2"].equity[-1] == barato.results["DEMO2"].equity[-1]


def test_so_ha_ea_de_quem_passou_no_exame(of):
    mercado_inventado(of, barras=6000, vantagem=0.9)
    sid, motor = of.add_strategy("demo-H1", CLASSICS[2])["id"], Motor(of, Palco())
    assert motor.montar("demo-H1", sid)["matriz"]["melhor"] and not (of.home / "eas").exists()
    assert of.ficha(sid, "demo-H1")["ea"] is None and motor._montar(of.memory.universes()) is None


def test_custos_novos_corrigem_notas_e_exames(of):
    mercado_inventado(of, barras=8000, vantagem=0.9)
    m, nome = Motor(of, Palco()), "demo-H1"
    while not of.memory.looks(nome):
        m.passo()
    vista = of.memory.opened(nome)[0]["id"]
    antes, ideias, looks = of.memory.strategy(vista, nome), of.memory.ideas(nome), of.memory.looks(nome)
    igual = of.reavaliar(nome)
    assert igual["melhor"] == pytest.approx(antes["score"], abs=0.5) and of.memory.strategy(vista, nome)["score"] == pytest.approx(antes["score"])
    caro = {s: {"fill_bps": 60.0, "long_annual": 0.0, "short_annual": 0.0} for s in of.universe(nome)["symbols"]}
    r = of.reavaliar(nome, caro)
    depois = of.memory.strategy(vista, nome)
    assert depois["score"] < antes["score"] and depois["status"] == "failed" and depois["holdout"]["cagr"] < antes["holdout"]["cagr"]
    assert (of.memory.ideas(nome), of.memory.looks(nome)) == (ideias, looks) and r["sorte"] is not None


def test_avisos_dizem_porque_desconfiar():
    def pista(ganhos, hora, retornos):
        ops = [Trade(1, i, i + 1, 1.0, 1.0, 1.0, g, "time") for i, g in enumerate(ganhos)]
        ts = 86400 * np.arange(500) + hora * 3600
        falta = np.delete(np.arange(500), [40, 90, 300])  # o segundo par tem barras em falta, como nos preços reais
        return SimpleNamespace(results={"A": SimpleNamespace(trades=ops)}, stamps={"A": ts, "B": ts[falta]},
                               by_symbol={"A": (None, retornos["A"]), "B": (None, retornos["B"][falta])})
    ruido = np.random.default_rng(1).normal(size=(2, 500))
    mau = pista([0.1] * 5 + [-0.01] * 30, 1, {"A": ruido[0], "B": ruido[0] + 0.1 * ruido[1]})
    dia = [1.0] * 4 + [50.0] * 4 + [1.0] * 88
    rotulos = {a["rotulo"] for a in avisos({"stop": None}, mau, {"A": {"spread_day": dia}}, 3600)}
    assert rotulos == {"Não tem stop", "Lucro concentrado", "Presa a umas horas", "Entra com o spread aberto", "A perder ultimamente", "Pares quase iguais"}
    bom = pista([0.02, -0.01] * 20, 12, {"A": ruido[0], "B": ruido[1]})
    assert avisos({"stop": {"kind": "fixed", "atr": 2}}, bom, {}, 14400) == []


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


def test_aqui_nunca_se_comparam_simbolos(of, monkeypatch):
    """Cada estratégia acaba num EA, que negoceia um símbolo e não vê os outros. A sorte joga com as mesmas regras."""
    u = mercado_inventado(of, barras=3000)
    of.memory.set("taste", {"favour": ["relative"]})
    of.brain("demo-H1", 1).research(generations=2, batch=40, exams=0)
    assert of.memory.ideas("demo-H1") == 80 and not any(compares(s) for s in of.memory.specs("demo-H1").values())
    pedidos = []
    monkeypatch.setattr("tradebrain.luck.explore", lambda *a: pedidos.append(a) or (a[2], a[3], 0.1))
    of.luck("demo-H1").catch_up(40)
    explore(*pedidos[0])
    copia = Memory(of.home / "luck" / "demo-H1-0.db")
    assert copia.ideas("demo-H1") == 40 and not any(compares(s) for s in copia.specs("demo-H1").values())
    copia.close()
    comparar = next(s for s in CLASSICS if compares(s))
    with pytest.raises(SpecError, match="um símbolo sozinho"):
        of.add_strategy(u["name"], comparar)
    assert "relative" not in {b["familia"] for b in pt.vocabulario()} and len(pt.vocabulario()) == len(BLOCKS) - 3


def test_tudo_tem_nome_em_portugues():
    assert {b.family for b in BLOCKS.values()} == set(pt.FAMILIAS)
    for spec in CLASSICS:
        assert all(x["texto"] for x in pt.descrever(spec)) and pt.nome(spec)


def test_o_palco_recomeca_quando_o_programa_reinicia():
    p = Palco()
    for i in range(5):
        p.emitir("x", i=i)
    assert [e["i"] for e in p.desde(3)["novos"]] == [3, 4] and len(p.desde(99)["novos"]) == 5


def test_um_minimo_a_zero_nao_deita_fora_o_historico():
    r = np.array([(k * 3600, 100.0, 101.0, 99.0, 100.5, 7) for k in range(5)], dtype=[("time", int), *((c, float) for c in ("open", "high", "low", "close")), ("tick_volume", int)])
    r["low"][2] = r["close"][3] = 0  # um mínimo errado repara-se; sem fecho, a barra sai
    b = mt5.para_barras("BTCUSD", r)
    assert len(b) == 4 and b.low.tolist() == [99, 99, 100, 99] and b.ts.tolist() == [0, 3600, 7200, 14400]
