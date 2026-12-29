"""Conversation: turns what the owner types or says into an answer or an action.

It understands a fixed set of requests, forgives typos, and runs entirely on this computer.
Nothing said here is sent anywhere, unless the owner has chosen to talk through Claude (claude.py).
"""

from __future__ import annotations

import re
import time
import unicodedata
from difflib import get_close_matches
from typing import Callable

from .autopilot import FRONTIER, briefing, link, study
from .data import DataError
from .memory import now
from .strategy import BLOCKS, MODES, describe
from .words import KINDS as KIND_WORDS, STATUS, change, count, listed, num, orders, sure
from .workspace import Workspace

FAMILIES = sorted({b.family for b in BLOCKS.values()})
KINDS = {**{f: f for f in FAMILIES}, "volatile": "volatility", "breakouts": "breakout", "trends": "trend", "trending": "trend",
         "reversal": "reversion", "reversals": "reversion", "shorts": "short", "shorting": "short", "short": "short",
         "longs": "long", "long": "long", "rotation": "relative", "strongest": "relative", "comparing": "relative",
         "comparacao": "relative", "comparacoes": "relative", "comparar": "relative", "rotacao": "relative", "rotacoes": "relative", "relativa": "relative",
         "tendencia": "trend", "tendencias": "trend", "momento": "momentum", "impulso": "momentum", "rutura": "breakout", "ruturas": "breakout",
         "ruptura": "breakout", "rupturas": "breakout", "rompimento": "breakout", "rompimentos": "breakout", "reversao": "reversion",
         "reversoes": "reversion", "volatilidade": "volatility", "volumes": "volume", "venda": "short", "vendas": "short",
         "descoberto": "short", "curtas": "short", "curtos": "short", "compras": "long", "longas": "long", "longos": "long"}
PACKS = {"crypto": "crypto-majors", "coins": "crypto-majors", "cryptocurrencies": "crypto-majors", "sectors": "us-sectors",
         "countries": "countries", "currencies": "currencies", "forex": "currencies", "commodities": "commodities",
         "stocks": "us-assets", "etfs": "us-assets", "bonds": "us-assets", "gold": "us-assets",
         "cripto": "crypto-majors", "criptos": "crypto-majors", "criptomoeda": "crypto-majors", "criptomoedas": "crypto-majors", "bitcoin": "crypto-majors",
         "setores": "us-sectors", "sectores": "us-sectors", "paises": "countries", "moedas": "currencies", "divisas": "currencies",
         "cambio": "currencies", "cambial": "currencies", "materias-primas": "commodities", "materias": "commodities", "mercadorias": "commodities",
         "petroleo": "commodities", "prata": "commodities", "acoes": "us-assets", "bolsa": "us-assets", "obrigacoes": "us-assets", "ouro": "us-assets"}
HELP = ("Faço a pesquisa sozinho, por isso nunca tens de pedir nada. Mas podes dizer: "
        "“resumo”, “o que estás a fazer”, “porquê”, “começa” ou “pausa”, “melhores estratégias”, “explica 7f48”, "
        "“contas fictícias”, “é sorte?”, “o que aprendeste”, “foca-te em cripto”, “favorece ruturas”, “evita vendas”, "
        "“adiciona NVDA, AMD, MSFT”, “segue 7f48” ou “lembra-te que …”.")

# Checked in order; the first rule whose words all appear wins. Each word may be a set of synonyms.
# It understands Portuguese, written here without accents, and English.
LOOK_AT = {"focus", "study", "research", "work", "look", "explore", "concentrate", "foca", "focar", "foco", "estuda", "estudar", "pesquisa", "investiga",
           "trabalha", "olha", "explora", "concentra", "procura"}
