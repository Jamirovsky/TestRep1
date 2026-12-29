"""A API por onde a página fala com o cérebro."""
import http.client
import json
import re
import threading
import time
from pathlib import Path

import pytest

import cerebro
from cerebro import motor as motor_modulo
from cerebro.oficina import Oficina, mercado_inventado
from cerebro.servidor import criar, servir
from tradebrain.brain import CLASSICS
from tradebrain.strategy import normalize, spec_id


@pytest.fixture
def pedir(tmp_path, monkeypatch):
    for nome, valor in (("MIN_IDEIAS", 60), ("MAX_IDEIAS", 60), ("PASSO", 40)):
        monkeypatch.setattr(motor_modulo, nome, valor)
    of = Oficina(tmp_path)
    mercado_inventado(of, barras=6000)
    of.caminho_catalogo().write_text(json.dumps([{"id": "A", "nome": "<b>x</b>", "origem": "existente", "spec": CLASSICS[2]}]))
    of.memory.close()
    app = criar(tmp_path, 0)
    threading.Thread(target=app.serve_forever, daemon=True).start()

    def pedido(metodo, caminho, corpo=None, espera=200, **cabecalhos):
        ligacao = http.client.HTTPConnection("127.0.0.1", app.server_address[1], timeout=30)
        ligacao.request(metodo, caminho, None if corpo is None else json.dumps(corpo), {"Content-Type": "application/json", **cabecalhos})
        r = ligacao.getresponse()
        bruto = r.read().decode()
        ligacao.close()
        assert r.status == espera, bruto[:300]
        return json.loads(bruto) if r.getheader("Content-Type") == "application/json" else bruto

    pedido.pasta = tmp_path
    yield pedido
    app.shutdown()
    app.server_close()


def acabar(pedir, segundos=30):
    limite = time.time() + segundos
    while (p := pedir("GET", "/api/vivo")["pedido"])["active"] and time.time() < limite:
        time.sleep(0.05)
    assert not p["active"] and not p["error"], p
    return p


def test_a_pagina_so_chama_rotas_que_existem(pedir):
    pagina = pedir("GET", "/")
    assert "<!doctype html>" in pagina and "https://" not in re.sub(r'http://www\.w3\.org/\S+|https:\\/\\/', "", pagina)
    for caminho in ("resumo", "mercados", "vocabulario", "estrategias", "catalogo", "contas", "carteira", "mt5", "vivo?desde=0"):
        pedir("GET", f"/api/{caminho}")


def test_montar_experimentar_guardar_otimizar_e_escolher(pedir):
    spec = normalize(CLASSICS[2])
    ensaio = pedir("POST", "/api/experimentar", {"mercado": "demo-H1", "spec": spec})
    assert ensaio["regras"] and len(ensaio["por_simbolo"]) == 4
    assert pedir("GET", "/api/estrategias") == []  # experimentar não guarda
    cartao = pedir("POST", "/api/estrategias", {"mercado": "demo-H1", "spec": spec})
    assert cartao["id"] == spec_id(spec) and cartao["estado"] == "idea"
    morada = f"/api/estrategias/{cartao['id']}"
    for o_que in ("otimizar", "montar"):
        pedir("POST", f"{morada}/{o_que}", {"mercado": "demo-H1"})
        acabar(pedir)
    ficha = pedir("GET", f"{morada}?mercado=demo-H1")
    assert ficha["otimizacao"]["testadas"] and ficha["matriz"]["celulas"] and ficha["curva_selada"] is None
    if ficha["ea"]:
        assert "OnTick" in pedir("GET", f"/eas/{ficha['ea']}")
    assert pedir("GET", f"{morada}/grafico?mercado=demo-H1&simbolo=DEMO2")["velas"]
    assert pedir("GET", "/api/catalogo")["estrategias"][0]["testes"]
    assert pedir("POST", "/api/sugerir", {"mercado": "demo-H1"})["spec"]["entry"]


def test_o_motor_liga_trabalha_a_vista_e_para(pedir):
    pedir("POST", "/api/motor", {"ligado": True})
    limite, visto, n = time.time() + 30, [], 0
    while time.time() < limite and not any(e["tipo"] == "ideia" for e in visto):
        d = pedir("GET", f"/api/vivo?desde={n}")
        visto, n = visto + d["novos"], d["n"]
        time.sleep(0.05)
    ideia = next(e for e in visto if e["tipo"] == "ideia")
    assert ideia["regras"] and ideia["mercado"] == "demo-H1"
    pedir("POST", "/api/motor", {"ligado": False})
    while time.time() < limite and pedir("GET", "/api/vivo")["agora"]["etapa"] != "parado":
        time.sleep(0.1)
    assert pedir("GET", "/api/vivo")["agora"]["etapa"] == "parado"


def test_pedidos_errados_sao_recusados(pedir):
    pedir("POST", "/api/mt5", {"pasta": "/tmp"}, 400)  # só a pasta que o cérebro preparou
    pedir("POST", "/api/mt5", {"comissao_bps": -1}, 400)
    pedir("POST", "/api/mercados", {"simbolos": ["EURUSD; rm"], "intervalo": "1h"}, 400)
    pedir("POST", "/api/mercados", {"grupo": "forex", "intervalo": "1m"}, 400)
    pedir("POST", "/api/motor", {"permitido": {"negociar": True}}, 400)
    pedir("GET", "/eas/nada.mq5", espera=404)
    pedir("GET", "/eas/../brain.db", espera=404)
    pedir("POST", "/api/motor", {"ligado": True}, 403, Origin="https://exemplo.pt")


def test_nada_no_cerebro_envia_ordens():
    for f in Path(cerebro.__file__).parent.glob("*.py"):
        if f.name != "mql5.py":  # o EA negoceia, mas só em demo e só se o Jorge o puser num gráfico
            assert "order_send" not in f.read_text(encoding="utf-8"), f


def test_um_segundo_cerebro_nao_abre_na_mesma_porta(tmp_path, capsys):
    app = criar(tmp_path / "a", 0)
    try:
        servir(tmp_path / "b", app.server_address[1], abrir=False)
        assert "já está ocupada" in capsys.readouterr().out and not (tmp_path / "b").exists()
    finally:
        app.server_close()
