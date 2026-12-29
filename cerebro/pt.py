"""Tudo o que o cérebro diz sobre uma estratégia, em português europeu.

As regras já vêm em português do motor (`tradebrain`). Os exames guardados antes disso têm as verificações em inglês, e aqui traduzem-se.
"""

from __future__ import annotations

import re

from tradebrain.strategy import BLOCKS, describe, families, spec_id
from tradebrain.words import FAMILIES as FAMILIAS

ESTADOS = {"validated": "Validada", "promising": "Promissora", "idea": "Ideia", "failed": "Falhou", "rejected": "Rejeitada"}
MODOS = {"long": "Compra", "short": "Venda", "both": "Compra e venda"}
ORIGENS = {"classic": "clássico dos manuais", "transfer": "trazida de outro mercado", "tune": "afinação", "swap": "troca de bloco",
           "add": "bloco acrescentado", "drop": "simplificação", "reshape": "mudança de gestão", "cross": "cruzamento",
           "fresh": "ideia nova", "user": "montada por ti", "optimize": "otimização", "catalogue": "catálogo"}


def num(x: float, casas: int = 2) -> str:
    return f"{x:.{casas}f}".replace(".", ",")


def nome(spec: dict) -> str:
    return f"{MODOS[spec['mode']]} · {' + '.join(FAMILIAS[f] for f in families(spec))} · {spec_id(spec)[:4]}"


def descrever(spec: dict) -> list[dict]:
    """A estratégia em linguagem corrente: [{rotulo, texto}]."""
    return [{"rotulo": a, "texto": b} for a, b in describe(spec).items()]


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


PREPARAR = {"luck": "ideias em mercados de cara ou coroa", "again": "ideias numa segunda procura, começada do zero"}  # antes de um exame


def verificacao(g: dict) -> dict:
    detalhe = g["detail"]
    for padrao, texto in _DETALHES:
        if padrao.match(detalhe):
            detalhe = re.sub(r"(\d)\.(\d)", r"\1,\2", padrao.sub(texto, detalhe)).replace("depois de 1 consultas", "depois de 1 consulta")
            break
    return {"rotulo": VERIFICACOES.get(g["label"], g["label"]), "passou": g["passed"], "detalhe": detalhe}


def vocabulario() -> list[dict]:
    """Os blocos, para o construtor de estratégias."""
    return [{"chave": b.key, "rotulo": b.label, "familia": b.family, "familia_pt": FAMILIAS[b.family], "parametros": b.params,
             "direcional": b.directional, "exemplo": b.text(1, **{k: g[len(g) // 2] for k, g in b.params.items()})}
            for b in BLOCKS.values() if not b.compares]
