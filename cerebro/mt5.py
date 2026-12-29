"""Ligação ao MetaTrader 5: preços, custos reais da corretora e testes no testador.

Regra de segurança: o cérebro só abre uma instalação do MT5 que seja dele. Essa pasta é criada por
`cerebro mt5 preparar` e leva um ficheiro de marca. A única exceção é um terminal que o dono autorize com
`cerebro mt5 ler`: desse só lê preços, e só enquanto estiver aberto. Nunca o abre, fecha nem usa para testes.
Este módulo não envia ordens.
"""

from __future__ import annotations

import csv
import json
import os
import platform
import shutil
import subprocess
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from tradebrain import data
from tradebrain.data import Bars, DataError

from .leitor import Leitor
from .mql5 import PERIODOS, ficheiro, gerar

MARCA = "cerebro.txt"
BARRAS = {"15m": 80_000, "30m": 60_000, "1h": 40_000, "4h": 20_000, "1d": 6_000}
PASSO = {"15m": 900, "30m": 1800, "1h": 3600, "4h": 14400, "1d": 86400}
EXECUTAVEIS = ("terminal64.exe", "metatester64.exe", "MetaEditor64.exe")
DERRAPAGEM = 0.1  # parte do spread somada a cada execução
SWAP_DESCONHECIDO = 0.03
PAUSA = 0.25  # segundos entre dias de ticks
_trinco = threading.RLock()  # um pedido de cada vez ao terminal
_pasta: Path | None = None
_so_ler = False  # o terminal é do dono e pode ter robôs: só preços


# ---------------------------------------------------------------- a instalação própria


def existe(pasta: str | Path) -> Path:
    pasta = Path(pasta)
    if not (pasta / "terminal64.exe").exists():
        raise DataError(f"não há nenhum terminal64.exe em {pasta}")
    return pasta


def verificar(pasta: str | Path) -> Path:
    pasta = existe(pasta)
    if not (pasta / MARCA).exists():
        raise DataError(f"{pasta} não é o MT5 do cérebro. Cria um com `cerebro mt5 preparar`, para não mexer nos teus robôs")
    return pasta


def preparar(origem: str | Path, destino: str | Path) -> Path:
    """Copia o programa (sem contas, senhas, robôs nem histórico) para uma pasta só do cérebro."""
    origem, destino = Path(origem), Path(destino)
    if not (origem / "terminal64.exe").exists():
        raise DataError(f"não há nenhum terminal64.exe em {origem}")
    if destino.exists() and any(destino.iterdir()):
        raise DataError(f"{destino} já existe e não está vazia")
    destino.mkdir(parents=True, exist_ok=True)
    for nome in EXECUTAVEIS:
        if (origem / nome).exists():
            shutil.copy2(origem / nome, destino / nome)
    if (origem / "MQL5" / "Include").exists():
        shutil.copytree(origem / "MQL5" / "Include", destino / "MQL5" / "Include")
    servidores = next((p for p in (origem / "Config" / "servers.dat", origem / "config" / "servers.dat") if p.exists()), None)
    if servidores:  # só a lista de servidores, para a corretora aparecer no início de sessão
        (destino / "Config").mkdir(exist_ok=True)
        shutil.copy2(servidores, destino / "Config" / "servers.dat")
    (destino / MARCA).write_text("Este MT5 pertence ao Cérebro. Não uses esta pasta para robôs teus.\n", encoding="utf-8")
    return destino


def usar(pasta: str | Path | None, so_ler: bool = False) -> None:
    """Diz de que instalação vêm os preços, e se é um terminal do dono, só para ler."""
    global _pasta, _so_ler
    _pasta, _so_ler = Path(pasta) if pasta else None, bool(so_ler)


def pasta_atual() -> Path:
    if _pasta is None:
        raise DataError("ainda não escolheste o MT5 do cérebro (Definições, ou `cerebro mt5 preparar`)")
    return existe(_pasta) if _so_ler else verificar(_pasta)


# ---------------------------------------------------------------- o processo do terminal


def _abertos() -> list[tuple[int, str]]:
    """(processo, caminho) de cada terminal MT5 aberto neste computador."""
    comando = "Get-CimInstance Win32_Process -Filter \"Name='terminal64.exe'\" | ForEach-Object { \"$($_.ProcessId)|$($_.ExecutablePath)\" }"
    try:
        saida = subprocess.run(["powershell", "-NoProfile", "-Command", comando], capture_output=True, text=True, timeout=60).stdout
    except subprocess.TimeoutExpired:
        raise DataError("o PC está tão ocupado que não consegui ver que terminais MT5 estão abertos; tento mais tarde") from None
    linhas = [x.strip().split("|", 1) for x in saida.splitlines() if "|" in x]
    return [(int(n), caminho) for n, caminho in linhas]


