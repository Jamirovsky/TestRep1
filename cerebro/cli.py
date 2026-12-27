"""Linha de comandos: cerebro <comando>."""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

from tradebrain.data import DataError, iso
from tradebrain.evaluate import WARMUP

from . import mt5
from .carteira import Carteira
from .motor import Motor
from .oficina import Oficina, mercado_inventado
from .palco import Palco


def cmd_abrir(a):
    from .servidor import servir
    servir(Path(a.pasta).resolve(), a.porta, not a.sem_navegador)


def cmd_demo(a):
    of = Oficina(a.pasta)
    if not of.memory.universes():
        mercado_inventado(of, "demo-H1", "1h")
        mercado_inventado(of, "demo-H4", "4h", 12, barras=8000)
    of.memory.set("autopilot", True)
    of.memory.close()
    print("Mercados inventados, só para veres a plataforma a trabalhar.")
    cmd_abrir(a)


def cmd_correr(a):
    of, passos = Oficina(a.pasta), 0
    motor = Motor(of, Palco())
    while a.passos is None or passos < a.passos:
        acao = motor.passo()
        passos += 1
        feito = of.memory.activity(1)
        print(f"[{acao.tipo}{' ' + acao.mercado if acao.mercado else ''}] {acao.porque}\n    {feito[0]['outcome'] if feito and acao.tipo != 'descansar' else ''}", flush=True)
        if acao.tipo == "descansar":
            break


def cmd_mt5_preparar(a):
    destino = mt5.preparar(a.origem, a.destino)
    of = Oficina(a.pasta)
    of.memory.set("mt5", {**(of.memory.setting("mt5") or {}), "pasta": str(destino), "so_ler": False})
    print(f"Criei {destino}, só para o cérebro. As contas e senhas não foram copiadas.\n"
          f"Abre-o uma vez com:  \"{destino / 'terminal64.exe'}\" /portable\ne entra na tua conta DEMO da Capital Point, com a opção de guardar a senha.")


def cmd_mt5_usar(a):
    destino = mt5.verificar(a.destino)
    of = Oficina(a.pasta)
    of.memory.set("mt5", {**(of.memory.setting("mt5") or {}), "pasta": str(destino), "so_ler": False})
    print(f"O cérebro passa a usar {destino}.")


def cmd_mt5_ler(a):
    pasta = mt5.existe(a.pasta_mt5)
    of = Oficina(a.pasta)
    of.memory.set("mt5", {**(of.memory.setting("mt5") or {}), "pasta": str(pasta), "so_ler": True})
    print(f"O cérebro passa a ler os preços de {pasta}, enquanto estiver aberto. Não o abre, não o fecha e não corre lá testes.")


def cmd_mt5_estado(a):
    Oficina(a.pasta)
    print(mt5.estado()["texto"])


def cmd_catalogo(a):
    of = Oficina(a.pasta)
    shutil.copyfile(a.ficheiro, of.caminho_catalogo())
    entradas = of.catalogo()
    print(f"{len(entradas)} estratégias no catálogo; {sum(e['spec'] is not None for e in entradas)} o cérebro consegue testar.")


def cmd_reavaliar(a):
    of = Oficina(a.pasta)
    if of.memory.setting("autopilot"):
        raise DataError("pausa primeiro o motor e fecha a plataforma")
    for nome in a.mercados:
        u, custos = of.universe(nome), None
        if u["source"] == "mt5":
            custos = mt5.custos_de(u["symbols"], u["interval"], (of.memory.setting("mt5") or {}).get("comissao_bps", 0.0))
        r = of.reavaliar(nome, custos, lambda fase, i, n: print(f"\r{nome}: {fase} {i} de {n}      ", end="", flush=True))
        num = lambda x: "sem medir" if x is None else f"{x:.2f}"
        print(f"\r{nome}: {r['ideias']} ideias; melhor {num(r['melhor'])}, sorte {num(r['sorte'])}")
        for sid, antes, c in r["exames"]:
            print(f"    {sid[:4]}: {antes} -> {c['status']}, confiança {c['confidence']:.0%}")


def cmd_carteira(a):
    c = Carteira(Oficina(a.pasta).home)
    if a.membros:
        c.abrir(json.loads(a.membros.read_text(encoding="utf-8")))
    r = c.relatorio()
    print(f"{r['nome']}, desde {r['desde']}: {r['resultado']:+.2%}, {len(r['fechadas'])} operações fechadas, {len(r['abertas'])} abertas e {len(r['ordens'])} ordens para a próxima sessão")