ADD = {"add", "load", "watch", "download", "adiciona", "adicionar", "acrescenta", "acrescentar", "junta", "juntar", "carrega", "carregar", "vigia"}
ACCOUNT = {"account", "accounts", "conta", "contas", "ficticia", "ficticias"}
RULES: list[tuple[str, list[set[str]]]] = [
    ("no_real_money", [{"broker", "real", "corretora", "verdadeiro", "verdadeira"},
                       {"money", "order", "orders", "trade", "account", "buy", "sell", "dinheiro", "ordem", "ordens", "conta", "comprar", "vender", "negociar",
                        "negoceia", "liga", "ligar", "usa", "usar"}]),
    ("explain", [{"why", "how", "what", "explain", "show", "tell", "porque", "como", "qual", "explica", "explicar", "mostra", "mostrar", "fala", "diz"}, {"#id"}]),
    ("paper_stop", [{"stop", "close", "quit", "unfollow", "dont", "end", "parar", "pare", "fecha", "fechar", "deixa", "deixar", "termina"},
                    {"paper", "follow", "following", "seguir", "#id", *ACCOUNT}]),
    ("paper_stop", [{"nao"}, {"siga", "sigas"}]),
    ("paper_open", [{"follow", "trade", "open", "start", "segue", "seguir", "siga", "sigas", "abre", "abrir", "negoceia", "negociar", "acompanha"}, {"#id"}]),
    ("explain", [{"#id"}]),
    ("no_real_money", [{"buy", "sell", "invest", "compra", "comprar", "compro", "vende", "vender", "vendo", "investe", "investir", "invisto"}]),
    ("why", [{"why", "reason", "razao", "motivo"}]),
    ("wish_clear", [{"forget", "clear", "reset", "esquece", "esquecer", "limpa", "apaga"},
                    {"preferences", "preference", "wishes", "focus", "favourites", "preferencias", "preferencia", "desejos", "foco"}]),
    ("stay", [{"stop", "dont", "never", "no", "parar", "nao", "nunca", "deixa", "chega"},
              {"add", "adding", "more", "new", "adicionar", "adiciones", "acrescentar", "acrescentes", "juntar", "juntes", "procurar", "procures", "mais", "novos"},
              {"markets", "market", "mercados", "mercado"}]),
    ("avoid", [{"avoid", "without", "no", "stop", "never", "dont", "evita", "evitar", "sem", "parar", "nunca", "nao", "deixa", "chega", "menos"}, {"#kind"}]),
    ("favour", [{"favour", "favor", "prefer", "focus", "more", "like", "study", "add", "only", "just", "favorece", "favorecer", "prefiro", "prefere",
                 "aposta", "apostar", "mais", "gosto", "so", "apenas", "adiciona", *LOOK_AT}, {"#kind"}]),
    ("focus", [LOOK_AT, {"#market"}]),
    ("pack", [{*LOOK_AT, *ADD, "trade", "try", "negoceia", "experimenta", "tenta"}, {"#pack"}]),
    ("add", [ADD]),
    ("why", [{"porque"}]),
    ("pause", [{"pause", "stop", "halt", "wait", "sleep", "quiet", "pausa", "pausar", "parar", "pare", "espera", "esperar", "descansa", "dorme"}]),
    ("start", [{"start", "go", "continue", "begin", "wake", "run", "carry", "comeca", "comecar", "inicia", "iniciar", "arranca", "arrancar",
                "continua", "continuar", "retoma", "retomar", "liga", "ligar", "acorda", "avanca", "segue"}]),
    ("luck", [{"luck", "lucky", "overfit", "overfitting", "overfitted", "noise", "trust", "honest", "sure", "confident", "certain",
               "sorte", "sobreajuste", "ruido", "confiar", "confianca", "confio", "honesto", "certeza", "acreditar", "acredito", "fiavel"}]),
    ("lessons", [{"learned", "learnt", "learn", "lessons", "lesson", "works", "worked", "aprendeste", "aprender", "aprendes", "aprendido", "licoes", "licao",
                  "funciona", "funcionam", "funcionou"}]),
    ("paper", [{"paper", "positions", "position", "orders", "order", "profit", "money", "trading", "posicoes", "posicao", "ordens", "ordem",
                "lucro", "lucros", "dinheiro", "ganhaste", "perdeste", "ficticio", "papel", "carteira", *ACCOUNT}]),
    ("best", [{"best", "top", "strategies", "strategy", "found", "results", "winners", "validated", "promising", "melhor", "melhores", "estrategias",
               "estrategia", "encontraste", "descobriste", "resultados", "resultado", "validadas", "validada", "promissoras", "promissora"}]),
    ("markets", [{"markets", "market", "data", "symbols", "mercados", "mercado", "dados", "simbolos", "#market"}]),
    ("doing", [{"doing", "status", "busy", "now", "progress", "working", "fazer", "fazes", "andas", "estado", "ocupado", "agora", "progresso", "trabalhar",
                "ligado", "ligada", "pausado", "pausada", "parado"}]),
    ("help", [{"help", "commands", "can", "who", "ajuda", "ajudar", "ajudas", "comandos", "podes", "sabes", "consegues", "quem"}]),
    ("brief", [{"brief", "briefing", "report", "news", "update", "summary", "hello", "hi", "hey", "morning", "evening", "afternoon", "up", "away",
                "did", "done", "happened", "today", "yesterday", "new", "resumo", "resume", "resumir", "relatorio", "novidades", "noticias", "novo", "ola",
                "viva", "bom", "boa", "dia", "tarde", "noite", "hoje", "ontem", "aconteceu", "passou", "passa", "fizeste", "situacao", "balanco"}]),
]
CHANGES = {"paper_stop", "paper_open", "wish_clear", "stay", "avoid", "favour", "focus", "pack", "add", "pause", "start"}
VOCABULARY = sorted({w for _, needs in RULES for group in needs for w in group if not w.startswith("#")} | set(KINDS) | set(PACKS))

