"""Estratégias da base comum traduzidas à mão para blocos, com o que se perde em cada tradução.

As fichas descrevem as regras em prosa. Estas são as que os blocos conseguem exprimir; as outras
ficam no catálogo, visíveis mas sem serem testadas.
"""


def _c(bloco: str, **p) -> dict:
    return {"block": bloco, "params": p}


def _s(modo: str, entrada: list, saida: list, stop: tuple | None, barras: int | None = None, alvo: float | None = None) -> dict:
    return {"mode": modo, "entry": entrada, "exit": saida, "stop": {"kind": stop[0], "atr": stop[1]} if stop else None,
            "take_atr": alvo, "max_hold": barras, "vol_target": None}


_ESTADO = "Entra enquanto a EMA20 estiver do lado certo da EMA200, e não só na barra do cruzamento, por isso pode voltar a entrar depois de um stop."
_MEDIA = "O ATR do stop é de 14 barras."

TRADUCOES = {  # id da ficha -> (estratégia, o que muda face ao original)
    "EX-MA-BTC-TREND": (_s("both", [_c("ema_cross", fast=20, slow=200)], [_c("ema_cross", fast=20, slow=200)], ("trail", 5.0)),
                        f"{_ESTADO} O stop móvel segue o melhor preço desde a entrada, com ATR de 14 barras."),
    "EX-MA-GJ-EMA": (_s("long", [_c("ema_cross", fast=20, slow=200)], [_c("ema_cross", fast=20, slow=200)], ("trail", 3.0)),
                     f"{_ESTADO} O stop móvel segue o melhor preço desde a entrada, com ATR de 14 barras."),
    "EX-MA-DE40-BB": (_s("long", [_c("stretch", n=20, k=2.5)], [_c("stretch", n=20, k=0.0)], ("fixed", 3.0), 60), _MEDIA),
    "EX-MA-US500-BB": (_s("long", [_c("stretch", n=20, k=2.0)], [_c("stretch", n=20, k=0.0)], ("fixed", 3.0), 60), _MEDIA),
    "EX-MA-US500-RSI2": (_s("long", [_c("rsi", n=2, level=20), _c("sma_side", n=200)], [_c("stretch", n=5, k=0.0)], ("fixed", 3.0), 5), _MEDIA),
    "EX-MA-XAU-TREND": (_s("long", [_c("donchian", n=20)], [_c("donchian", n=5)], ("fixed", 3.0)),
                        "Sai no fecho abaixo do mínimo de 5 barras, em vez de um stop nesse nível a meio da barra."),
    "EX-XT-SWING-DONCHIAN": (_s("long", [_c("donchian", n=100), _c("sma_side", n=200)], [_c("donchian", n=20)], ("fixed", 3.0)),
                             "O filtro de tendência é o preço acima da média de 200 barras, porque a ficha não diz qual era."),
    "WEB-031": (_s("both", [_c("hour_range", start=3, hours=5), _c("range_size", start=3, hours=5, least=0.3, most=1.6),
                         _c("session", start=8, hours=12)], [], ("range", 5.0))
                | {"take_r": 2.5, "breakeven_r": 1.5, "exit_hour": 21, "daily_max": 1},
                "Para ouro, em M15 ou H1. Entra no fecho da barra que rompe, e não com uma ordem à espera no limite. Só entra até às 20h, para o intervalo de um dia não abrir operações no seguinte. O stop não passa de 5 ATR, em vez de 0,6% do preço."),
    "WEB-032": (_s("both", [_c("utc_range", start=0, hours=4, within=8, margin=0.05), _c("sma_side", n=200)], [], ("fixed", 3.0), None, 4.0)
                | {"breakeven": 1.5, "exit_hour": 23, "daily_max": 1},
                "Para ouro, em M30. As distâncias são em ATR de M30, cerca de 1,4 vezes as da fonte, que usa o de H1. O filtro é a média simples de 200 barras, em vez da "
                "exponencial de 100 em H1. Não tem o stop que segue o preço nem o filtro do tamanho do intervalo, e fecha às 23h da corretora."),
    "WEB-001": (_s("both", [_c("noise_area", days=14, k=1.0)], [_c("noise_over", days=14, k=1.0)], None) | {"exit_hour": 23},
                "Só faz sentido em M30, em índices americanos. Usa o capital uma vez, sem a alavancagem até 4 vezes da fonte."),
}