def cmd_ticks(a):
    from .ticks import comparar, do_mt5
    of = Oficina(a.pasta)
    c = of.memory.strategy(a.estrategia, a.mercado)
    if c is None:
        raise KeyError("essa estratégia ainda não foi testada nesse mercado")
    lab = of.lab(a.mercado)
    abertos = bool(c["holdout"]) or a.ja_vistos
    for b in lab.full if abertos else lab.dev:
        if a.simbolo and b.symbol != a.simbolo:
            continue
        desde = int(b.ts[-1]) - int(a.meses * 30.44 * 86400)
        with mt5.ligado() as ligacao:
            r = comparar(lab.run(c["spec"], b, WARMUP).trades, b, bool(c["spec"]["stop"]) and c["spec"]["stop"]["kind"] == "trail", do_mt5(ligacao, b.symbol), desde,
                         lambda i, n: print(f"\r{b.symbol}: {i} de {n}      ", end="", flush=True))
        num = lambda x: "sem perdas" if x is None else f"{x:.2f}"
        print(f"\r{b.symbol}: {r['operacoes']} operações de {iso(r['de'])} a {iso(r['ate'])}, {r['sem_ticks']} sem ticks\n"
              f"    fator de lucro {num(r['pf_barras'])} com barras e {num(r['pf_ticks'])} com ticks reais\n"
              f"    por operação {r['media_barras_bps']:+.2f} e {r['media_ticks_bps']:+.2f} pontos base; {r['saidas_diferentes']} saídas por outro motivo")


def main(argv=None) -> int:
    topo = argparse.ArgumentParser(prog="cerebro", description="Cérebro de trading: propõe, monta, testa e otimiza estratégias. Não envia ordens.")
    topo.add_argument("--pasta", default="cerebro-dados", help="onde guarda a memória e os preços (por omissão ./cerebro-dados)")
    sub = topo.add_subparsers(dest="comando", required=True, metavar="comando")

    def junta(a_que, nome, fn, ajuda):
        p = a_que.add_parser(nome, help=ajuda, description=ajuda)
        p.set_defaults(fn=fn)
        return p

    for nome, fn, ajuda in (("abrir", cmd_abrir, "abre a plataforma no navegador"), ("demo", cmd_demo, "abre a plataforma com mercados inventados")):
        p = junta(sub, nome, fn, ajuda)
        p.add_argument("--porta", type=int, default=8770)
        p.add_argument("--sem-navegador", action="store_true")
    junta(sub, "correr", cmd_correr, "corre o motor sem interface").add_argument("--passos", type=int)
    junta(sub, "catalogo", cmd_catalogo, "traz a base de estratégias (JSON)").add_argument("ficheiro", type=Path)
    junta(sub, "reavaliar", cmd_reavaliar, "mede outra vez os custos de um mercado e volta a pontuar tudo o que lá se testou").add_argument("mercados", nargs="+")
    p = junta(sub, "carteira", cmd_carteira, "mostra a conta fictícia das ações do Nasdaq 100, ou abre-a")
    p.add_argument("--abrir", dest="membros", type=Path, metavar="DATAS", help="começa a conta agora, com este JSON de ação para [[entrada, saída], ...] no índice, em segundos")
    p = junta(sub, "ticks", cmd_ticks, "refaz as operações de uma estratégia com os ticks reais do MT5 aberto, só a ler")
    p.add_argument("mercado")
    p.add_argument("estrategia")
    p.add_argument("--simbolo")
    p.add_argument("--meses", type=float, default=6, help="até onde recuar; cada mês obriga o MT5 a descarregar mais ticks (por omissão 6)")
    p.add_argument("--ja-vistos", action="store_true", help="inclui os dados selados; só para estratégias cujos dados selados já foram vistos")
    m = sub.add_parser("mt5", help="o MT5 do cérebro").add_subparsers(dest="mt5", required=True, metavar="ação")
    p = junta(m, "preparar", cmd_mt5_preparar, "cria uma cópia do MT5 só para o cérebro")
    p.add_argument("origem", type=Path, help="uma instalação do MT5 da corretora; só é lida")
    p.add_argument("destino", type=Path)
    junta(m, "usar", cmd_mt5_usar, "usa um MT5 já preparado").add_argument("destino", type=Path)
    p = junta(m, "ler", cmd_mt5_ler, "lê os preços de um MT5 teu que já esteja aberto, sem mexer nele")
    p.add_argument("pasta_mt5", type=Path, metavar="pasta")
    junta(m, "estado", cmd_mt5_estado, "verifica a ligação")
    a = topo.parse_args(argv)
    try:
        a.fn(a)
    except (DataError, KeyError, OSError) as erro:
        print(f"Não deu: {erro.args[0] if erro.args else erro}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nParado. Tudo está guardado.")
    return 0