# Portuguese that would be taken for something else.
SAYINGS = [(r"\bconta[- ](me|nos)\b", "diz"), (r"\bplease resume\b", "start"), (r"\bpor que\b", "porque"), (r"\b(neste|deste|de) momento\b|^no momento\b", "agora"),
           (r"\b(curto|medio|longo) prazo\b", "prazo")]
QUESTION = re.compile(r"\W*((e|mas|entao|ola) )?((o|a|em|de|com|por|ha) )?(que|qual|quais|quanto|quantos|quantas|quando|como|onde|quem|porque|why|what|how|which|when)\b")
POLITE = {"por", "favor", "faz", "se", "ok", "agora", "entao", "e", "please"}
# Everyday words that look like a misspelling of one it knows.
EVERYDAY = set("""ainda amanha claro coisa comigo conseguir contra correr curto custos demais dever entao esta estao estar falta falhas ficar forte fundo
    ideia indica levar logo longe longo lugar menor outro outros parece parte passado passo pena pensas porem prazo primeiro seguro sera sobre sorteio
    tens toda todas trabalho trabalhos tres unica verdade corretor banco medias testa compraste comprado negocio
    nisto disto come common five means score seem sort""".split())


def plain(text: str) -> str:
    """Without accents: people leave them out when typing."""
    return "".join(c for c in unicodedata.normalize("NFD", text) if not unicodedata.combining(c))


def bare(word: str) -> str:
    """ "Foca-te" -> "foca" """
    return re.sub(r"-(me|te|se|nos|lhe|os?|as?|l[oa]s?)$", "", word.lower().strip("."))


def by_place(words: list[str]) -> list[str]:
    """Settles the words whose meaning depends on where they stand.

    "Para" stops only at either end of a sentence, and is "for" elsewhere. "Porque" asks at the start, and gives a
    reason elsewhere. "No" is a refusal, in English, only at the start: elsewhere it is "in the".
    """
    start = next((i for i, w in enumerate(words) if w not in POLITE), 0)
    out = []
    for i, w in enumerate(words):
        if w == "para":
            w = "parar" if i == start or i == len(words) - 1 else ""
        elif w == "porque" and i <= start + 1:
            w = "why"
        elif w == "no" and i != start:
            w = ""
        out.append(w)
    return out


def understand(ws: Workspace, said: str) -> tuple[str, dict]:
    """(intent, what it is about)"""
    note = re.match(r"\s*(?:please\s+|por favor,?\s+)?(?:remember|note|lembra(?:[- ]te)?|(?:toma )?nota|anota|aponta|regista|memoriza)"
                    r"(?:\s+(?:that|de que|que))?[\s:,]+(.+)", said, re.I | re.S)
    if note:
        return "remember", {"text": note[1].strip()}
    text = re.sub("['\u2019]", "", plain(said))
    raw = re.findall(r"[A-Za-z0-9^][A-Za-z0-9.^=_-]*", text)
    for saying, meaning in SAYINGS:
        text = re.sub(saying, meaning, text, flags=re.I)
    names = {u["name"].lower(): u["name"] for u in ws.memory.universes()}
    words = [w.lower().strip(".") for w in re.findall(r"[A-Za-z0-9^][A-Za-z0-9.^=_-]*", text)]
    words = by_place([w if w in names or w in PACKS else bare(w) for w in words])
    found: dict = {"words": raw}
    heard = set()
    for w in filter(None, words):
        if w in names:
            found["market"] = names[w]
            continue
        partial = [n for n in names if len(w) > 3 and w in n]
        if partial and (w in PACKS or w not in VOCABULARY):
            found["market"] = names[partial[0]]
            continue
        if re.fullmatch(r"[0-9a-f]{4,10}", w) and w not in VOCABULARY:
            try:
                found["id"] = ws.memory.find(w)
                continue
            except KeyError:
                pass
        close = [w] if w in VOCABULARY else get_close_matches(w, VOCABULARY, 1, 0.8) if len(w) > 3 and w not in EVERYDAY else []
        heard.update(close)
        if close and close[0] in PACKS:
            found["pack"] = PACKS[close[0]]
        if close and close[0] in KINDS:
            found["kind"] = KINDS[close[0]]
    if found.get("pack") in names:
        found.setdefault("market", found["pack"])
    present = heard | {"#" + k for k in ("market", "id", "kind", "pack") if k in found}
    asking = QUESTION.match(text.lower())  # a question never changes anything
    for intent, needs in RULES:
        if all(group & present for group in needs) and not (asking and intent in CHANGES):
            return intent, found
    return "unknown", found


