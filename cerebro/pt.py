"""Tudo o que o cérebro diz sobre uma estratégia, em português europeu.

O motor (`tradebrain`) guarda regras e verificações em inglês; aqui traduz-se para quem lê.
"""

from __future__ import annotations

import re

from tradebrain.strategy import BLOCKS, families, spec_id

FAMILIAS = {"trend": "tendência", "momentum": "momento", "breakout": "rutura", "reversion": "reversão",
            "volatility": "volatilidade", "volume": "volume", "pattern": "padrão", "session": "horário"}
ESTADOS = {"validated": "Validada", "promising": "Promissora", "idea": "Ideia", "failed": "Falhou", "rejected": "Rejeitada"}
MODOS = {"long": "Compra", "short": "Venda", "both": "Compra e venda"}
ORIGENS = {"classic": "clássico dos manuais", "transfer": "trazida de outro mercado", "tune": "afinação", "swap": "troca de bloco",
           "add": "bloco acrescentado", "drop": "simplificação", "reshape": "mudança de gestão", "cross": "cruzamento",
           "fresh": "ideia nova", "user": "montada por ti", "optimize": "otimização", "catalogue": "catálogo"}


def _l(s, cima, baixo):
    return cima if s > 0 else baixo


def _n(x):
    return f"{x:g}".replace(".", ",")


def num(x: float, casas: int = 2) -> str:
    return f"{x:.{casas}f}".replace(".", ",")


BLOCOS = {
    "sma_side": ("Preço vs média", lambda s, n: f"o fecho está {_l(s, 'acima', 'abaixo')} da média de {n} barras"),
    "ema_cross": ("Cruzamento de médias", lambda s, fast, slow: f"a EMA {fast} está {_l(s, 'acima', 'abaixo')} da EMA {slow}"),
    "adx": ("Tendência forte (ADX)", lambda s, n, level: f"o ADX({n}) passa de {level} e aponta para {_l(s, 'cima', 'baixo')}"),
    "roc": ("Momento", lambda s, n, pct: f"o preço {_l(s, 'subiu', 'caiu')} mais de {_n(pct)}% em {n} barras"),
    "macd": ("MACD", lambda s, fast, slow, signal: f"o histograma do MACD({fast},{slow},{signal}) é {_l(s, 'positivo', 'negativo')}"),
    "donchian": ("Rutura de canal", lambda s, n: f"o fecho rompe o {_l(s, 'máximo', 'mínimo')} das {n} barras anteriores"),
    "band_break": ("Rutura de Bollinger", lambda s, n, k: f"o fecho está {_n(k)} desvios {_l(s, 'acima', 'abaixo')} da média de {n}"),
    "rsi": ("RSI extremo", lambda s, n, level: f"o RSI({n}) está {_l(s, f'abaixo de {_n(level)}', f'acima de {_n(100 - level)}')}"),
    "stretch": ("Esticado face à média",
                lambda s, n, k: f"o fecho está {f'{_n(k)} desvios ' if k else ''}{_l(s, 'abaixo', 'acima')} da média de {n}"),
    "close_location": ("Fecho na ponta da barra", lambda s, level: f"o fecho fica nos {level * 100:.0f}% {_l(s, 'inferiores', 'superiores')} da barra"),
    "streak": ("Série de fechos", lambda s, n: f"{n} fechos seguidos a {_l(s, 'descer', 'subir')}"),
    "calm": ("Mercado calmo", lambda s, pct: f"a volatilidade está nos {pct}% mais calmos das últimas 252 barras"),
    "wild": ("Mercado agitado", lambda s, pct: f"a volatilidade está nos {pct}% mais agitados das últimas 252 barras"),
    "volume_surge": ("Volume alto", lambda s, n, x: f"o volume passa de {_n(x)} vezes a média de {n} barras"),
    "supertrend": ("Supertrend", lambda s, n, k: f"o Supertrend({n}; {_n(k)}) aponta para {_l(s, 'cima', 'baixo')}"),
    "day_break": ("Rutura de dias anteriores", lambda s, days: f"o fecho rompe o {_l(s, 'máximo', 'mínimo')} " + ("do dia anterior" if days == 1 else f"dos {days} dias anteriores")),
    "open_range": ("Rutura da abertura", lambda s, bars: f"o fecho rompe o {_l(s, 'máximo', 'mínimo')} " + ("da primeira barra do dia" if bars == 1 else f"das primeiras {bars} barras do dia")),
    "hour_range": ("Rutura de um intervalo de horas", lambda s, start, hours: f"o fecho rompe o {_l(s, 'máximo', 'mínimo')} feito entre as {start:02d}h e as {start + hours:02d}h (hora da corretora)"),
    "noise_area": ("Fora do ruído de Nova Iorque", lambda s, days, k: f"na sessão de Nova Iorque, o fecho está {_l(s, 'acima', 'abaixo')} de {_n(k)} vezes o movimento normal a essa hora (média de {days} sessões)"),
    "noise_over": ("De volta ao ruído de Nova Iorque", lambda s, days, k: f"na sessão de Nova Iorque, o fecho volta para {_l(s, 'cima', 'baixo')} do VWAP da sessão ou da banda de ruído ({_n(k)} vezes, {days} sessões)"),
    "stoch": ("Estocástico extremo", lambda s, n, level: f"o Estocástico({n}) está {_l(s, f'abaixo de {_n(level)}', f'acima de {_n(100 - level)}')}"),
    "engulf": ("Barra envolvente", lambda s, body: f"uma barra de {_l(s, 'subida', 'descida')} envolve a anterior (corpo {_n(body)} vezes maior)"),
    "squeeze": ("Bandas apertadas", lambda s, n, pct: f"as bandas de {n} barras estão entre as {pct}% mais estreitas das últimas 100"),
    "session": ("Horário", lambda s, start, hours: f"a barra abriu entre as {start:02d}h e as {(start + hours) % 24:02d}h (hora da corretora)"),
    "weekday": ("Dia da semana", lambda s, day: f"é {('segunda', 'terça', 'quarta', 'quinta', 'sexta')[day]}-feira"),
    "vwap": ("Preço vs VWAP do dia", lambda s, k: f"o fecho está {f'mais de {_n(k)} ATR ' if k else ''}{_l(s, 'acima', 'abaixo')} do VWAP do dia"),
}