def _meu_processo(pasta: Path) -> int | None:
    meu = os.path.normcase(str((pasta / "terminal64.exe").resolve()))
    return next((n for n, caminho in _abertos() if caminho and os.path.normcase(caminho) == meu), None)


def _fechar(pasta: Path) -> None:
    """Fecha o terminal do cérebro, e só esse, para o testador poder arrancar."""
    n = _meu_processo(pasta)
    if n is None:
        return
    subprocess.run(["taskkill", "/PID", str(n)], capture_output=True, timeout=60)
    for _ in range(40):
        if _meu_processo(pasta) is None:
            return
        time.sleep(0.5)
    raise DataError("o MT5 do cérebro não fechou; fecha-o à mão e tenta de novo")


def _modulo():
    if platform.system() != "Windows":
        raise DataError("o MetaTrader 5 só corre no Windows")
    if _so_ler:
        return Leitor()  # num processo que não consegue abrir o terminal do dono
    try:
        import MetaTrader5
    except ImportError:
        raise DataError('falta o pacote do MT5: pip install "MetaTrader5"') from None
    return MetaTrader5


@contextmanager
def ligado():
    """O módulo MetaTrader5, ligado ao terminal do cérebro e a uma conta demo."""
    with _trinco:
        pasta = pasta_atual()
        if _so_ler and _meu_processo(pasta) is None:
            raise DataError(f"o MT5 de {pasta} está fechado. Abre-o tu; o cérebro não o abre")
        mt5 = _modulo()
        try:
            if not mt5.initialize(path=str(pasta / "terminal64.exe"), timeout=120_000, **({} if _so_ler else {"portable": True})):
                raise DataError(f"o MT5 não respondeu ({mt5.last_error()[1]}). Confirma que {pasta / 'terminal64.exe'} está aberto, com sessão na conta demo")
            conta = mt5.account_info()
            if conta is None:
                raise DataError("este MT5 não tem sessão iniciada. Entra com a tua conta demo da Capital Point")
            if conta.trade_mode == mt5.ACCOUNT_TRADE_MODE_REAL:
                raise DataError("este MT5 está numa conta real. Muda para uma conta demo")
            yield mt5
        finally:
            mt5.shutdown()


# ---------------------------------------------------------------- preços e custos


def _periodo(mt5, intervalo: str):
    return getattr(mt5, f"TIMEFRAME_{PERIODOS[intervalo]}")


def encontrar(nomes: list[str], existentes: list[str]) -> dict[str, str]:
    """nome comum -> nome na corretora, que pode trazer um sufixo (EURUSD.r, XAUUSDm)."""
    out = {}
    for nome in nomes:
        iguais = [e for e in existentes if e.upper() == nome]
        parecidos = sorted((e for e in existentes if e.upper().startswith(nome) and len(e) - len(nome) <= 3), key=len)
        if iguais or parecidos:
            out[nome] = (iguais or parecidos)[0]
    return out


def simbolos() -> list[str]:
    with ligado() as mt5:
        return [s.name for s in mt5.symbols_get() or ()]


def _barras(mt5, simbolo: str, intervalo: str, quantas: int):
    info = mt5.symbol_info(simbolo)
    if info is None or not (info.visible or mt5.symbol_select(simbolo, True)):
        raise DataError(f"a corretora não tem {simbolo}" if mt5.terminal_info() else "a ligação ao MT5 caiu a meio; o terminal foi fechado?")
    for tentativa in range(6):  # a primeira leitura pode dar só o que o terminal já tinha e mandar descarregar o resto
        ultimo_preco = mt5.symbol_info(simbolo).time
        r = mt5.copy_rates_from_pos(simbolo, _periodo(mt5, intervalo), 0, quantas + 1)
        if r is not None and len(r) > 1:
            em_dia = ultimo_preco and r["time"][-1] + PASSO[intervalo] > ultimo_preco  # a barra por fechar tem de conter o último preço
            r = r[:-1]
            if em_dia and len(r) > 1 and (len(r) >= quantas or tentativa >= 2):
                return r
        time.sleep(1 + tentativa)
    if r is None or len(r) < 2:
        raise DataError(f"{simbolo}: o MT5 não devolveu barras de {PERIODOS[intervalo]}")
    return r