def respond(ws: Workspace, said: str, wake: Callable[[], None] = lambda: None) -> dict:
    """Answer, and act on it. Returns {"text", "links"}. Both sides of the talk are remembered."""
    if ws.memory.setting("claude", False):
        from .claude import converse  # needs this module, and an optional package
        return converse(ws, said, wake)
    ws.memory.say("you", said)
    intent, about = understand(ws, said)
    try:
        text, links = getattr(Replies(ws, wake), intent)(about)
    except (DataError, KeyError, ValueError) as err:
        text, links = f"Não consegui: {err.args[0] if err.args else err}", []
    ws.memory.say("brain", text, links)
    return {"text": text, "links": links, "intent": intent}


class Replies:
    def __init__(self, ws: Workspace, wake: Callable[[], None]):
        self.ws, self.memory, self.wake = ws, ws.memory, wake

    def _real(self) -> list[dict]:
        found = [c for u in self.memory.universes() if u["source"] != "synthetic" for c in self.memory.strategies(u["name"])]
        return found or [c for u in self.memory.universes() for c in self.memory.strategies(u["name"])]

    def unknown(self, about):
        return "Não percebi. " + HELP, []

    def help(self, about):
        return HELP, []

    def no_real_money(self, about):
        return ("Só negoceio dinheiro fictício. Não tenho ligação a nenhuma corretora, de propósito: "
                "o que fazer com dinheiro a sério é decisão tua, não minha."), []

    def brief(self, about):
        since = self.memory.setting("seen_at")
        text = briefing(self.ws, since)
        self.memory.set("seen_at", now())
        return text, []

    def doing(self, about):
        if not self.memory.setting("autopilot", False):
            return "Estou em pausa. Diz “começa” e eu continuo sozinho.", []
        last = self.memory.activity(1)
        return (f"{last[0]['why']} {last[0]['outcome']}" if last else "Estou mesmo a começar."), []

    def why(self, about):
        if "id" in about:
            return self.explain(about)
        last = self.memory.activity(1)
        return (last[0]["why"] if last else "Ainda não decidi nada."), []

    def start(self, about):
        self.memory.set("autopilot", True)
        self.wake()
        return "Piloto automático ligado. Vou estudar, testar e seguir estratégias sozinho, e aviso-te quando houver algo importante.", []

    def pause(self, about):
        self.memory.set("autopilot", False)
        self.wake()
        return "Em pausa. Está tudo guardado, por isso posso retomar exatamente daqui.", []

    def remember(self, about):
        self.memory.write_journal(about["text"], None, author="you")
        return "Apontado no meu diário.", []

    def explain(self, about):
        homes = self.memory.homes(about["id"])
        card = self.memory.strategy(about["id"], homes[0])
        rules = ". ".join(f"{k}: {v}" for k, v in describe(card["spec"]).items())
        verdict = {"validated": "Passou todas as verificações, incluindo em dados que nunca tinha visto.",
                   "promising": "Portou-se bem em dados que nunca tinha visto, mas ainda pode ter sido sorte.",
                   "failed": "Não se aguentou em dados que nunca tinha visto.", "rejected": "Era fraca demais para ver os dados selados.",
                   "idea": "Só viu dados de desenvolvimento, o que prova pouco."}[card["status"]]
        broken = next((g for g in card["gates"] if not g["passed"]), None)
        return f"{card['name']}. {rules}. {verdict}" + (f" Não passou em “{broken['label']}”: {broken['detail']}." if broken else ""), [link(card)]

    def best(self, about):
        cards = [c for c in self._real() if c["status"] in ("validated", "promising")][:3]
        if cards:
            return "As que se portaram melhor em dados nunca vistos: " + ", ".join(f"{c['name']} ({STATUS[c['status']]}, {sure(c['confidence'])} de confiança)" for c in cards) + ".", [link(c) for c in cards]
        ideas = sorted((c for c in self._real() if c["status"] == "idea"), key=lambda c: -c["score"])[:3]
        if not ideas:
            return "Ainda não tenho nada que valha a pena mostrar.", []
        return "Ainda nada se aguentou em dados nunca vistos. Estas são as melhores no desenvolvimento, o que prova pouco.", [link(c) for c in ideas]

    def paper(self, about):
        rows = [p for p in self.ws.paper_report() if not p["stopped"]]
        if not rows:
            return "Não há contas fictícias abertas. Abro uma quando uma estratégia se porta bem em dados nunca vistos.", []
        coming = list(dict.fromkeys(orders([x for p in rows for x in p["positions"]])))
        text = " ".join(f"{p['name']}, em {p['universe']}: {change(p['return'])} ao fim de {count(p['bars'], 'barra', 'barras')}; comprar e manter deu {change(p['market_return'])}." for p in rows[:5])
        return text + (f" Na próxima abertura: {', '.join(coming)}." if coming else " Sem ordens para a próxima abertura."), [
            {"label": p["name"], "strategy": p["strategy_id"], "universe": p["universe"]} for p in rows[:5]]

    def paper_open(self, about):
        universe = about.get("market") or self.memory.homes(about["id"])[0]
        self.ws.open_paper(about["id"], universe, 10_000)
        return "Feito. Vou segui-la com 10\u00a0000 de dinheiro fictício a partir da próxima barra nova.", [link(self.memory.strategy(about["id"], universe))]

    def paper_stop(self, about):
        rows = [p for p in self.ws.paper_report() if not p["stopped"] and about.get("id") in (None, p["strategy_id"])]
        if not rows:
            return "Não sigo nenhuma assim.", []
        if "id" not in about and len(rows) > 1:
            return ("Qual delas? Diz “deixa de seguir” e o código: " + ", ".join(p["name"] for p in rows) + "."), []
        for p in rows:
            self.ws.stop_paper(p["id"])
        return f"Deixei de seguir {rows[0]['name']}, que ia em {change(rows[0]['return'])} ao fim de {count(rows[0]['bars'], 'barra', 'barras')}. O registo fica guardado.", []

    def stay(self, about):
        self.memory.set("allowed", {**(self.memory.setting("allowed") or {}), "add_markets": False})
        self.wake()
        return "Fico com os mercados que tenho. O botão “Juntar mercados” volta a permitir.", []

    def lessons(self, about):
        universes = self.memory.universes()
        name = about.get("market") or (max(universes, key=lambda u: (u["source"] != "synthetic", u["trials"]))["name"] if universes else None)
        lessons = [x for x in self.memory.lessons(name) if x["role"] == "entry" and x["trials"] >= 20] if name else []
        if not lessons:
            return "Ainda não há que chegue para tirar lições.", []
        tell = lambda some: listed([x["label"] if x["label"][1].isupper() else x["label"][0].lower() + x["label"][1:] for x in some])
        best, worst = lessons[:3], lessons[3:][:-4:-1]
        rest = f", e as piores {tell(worst)}" if worst else ""
        return (f"Em {name}, as entradas que pontuaram melhor usam {tell(best)}{rest}. "
                "Isto vem só dos dados de desenvolvimento, e orienta o que tento a seguir."), []

    def luck(self, about):
        parts = []
        reality = self.memory.reality()
        if reality:
            score, unseen, n = reality
            parts.append(f"Em {count(n, 'exame', 'exames')} em mercados reais, ideias que pontuavam tipicamente {num(score)} no desenvolvimento fizeram {num(unseen)} em dados nunca vistos. Essa diferença é sobreajuste, e é por isso que só confio no segundo número.")
        for u in self.memory.universes():
            s = study(self.ws, u)
            if s.luck is not None and s.best is not None:
                parts.append(f"Em {s.universe}, a sorte pura chegou a {num(s.luck)} e a minha melhor ideia a {num(s.best)}.")
        parts.append("Antes de um exame, procuro outra vez do zero, e só avanço se lá chegar uma ideia parecida: o que só uma procura encontra costuma ser acaso.")
        parts.append("Deixo de estudar um mercado quando já não tem nada de novo para ensinar, e cada consulta aos dados selados pesa contra todos os resultados.")
        return " ".join(parts), []

    def markets(self, about):
        studies = [study(self.ws, u) for u in self.memory.universes() if about.get("market") in (None, u["name"])]
        return " ".join(f"{s.universe}: {s.note}." for s in studies) or "Ainda não há mercados carregados.", []

    def focus(self, about):
        self.memory.set("focus", about["market"])
        self.wake()
        s = study(self.ws, self.ws.universe(about["market"]))
        return f"A partir de agora, {s.universe} vem primeiro." + (f" Mas já está estudado: {s.note}." if s.stage == "done" else ""), []

    def pack(self, about):
        name, source, symbols, start, words = next(p for p in FRONTIER if p[0] == about["pack"])
        self.ws.fetch(name, source, symbols, "1d", start)
        self.memory.set(f"checked:{name}", time.time())
        return self._next(name, f"Carreguei {words}, com o nome {name}: {', '.join(symbols)}. É o que vou estudar a seguir.")

    def _next(self, name: str, text: str):
        self.memory.set("focus", name)
        self.wake()
        return text, []

    def _wish(self, kinds: set[str], add: str, other: str):
        taste = self.memory.setting("taste") or {}
        taste = {add: sorted({*taste.get(add, []), *kinds}), other: [k for k in taste.get(other, []) if k not in kinds]}
        avoid = set(taste.get("avoid", []))
        directional = {b.family for b in BLOCKS.values() if b.directional and not b.compares}  # those need company to compare with
        if directional <= avoid or set(MODES) - {"both"} <= avoid:
            raise ValueError("assim não me sobrava nada com que construir")
        self.memory.set("taste", taste)
        self.wake()

    def avoid(self, about):
        self._wish({about["kind"]} | ({"both"} if about["kind"] in MODES else set()), "avoid", "favour")
        return f"Percebido. Não tento mais ideias {KIND_WORDS[about['kind']]}.", []

    def favour(self, about):
        if about["kind"] in ("long", "short"):
            return self.avoid({"kind": "short" if about["kind"] == "long" else "long"})
        self._wish({about["kind"]}, "favour", "avoid")
        return f"Vou dar preferência a ideias {KIND_WORDS[about['kind']]}, e julgá-las com a mesma dureza.", []

    def wish_clear(self, about):
        self.memory.set("taste", {})
        self.memory.set("focus", None)
        self.wake()
        return "Volto a decidir pela minha cabeça.", []

    def add(self, about):
        skip = {"and", "please", "the", "market", "markets", "data", "for", "to", "symbols", "symbol", "me", "also", "some", "a", "too", "now",
                "e", "o", "os", "as", "ao", "aos", "de", "do", "da", "dos", "das", "com", "para", "por", "se", "faz", "favor", "mercado", "mercados",
                "dados", "simbolo", "simbolos", "acao", "acoes", "tambem", "agora", "um", "uma"}
        words = [w.lower().strip(".") for w in about["words"]]
        start = next((i + 1 for i, w in enumerate(words) if bare(w) in ADD), 0)
        symbols = [w.strip(".") for w in words[start:] if w not in skip]
        if not symbols:
            return "Diz-me quais os símbolos, por exemplo “adiciona NVDA, AMD, MSFT”.", []
        return self.load(symbols)

    def load(self, symbols: list[str]):
        symbols = list(dict.fromkeys(s.upper() for s in symbols))
        crypto = all(s.endswith("USDT") for s in symbols)
        name = "-".join(s.lower().replace("usdt", "") for s in symbols[:3]) + (f"-mais{len(symbols) - 3}" if len(symbols) > 3 else "")
        name = re.sub(r"[^a-z0-9-]", "", name)[:40].strip("-")
        u = self.ws.fetch(name, "binance" if crypto else "yahoo", symbols, "1d", "2017-08-01" if crypto else "2005-01-01")
        self.memory.set(f"checked:{name}", time.time())
        alone = " Um só símbolo prova pouco, por isso não esperes muito." if len(symbols) == 1 else ""
        return self._next(name, f"Carreguei {', '.join(u['symbols'])}, com o nome {name}. É o que vou estudar a seguir.{alone}")
