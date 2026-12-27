"""The app speaks European Portuguese. Names and numbers that turn up in many places get their words here.

What is stored, and what Claude is told, keeps the English names used in the code.
"""

from __future__ import annotations

FAMILIES = {"trend": "tendência", "momentum": "momento", "breakout": "rutura", "reversion": "reversão",
            "volatility": "volatilidade", "volume": "volume", "pattern": "padrão", "session": "horário", "relative": "comparação"}
MODES = {"long": "Compra", "short": "Venda", "both": "Compra e venda"}
STATUS = {"validated": "validada", "promising": "promissora", "idea": "ideia", "failed": "falhou", "rejected": "rejeitada"}
ORDERS = {"buy": "comprar", "sell short": "vender a descoberto", "exit": "fechar"}
KINDS = {**{k: f"de {v}" for k, v in FAMILIES.items()}, "long": "de compra", "short": "de venda"}  # ideas "de tendência"


def num(x: float, places: int = 2) -> str:
    return f"{x:.{places}f}".replace(".", ",")


def short(x: float) -> str:
    """As few digits as it takes: 2, 0,5."""
    return f"{x:g}".replace(".", ",")


def signed(x: float, places: int = 2) -> str:
    return f"{x:+.{places}f}".replace(".", ",")


def pct(x: float, places: int = 0) -> str:
    return f"{x:.{places}%}".replace(".", ",")


def sure(x: float) -> str:
    """Confidence, rounded down and never 100%: no test of the past can promise that."""
    return "mais de 99%" if x > 0.99 else f"{int(x * 100 + 1e-9)}%"


def change(x: float) -> str:
    """A gain or loss: +1,2%."""
    return f"{x:+.1%}".replace(".", ",")


def whole(n: float) -> str:
    """Thousands apart from ten thousand on, as is usual: 9000, 10 000."""
    return f"{n:,.0f}".replace(",", "\u00a0" if abs(n) >= 10_000 else "")


def count(n: int, one: str, many: str) -> str:
    return f"{whole(n)} {one if n == 1 else many}"


def listed(items: list[str], last: str = "e") -> str:
    """a, b e c"""
    return f" {last} ".join([", ".join(items[:-1]), items[-1]]) if len(items) > 1 else "".join(items)


def orders(positions: list[dict]) -> list[str]:
    """What the next open brings: "comprar SPY"."""
    return [f"{ORDERS[p['next_open']]} {p['symbol']}" for p in positions if p["next_open"] in ORDERS]