def para_barras(simbolo: str, r) -> Bars:
    """Um tick errado pode deixar um mínimo a zero (BTCUSD, 17/03/2018). Repara essa barra com a abertura e o fecho, em vez de recusar o histórico."""
    r = r[(r["open"] > 0) & (r["close"] > 0)].copy()
    for campo, limite in (("high", np.maximum), ("low", np.minimum)):
        mau = ~(r[campo] > 0)
        r[campo][mau] = limite(r["open"], r["close"])[mau]
    return Bars(simbolo, r["time"].astype(np.int64), *(r[k].astype(float) for k in ("open", "high", "low", "close", "tick_volume"))).check()


def buscar(simbolo: str, intervalo: str, desde: int) -> Bars:
    """Barras fechadas desde uma data. É a fonte "mt5" do TradeBrain."""
    with ligado() as mt5:
        b = para_barras(simbolo, _barras(mt5, simbolo, intervalo, BARRAS[intervalo]))
    k = int(np.searchsorted(b.ts, desde))
    return Bars(simbolo, *(getattr(b, c)[min(k, len(b) - 2):] for c in ("ts", *data.FIELDS)))


def barras_novas(ultimas: dict[str, int], intervalo: str) -> tuple[dict[str, Bars], dict[str, str]]:
    """As barras fechadas depois da última que já se tem, de muitos símbolos, com calma. Devolve também o que falhou."""
    novas, erros, passo = {}, {}, PASSO[intervalo]
    with ligado() as mt5:
        for simbolo, ultima in ultimas.items():
            info = mt5.symbol_info(simbolo)
            if info is None:
                if mt5.terminal_info() is None:
                    raise DataError("a ligação ao MT5 caiu a meio; o terminal foi fechado?")
                erros[simbolo] = "a corretora já não o tem"
                continue
            try:
                quantas = min(max(int((time.time() - ultima) // passo) + 2, 5), BARRAS[intervalo])
                r = _barras(mt5, simbolo, intervalo, quantas)
                r = r[r["time"] > ultima]
                if len(r):
                    b = para_barras(simbolo, r) if len(r) > 1 else Bars(simbolo, r["time"].astype(np.int64), *(r[k].astype(float) for k in ("open", "high", "low", "close", "tick_volume")))
                    novas[simbolo] = b
            except DataError as erro:
                erros[simbolo] = str(erro)
            finally:
                if not info.visible:
                    mt5.symbol_select(simbolo, False)  # deixa a Observação do Mercado como estava
            time.sleep(PAUSA)
    return novas, erros


def _spread_dos_ticks(mt5, simbolo: str, r) -> list[float | None]:
    """O spread em pontos no começo de cada quarto de hora do dia: a mediana dos últimos 10 dias úteis.

    Em cada dia conta o maior entre o do primeiro tick, que é quando uma ordem na abertura executa, e o mediano dos 5 minutos seguintes.

    À volta da mudança do dia o spread pode ser dezenas de vezes maior, e é nessa altura que muitas ideias parecem boas demais.
    """
    dias = [d for d in np.unique(r["time"] // 86400) if (d + 3) % 7 < 5][-10:]
    ponto, medidos = mt5.symbol_info(simbolo).point, [[] for _ in range(96)]
    for dia in dias:
        time.sleep(PAUSA)  # o terminal pode ter robôs a trabalhar
        for q in range(96):
            t = int(dia * 86400 + q * 900)
            ticks = mt5.copy_ticks_from(simbolo, t, 200, mt5.COPY_TICKS_INFO)
            if ticks is None or not len(ticks):
                continue
            bons = ticks[(ticks["time"] < t + 300) & (ticks["bid"] > 0) & (ticks["ask"] >= ticks["bid"])]
            if len(bons):
                largura = bons["ask"] - bons["bid"]
                medidos[q].append(float(max(largura[0], np.median(largura))) / ponto)
    return [float(np.median(m)) if len(m) >= 3 else None for m in medidos]


def custos(info, r, comissao_bps: float = 0.0, spread_dia: list[float | None] = ()) -> dict:
    """O que esta corretora cobra: spread a cada hora, derrapagem e comissão por execução, e swap por ano."""
    # O spread de agora compara-se com o preço de agora: em barras diárias, 2 000 barras são 8 anos.
    recente = lambda dias: r[r["time"] > r["time"][-1] - dias * 86400]
    mes, ano = recente(30), recente(365)
    preco, ponto = float(np.median(mes["close"])), info.point
    # A barra guarda o spread mais baixo que teve, muitas vezes 0. Conta o maior entre as barras e os ticks, e nunca menos de 1 ponto.
    vistos, medidos = float(np.median(ano["spread"] / ano["close"])) * preco, [x for x in spread_dia if x is not None]
    spread_ticks = float(np.median(medidos)) if medidos else None
    if spread_ticks is None and vistos == 0:
        vistos = float(info.spread)
    spread = max(vistos, spread_ticks or 0.0, 1.0)

    # Quanto vale um lote, na moeda em que o swap vem.
    lote = (info.trade_contract_size or 1.0) * preco
    em_base = info.trade_contract_size or 1.0
    par = info.currency_base != info.currency_profit  # num índice em USD a base também é USD, e o lote vale o contrato vezes o preço
    deposito = preco * info.trade_tick_value / info.trade_tick_size if info.trade_tick_size and info.trade_tick_value else lote
    por_lote = {2: em_base if par else lote, 3: em_base if par and info.currency_margin == info.currency_base else lote, 4: deposito}

    def por_ano(swap: float) -> float:
        custo = (0.0 if info.swap_mode == 0 else -swap * ponto / preco * 365 if info.swap_mode == 1 else -swap / 100 if info.swap_mode in (5, 6)
                 else -swap / por_lote[info.swap_mode] * 365 if info.swap_mode in por_lote else SWAP_DESCONHECIDO)
        return round(max(custo, 0.0), 5)  # um swap a favor não conta: a corretora pode tirá-lo

    bps = lambda pontos: pontos * ponto / preco * 1e4
    out = {"fill_bps": round(bps(spread * (0.5 + DERRAPAGEM)) + comissao_bps, 4), "long_annual": por_ano(info.swap_long),
           "short_annual": por_ano(info.swap_short), "spread_pontos": round(spread, 2), "preco": preco, "digitos": info.digits}
    if medidos:
        # Com o mercado fechado, uma ordem só executa na primeira hora com preços, e paga o spread de lá.
        seguinte = lambda q: next(x for k in range(96) if (x := spread_dia[(q + k) % 96]) is not None)
        dia = [max(seguinte(q), spread) for q in range(96)]
        pior = int(np.argmax(dia))
        out |= {"spread_day": [round(bps(x), 4) for x in dia], "other_bps": round(bps(spread * DERRAPAGEM) + comissao_bps, 4),
                "pior_spread": round(dia[pior], 2), "pior_hora": f"{pior // 4:02d}:{pior % 4 * 15:02d}"}
    return out


def custos_de(simbolos: list[str], intervalo: str, comissao_bps: float = 0.0) -> dict:
    """Os custos medidos outra vez, sem mexer nos preços guardados."""
    with ligado() as mt5:
        cobra = {}
        for simbolo in simbolos:
            r = _barras(mt5, simbolo, intervalo, BARRAS[intervalo])
            cobra[simbolo] = custos(mt5.symbol_info(simbolo), r, comissao_bps, _spread_dos_ticks(mt5, simbolo, r))
        return cobra


def mercado(nomes: list[str], intervalo: str, comissao_bps: float = 0.0) -> tuple[list[Bars], dict]:
    """(barras, custos) dos símbolos que a corretora tem, com história suficiente."""
    barras, cobra = [], {}
    with ligado() as mt5:
        for simbolo in encontrar(nomes, [s.name for nome in nomes for s in mt5.symbols_get(f"{nome}*") or ()]).values():
            r = _barras(mt5, simbolo, intervalo, BARRAS[intervalo])
            barras.append(para_barras(simbolo, r))
            cobra[simbolo] = custos(mt5.symbol_info(simbolo), r, comissao_bps, _spread_dos_ticks(mt5, simbolo, r))
    if not barras:
        raise DataError(f"a corretora não tem nenhum destes símbolos: {', '.join(nomes)}")
    return barras, cobra


def estado() -> dict:
    """Para o painel: a ligação está boa?"""
    try:
        with ligado() as mt5:
            conta = mt5.account_info()
            return {"ligado": True, "corretora": conta.company, "servidor": conta.server, "demo": True, "moeda": conta.currency,
                    "pasta": str(_pasta), "so_ler": _so_ler, "texto": f"Ligado a {conta.server} (demo{', só para ler preços' if _so_ler else ''})"}
    except DataError as erro:
        return {"ligado": False, "pasta": str(_pasta) if _pasta else None, "texto": str(erro)}


data.FETCHERS["mt5"] = buscar
data.INTERVALS["mt5"] = list(BARRAS)


# ---------------------------------------------------------------- o testador


def _data(ts: int) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y.%m.%d")


def compilar(pasta: Path, fonte: Path) -> None:
    diario, feito = fonte.with_suffix(".log"), fonte.with_suffix(".ex5")
    feito.unlink(missing_ok=True)
    subprocess.run([str(pasta / "MetaEditor64.exe"), f"/compile:{fonte}", f"/log:{diario}", "/portable"], timeout=180)
    if not feito.exists():
        texto = diario.read_bytes().decode("utf-16", "replace") if diario.exists() else "sem registo"
        erros = [x.strip() for x in texto.splitlines() if "error" in x.lower()]
        raise DataError("o EA não compilou: " + ("; ".join(erros[:3]) or texto[:300]))


def configuracao(ea: str, simbolo: str, intervalo: str, de: int, ate: int, deposito: float, moeda: str) -> str:
    """O ficheiro .ini de um teste simples (OHLC de um minuto)."""
    return "\r\n".join(["[Experts]", "AllowLiveTrading=0", "Enabled=0", "[Tester]", f"Expert=Cerebro\\{ea}.ex5", f"Symbol={simbolo}",
                        f"Period={PERIODOS[intervalo]}", "Model=1", "ExecutionMode=0", "Optimization=0", f"FromDate={_data(de)}", f"ToDate={_data(ate)}",
                        "ForwardMode=0", f"Deposit={deposito:.0f}", f"Currency={moeda}", "Leverage=100", "UseLocal=1", "UseRemote=0", "UseCloud=0",
                        "Visual=0", "ShutdownTerminal=1", ""])


def testar(spec: dict, simbolo: str, intervalo: str, de: int, ate: int, por_ano: float, deposito: float = 10_000, moeda: str = "USD") -> dict:
    """Corre a estratégia no testador do MT5, no terminal do cérebro, e devolve o que lá aconteceu."""
    from tradebrain.strategy import normalize, spec_id
    if _so_ler:
        raise DataError("o testador obriga a fechar o MT5, e este é só para ler, por causa dos teus robôs. Para testar é preciso o MT5 do cérebro")
    _modulo()
    with _trinco:
        pasta, ea = pasta_atual(), ficheiro(spec, simbolo, intervalo)
        fonte = pasta / "MQL5" / "Experts" / "Cerebro" / f"{ea}.mq5"
        fonte.parent.mkdir(parents=True, exist_ok=True)
        fonte.write_text(gerar(spec, simbolo, intervalo, por_ano), encoding="utf-8-sig")
        compilar(pasta, fonte)
        ini = pasta / "cerebro_teste.ini"
        ini.write_text(configuracao(ea, simbolo, intervalo, de, ate, deposito, moeda), encoding="utf-16")
        saida = Path(os.environ["APPDATA"]) / "MetaQuotes" / "Terminal" / "Common" / "Files" / "cerebro" / f"{spec_id(normalize(spec))}_{simbolo}.csv"
        saida.unlink(missing_ok=True)
        _fechar(pasta)
        try:
            subprocess.run([str(pasta / "terminal64.exe"), "/portable", f"/config:{ini}"], timeout=1800)
        except subprocess.TimeoutExpired:
            _fechar(pasta)
            raise DataError("o teste no MT5 passou de 30 minutos e foi parado") from None
        if not saida.exists():
            raise DataError("o testador do MT5 não deixou resultado; confirma que o terminal do cérebro tem sessão iniciada na conta demo")
        return ler_resultado(saida)


def ler_resultado(caminho: Path) -> dict:
    """O CSV que o EA escreve em OnTester: um resumo e depois cada negócio."""
    with open(caminho, newline="", encoding="utf-8", errors="replace") as fh:
        linhas = list(csv.reader(fh, delimiter=";"))
    resumo = {linhas[0][i]: float(linhas[0][i + 1]) for i in range(1, len(linhas[0]) - 1, 2)}
    capital, curva, entradas = resumo["deposito"], [], []
    for t, tipo_entrada, lado, volume, preco, ganho in linhas[1:]:
        if int(tipo_entrada) == 0:
            entradas.append(int(t))
        else:
            capital += float(ganho)
            curva.append([int(t), round(capital, 2)])
    return {**resumo, "curva": curva, "entradas": entradas}


def comparar(resultado: dict, entradas_nossas: list[int], barra: int) -> dict:
    """Que parte das entradas do backtest aconteceu também no MT5, com uma barra de folga?"""
    deles = np.array(sorted(resultado["entradas"]))
    iguais = sum(bool(len(deles)) and int(np.min(np.abs(deles - t))) <= barra for t in entradas_nossas)
    return {"nossas": len(entradas_nossas), "mt5": len(deles), "iguais": iguais, "parte": iguais / len(entradas_nossas) if entradas_nossas else None}


def guardar_json(caminho: Path, conteudo) -> None:
    caminho.parent.mkdir(parents=True, exist_ok=True)
    caminho.write_text(json.dumps(conteudo, ensure_ascii=False, indent=1), encoding="utf-8")