def bloco(c: dict, lado: int) -> str:
    return BLOCOS[c["block"]][1](lado, **c["params"])


def nome(spec: dict) -> str:
    return f"{MODOS[spec['mode']]} · {' + '.join(FAMILIAS[f] for f in families(spec))} · {spec_id(spec)[:4]}"


def descrever(spec: dict) -> list[dict]:
    """A estratégia em linguagem corrente: [{rotulo, texto}]."""
    s = -1 if spec["mode"] == "short" else 1
    out = [("Vende quando" if s < 0 else "Compra quando", " e ".join(bloco(c, s) for c in spec["entry"]))]
    if spec["mode"] == "both":
        out.append(("Vende quando", " e ".join(bloco(c, -1) for c in spec["entry"])))
    sai = [bloco(c, -s) for c in spec["exit"]]
    if spec["max_hold"]:
        sai.append(f"passaram {spec['max_hold']} barras")
    if "exit_hour" in spec:
        sai.append(f"chegam as {spec['exit_hour']:02d}h (hora da corretora)")
    out.append(("Sai quando", " ou ".join(sai) + (" (ao contrário nas vendas)" if spec["mode"] == "both" and spec["exit"] else "")))
    if spec["stop"]:
        out.append(("Stop", f"{_n(spec['stop']['atr'])} ATR " + ("atrás do melhor preço" if spec["stop"]["kind"] == "trail" else "da entrada")
                    + (f", e passa para o preço de entrada depois de ganhar {_n(spec['breakeven'])} ATR" if "breakeven" in spec else "")))
    if spec["take_atr"]:
        out.append(("Alvo", f"{_n(spec['take_atr'])} ATR da entrada"))
    out.append(("Tamanho", f"reduzido para visar {spec['vol_target']:.0%} de volatilidade anual" if spec["vol_target"] else "fixo"))
    return [{"rotulo": a, "texto": b} for a, b in out]


VERIFICACOES = {
    "Enough trades": "Operações suficientes", "Edge in development": "Vantagem no desenvolvimento",
    "Survives nearby settings": "Aguenta parâmetros vizinhos", "Survives double costs": "Aguenta o dobro dos custos",
    "Works on most symbols": "Funciona na maioria dos símbolos", "A new idea": "Ideia nova", "Beats pure luck": "Bate a sorte pura",
    "Enough holdout trades": "Operações suficientes em dados selados", "Edge on unseen data": "Vantagem em dados nunca vistos",
    "Not explained by luck": "Não se explica pela sorte",
}
_DETALHES = [(re.compile(a), b) for a, b in [
    (r"^(\d+) closed trades, needs (\d+)$", r"\1 operações fechadas, precisa de \2"),
    (r"^score (\S+), needs above 0$", r"pontuação \1, precisa de ser positiva"),
    (r"^median of (\d+) small parameter changes scores (\S+), needs (\S+)$", r"a mediana de \1 pequenas mudanças pontua \2, precisa de \3"),
    (r"^score (\S+) at twice the cost$", r"pontuação \1 com o dobro dos custos"),
    (r"^positive on (\d+) of (\d+)$", r"positiva em \1 de \2"),
    (r"^unlike anything already shown the sealed data$", "diferente de tudo o que já viu os dados selados"),
    (r"^moves (\S+) like (.+), which has already seen the sealed data$", r"move-se \1 como outra que já viu os dados selados (\2)"),
    (r"^score (\S+); the same search on (\d+) coin-flip markets reached (\S+)$", r"pontuação \1; a mesma procura em \2 mercados de cara ou coroa chegou a \3"),
    (r"^(\S+) confidence, needs (\S+)$", r"\1 de confiança, precisa de \2"),
    (r"^(\S+) confidence after (\d+) looks? at sealed data( across all markets)?, needs (\S+)$", r"\1 de confiança depois de \2 consultas aos dados selados, precisa de \4"),
]]


def verificacao(g: dict) -> dict:
    detalhe = g["detail"]
    for padrao, texto in _DETALHES:
        if padrao.match(detalhe):
            detalhe = re.sub(r"(\d)\.(\d)", r"\1,\2", padrao.sub(texto, detalhe)).replace("depois de 1 consultas", "depois de 1 consulta")
            break
    return {"rotulo": VERIFICACOES.get(g["label"], g["label"]), "passou": g["passed"], "detalhe": detalhe}


def vocabulario() -> list[dict]:
    """Os blocos, para o construtor de estratégias."""
    return [{"chave": b.key, "rotulo": BLOCOS[b.key][0], "familia": b.family, "familia_pt": FAMILIAS[b.family], "parametros": b.params,
             "direcional": b.directional, "exemplo": BLOCOS[b.key][1](1, **{k: g[len(g) // 2] for k, g in b.params.items()})}
            for b in BLOCKS.values()]
