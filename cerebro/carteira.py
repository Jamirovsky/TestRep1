"""Conta fictícia de um grupo de ações: compra quedas no Nasdaq 100 (WEB-082).

As outras contas seguem um símbolo de cada vez. Aqui o sinal compara as ações umas com as outras e o dinheiro é partilhado.
Tal como as outras, a conta é refeita a partir dos preços sempre que se olha para ela, e não envia ordens.

Regras, em barras diárias e só compras (https://backtest.substack.com/p/buying-weakness-on-the-nasdaq-100):
no fecho, das ações do índice na metade mais volátil (ATR de 63 dias sobre o preço), as que têm RSI(3) abaixo de 10;
no dia seguinte, compra limite 1% abaixo do mínimo da véspera; a partir do outro dia, venda limite 1,75% acima do último fecho.
São nossos o limite de 60 dias e o de 12 posições de 8%, as de RSI mais baixo primeiro.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from tradebrain.data import Bars, DataError, iso, read_costs, read_csv, write_csv
from tradebrain.indicators import ind

from . import mt5

DIA = 86400
PRECOS = "acoes-D1"
RSI_N, RSI_MAX, ATR_N, HISTORICO = 3, 10, 63, 64
DESCONTO, GANHO, DIAS_NO_MAXIMO = 0.99, 1.0175, 60
PARTE, POSICOES, CAPITAL = 0.08, 12, 10_000.0
SPREAD, OUTROS, SWAP = 10.0, 1.0, 0.06  # quando a corretora não os deu: pontos base, pontos base por execução, por ano
DIVISOES = np.array([2, 3, 4, 5, 7, 10, 15, 20, 1 / 10, 1 / 8, 1 / 5])
AVALIAR = 50  # operações fechadas até se poder julgar


@dataclass
class Acao:
    nome: str
    barras: Bars
    suspeita: np.ndarray  # velas com preços impossíveis: não se aceita nenhuma execução nelas
    divisoes: list[int]  # quando
    custo: dict

    def gasto(self, noites: int, vezes: float = 1.0) -> float:
        """Spread, derrapagem e swap de uma operação, em fração do valor."""
        c = self.custo
        spread = c["spread_day"][68] if c.get("spread_day") else SPREAD  # às 17h, com a bolsa aberta
        return vezes * (spread / 1e4 + 2 * c.get("other_bps", OUTROS) / 1e4 + noites * c.get("long_annual", SWAP) / 365)


def limpar(b: Bars) -> tuple[Bars, np.ndarray, list[int]]:
    """Acerta as divisões que a corretora não corrigiu para trás e marca as velas com preços impossíveis."""
    o, h, l, c = (getattr(b, k).copy() for k in ("open", "high", "low", "close"))
    salto = np.concatenate([[1.0], c[:-1] / o[1:]])
    divisoes = []
    for k in np.flatnonzero((salto > 1.4) | (salto < 0.3)):
        vezes = DIVISOES[np.argmin(abs(DIVISOES / salto[k] - 1))]
        if abs(vezes / salto[k] - 1) < 0.08:
            for x in (o, h, l, c):
                x[:k] /= vezes
            divisoes.append(int(b.ts[k]))
    antes = np.concatenate([o[:1], c[:-1]])
    abre_mal = (o / c > 2) & (o / antes > 2)
    o[abre_mal] = antes[abre_mal]
    topo, fundo = np.maximum(o, c), np.minimum(o, c)
    alto, baixo = h > 1.33 * topo, l < 0.75 * fundo
    h, l = np.where(alto, topo, h), np.where(baixo, fundo, l)
    return Bars(b.symbol, b.ts, o, np.maximum(h, topo), np.minimum(l, fundo), c, b.volume), abre_mal | alto | baixo, divisoes


def ler(pasta: Path) -> list[Acao]:
    custos = read_costs(pasta)
    return [Acao(f.stem, *limpar(read_csv(f)), custos.get(f.stem, {})) for f in sorted(pasta.glob("*.csv"))]


def _sinais(acoes: list[Acao], dias: np.ndarray, membros: dict | None) -> list[dict[int, float]]:
    """Por ação, as barras em que há sinal no fecho, e o RSI de cada uma."""
    agitacao = np.full((len(dias), len(acoes)), np.nan)
    for j, a in enumerate(acoes):
        b, onde = a.barras, np.searchsorted(dias, a.barras.ts)
        dentro = np.ones(len(b), dtype=bool)
        if membros is not None:
            dentro[:] = False
            for de, ate in membros.get(a.nome.split(".")[0], ()):
                dentro |= (b.ts >= de) & (b.ts < ate)
        agitacao[onde, j] = np.where(dentro, ind(b, "atr", ATR_N) / b.close, np.nan)
    out = []
    ha = np.isfinite(agitacao)
    for j, a in enumerate(acoes):
        b, onde = a.barras, np.searchsorted(dias, a.barras.ts)
        eu = agitacao[onde, j][:, None]
        with np.errstate(invalid="ignore"):
            lugar = ((agitacao[onde] < eu).sum(1) + ((agitacao[onde] == eu).sum(1) + 1) / 2) / np.maximum(ha[onde].sum(1), 1)
        rsi = ind(b, "rsi", RSI_N)
        bons = np.isfinite(eu[:, 0]) & (lugar > 0.5) & (rsi < RSI_MAX) & (np.arange(len(b)) >= HISTORICO)
        out.append({int(k): float(rsi[k]) for k in np.flatnonzero(bons)})
    return out


@dataclass
class Seguida:
    """O que aconteceu na conta."""
    capital: float
    fechadas: list[dict] = field(default_factory=list)
    abertas: list[dict] = field(default_factory=list)
    ordens: list[dict] = field(default_factory=list)  # para a próxima sessão
    de_fora: list[dict] = field(default_factory=list)  # sinais sem lugar
    por_confirmar: list[dict] = field(default_factory=list)
    curva: list[tuple[int, float]] = field(default_factory=list)


def seguir(acoes: list[Acao], membros: dict | None, inicio: int, capital: float = CAPITAL, posicoes: int | None = POSICOES, aceita_suspeitas: bool = False) -> Seguida:
    """Refaz a conta. Só entra em dias que começam depois de `inicio`; os sinais podem usar o histórico anterior."""
    r = Seguida(capital)
    if not acoes:
        return r
    dias = np.unique(np.concatenate([a.barras.ts for a in acoes]))
    sinais = _sinais(acoes, dias, membros)
    onde = [{int(t): k for k, t in enumerate(a.barras.ts)} for a in acoes]
    dinheiro, abertas = capital, {}  # ação -> posição

    def ficha(j, **mais):
        return {"acao": acoes[j].nome} | mais

    def escolher(dia: int) -> tuple[list[int], list[int]]:
        """As ordens para o dia a seguir a este: as que têm lugar e as que ficam de fora."""
        com = sorted((sinais[j][onde[j][dia]], acoes[j].nome, j) for j in range(len(acoes)) if j not in abertas and onde[j].get(dia) in sinais[j])
        lugares = len(com) if posicoes is None else max(posicoes - len(abertas), 0)
        return [j for *_, j in com[:lugares]], [j for *_, j in com[lugares:]]

    primeiro = int(np.searchsorted(dias, inicio, "right"))
    valor = capital
    for d in range(max(primeiro, 1), len(dias)):
        ontem, hoje = int(dias[d - 1]), int(dias[d])
        com_lugar, sem_lugar = escolher(ontem)
        # Vendas das posições que já vinham de trás.
        for j in list(abertas):
            k, p = onde[j].get(hoje), abertas[j]
            if k is None:
                continue
            a, b = acoes[j], acoes[j].barras
            alvo = GANHO * b.close[k - 1]
            tempo = k - p["k"] >= DIAS_NO_MAXIMO
            if not (tempo or b.high[k] >= alvo):
                continue
            if a.suspeita[k] and not aceita_suspeitas:
                r.por_confirmar.append(ficha(j, ts=hoje, o_que="venda"))
                continue
            sai = b.open[k] if tempo else max(alvo, b.open[k])
            noites = (hoje - p["ts"]) // DIA
            bruto = sai / _entrada(a, p) - 1
            ganho = bruto - a.gasto(noites)
            dinheiro += p["valor"] * ganho
            r.fechadas.append(ficha(j, entrou=p["ts"], saiu=hoje, entrada=float(_entrada(a, p)), saida=float(sai), valor=p["valor"], ganho=float(ganho),
                                    ganho_dobro=float(bruto - a.gasto(noites, 2)), porque="tempo" if tempo else "alvo"))
            del abertas[j]
        # Compras do dia, com ordens decididas no fecho da véspera.
        for j in com_lugar + sem_lugar:
            k = onde[j].get(hoje)
            if k is None:
                continue
            a, b = acoes[j], acoes[j].barras
            limite = DESCONTO * b.low[k - 1]
            if b.low[k] > limite:
                continue
            if j in sem_lugar:
                r.de_fora.append(ficha(j, ts=hoje))
            elif a.suspeita[k] and not aceita_suspeitas:
                r.por_confirmar.append(ficha(j, ts=hoje, o_que="compra"))
            else:  # guarda-se em relação ao fecho do dia, para uma divisão posterior não estragar a conta
                abertas[j] = {"ts": hoje, "k": k, "entrada_no_fecho": min(limite, b.open[k]) / b.close[k], "valor": PARTE * valor}
        valor = dinheiro
        for j, p in abertas.items():
            a = acoes[j]
            ultima = int(np.searchsorted(a.barras.ts, hoje, "right")) - 1
            valor += p["valor"] * (a.barras.close[ultima] / _entrada(a, p) - 1 - a.gasto((hoje - p["ts"]) // DIA))
        r.curva.append((hoje, float(valor)))
    r.capital = float(valor)
    for j, p in abertas.items():
        b = acoes[j].barras
        r.abertas.append(ficha(j, entrou=p["ts"], entrada=float(_entrada(acoes[j], p)), agora=float(b.close[-1]), valor=p["valor"], venda=float(GANHO * b.close[-1])))
    com_lugar, _ = escolher(int(dias[-1]))
    r.ordens = [ficha(j, compra=float(DESCONTO * acoes[j].barras.low[-1])) for j in com_lugar]
    return r


def _entrada(a: Acao, p: dict) -> float:
    return p["entrada_no_fecho"] * a.barras.close[p["k"]]


def fator(ganhos: list[float]) -> float | None:
    g = np.array(ganhos)
    perdas = -g[g < 0].sum() if len(g) else 0
    return float(g[g > 0].sum() / perdas) if perdas > 0 else None


# ---------------------------------------------------------------- a conta guardada


class Carteira:
    """Fica em carteiras/web-082 na pasta do cérebro: o arranque e as datas do índice. Os preços são os da corretora, sem mexer."""

    def __init__(self, casa: str | Path):
        casa = Path(casa)
        self.pasta, self.precos = casa / "carteiras" / "web-082", casa / "data" / PRECOS

    def existe(self) -> bool:
        return (self.pasta / "conta.json").exists()

    def abrir(self, membros: dict[str, list[list[int]]], agora: float | None = None) -> None:
        """Começa agora. Não aceita um arranque no passado nem uma segunda conta, para não se escolher o melhor começo."""
        if self.existe():
            raise DataError("esta conta já está aberta")
        if not any(self.precos.glob("*.csv")):
            raise DataError(f"faltam os preços das ações em {self.precos}")
        self.pasta.mkdir(parents=True, exist_ok=True)
        (self.pasta / "membros.json").write_text(json.dumps(membros), encoding="utf-8")
        # O relógio da corretora vai até 3 horas à frente de UTC: assim nenhuma barra já começada conta.
        (self.pasta / "conta.json").write_text(json.dumps({"inicio": int(agora or time.time()) + 3 * 3600, "capital": CAPITAL}), encoding="utf-8")

    def atualizar(self) -> dict:
        """Junta as barras diárias novas, com uma só ligação ao MT5."""
        ultimas = {f.stem: int(read_csv(f).ts[-1]) for f in sorted(self.precos.glob("*.csv"))}
        novas, erros = mt5.barras_novas(ultimas, "1d")
        for nome, b in novas.items():
            try:
                write_csv(read_csv(self.precos / f"{nome}.csv").then(b), self.precos / f"{nome}.csv")
            except DataError as erro:
                erros[nome] = str(erro)
        return {"novas": sum(len(b) for b in novas.values()), "erros": erros}

    def relatorio(self) -> dict:
        conta = json.loads((self.pasta / "conta.json").read_text(encoding="utf-8"))
        membros = json.loads((self.pasta / "membros.json").read_text(encoding="utf-8"))
        acoes = ler(self.precos)
        r = seguir(acoes, membros, conta["inicio"], conta["capital"])
        ultimo = max((int(a.barras.ts[-1]) for a in acoes), default=0)
        picos = np.maximum.accumulate([conta["capital"], *(v for _, v in r.curva)])[1:]
        datas = lambda x: {k: iso(v) if k in ("ts", "entrou", "saiu") else v for k, v in x.items()}
        faltas = {}
        for dia, _ in r.curva:
            sem = [a.nome for a in acoes if a.barras.ts[0] < dia and dia not in a.barras.ts]
            if sem:
                faltas[iso(dia)] = sem
        return {"nome": "Compra quedas no Nasdaq 100", "ficha": "WEB-082", "desde": iso(conta["inicio"]), "inicial": conta["capital"], "capital": r.capital,
                "resultado": r.capital / conta["capital"] - 1, "queda": float(min((v / p - 1 for (_, v), p in zip(r.curva, picos)), default=0.0)),
                "dias": len(r.curva), "ultimo_preco": iso(ultimo) if ultimo else None, "acoes": len(acoes), "faltam": max(AVALIAR - len(r.fechadas), 0),
                "fator": fator([x["ganho"] for x in r.fechadas]), "fator_custos_a_dobrar": fator([x["ganho_dobro"] for x in r.fechadas]),
                "fechadas": [datas(x) for x in r.fechadas[::-1]], "abertas": [datas(x) for x in r.abertas], "ordens": r.ordens,
                "de_fora": [datas(x) for x in r.de_fora], "por_confirmar": [datas(x) for x in r.por_confirmar], "dias_em_falta": faltas,
                "divisoes": {a.nome: [iso(t) for t in a.divisoes if t > conta["inicio"]] for a in acoes if any(t > conta["inicio"] for t in a.divisoes)},
                "curva": {"datas": [iso(t) for t, _ in r.curva], "valor": [v / conta["capital"] for _, v in r.curva]}}
