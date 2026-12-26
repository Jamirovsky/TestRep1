"""A base comum de estratégias: as que o Jorge já criou e as que se encontraram online.

É um ficheiro JSON (ver docs/catalogo.md). As que trazem `spec` são testadas pelo cérebro.
"""

from __future__ import annotations

import json
from pathlib import Path

from tradebrain.strategy import SpecError, normalize, spec_id

from .traducoes import TRADUCOES

CAMPOS = ("id", "nome", "origem", "fonte", "familia", "mercados", "timeframes", "regras", "resultados", "estado", "notas")
ORIGENS = {"existente": "Já era tua", "pesquisa": "Encontrada online"}


def ler(caminho: Path) -> list[dict]:
    """As entradas do catálogo, limpas. Uma entrada estragada não estraga as outras."""
    if not caminho.exists():
        return []
    bruto = json.loads(caminho.read_text(encoding="utf-8-sig"))
    lista = bruto.get("estrategias", []) if isinstance(bruto, dict) else bruto
    out, vistos = [], set()
    for e in lista if isinstance(lista, list) else []:
        if not isinstance(e, dict) or not e.get("id") or not e.get("nome") or str(e["id"]) in vistos:
            continue
        vistos.add(str(e["id"]))
        limpa = {k: _texto(e.get(k)) if k not in ("mercados", "timeframes") else _lista(e.get(k)) for k in CAMPOS}
        limpa["spec"], limpa["spec_id"], limpa["erro"], limpa["traducao"] = None, None, None, None
        spec = e.get("spec")
        if not spec and limpa["id"] in TRADUCOES:
            spec, limpa["traducao"] = TRADUCOES[limpa["id"]]
        elif spec:
            limpa["traducao"] = _texto(e.get("spec_nota"))
        if spec:
            try:
                limpa["spec"] = normalize(spec)
                limpa["spec_id"] = spec_id(limpa["spec"])
            except SpecError as erro:
                limpa["erro"] = str(erro)
        out.append(limpa)
    return out


def _texto(v) -> str | None:
    if v is None or isinstance(v, str):
        return v
    if isinstance(v, dict):
        return "\n".join(f"{k}: {x}" for k, x in v.items() if x)
    return "\n".join(map(str, v)) if isinstance(v, list) else str(v)


def _lista(v) -> list[str]:
    return [str(x) for x in v] if isinstance(v, list) else [v] if isinstance(v, str) and v else []


def sementes(entradas: list[dict]) -> list[dict]:
    """As estratégias que o cérebro consegue testar, sem repetições."""
    return list({e["spec_id"]: e["spec"] for e in entradas if e["spec"]}.values())
