"""Market data: the Bars container, CSV storage, public downloads, synthetic series."""

from __future__ import annotations

import csv
import http.client
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

YEAR_SECONDS = 365.25 * 86400
SYMBOL_RE = re.compile(r"^[A-Za-z0-9^][A-Za-z0-9.^=_-]{0,29}$")
FIELDS = ("open", "high", "low", "close", "volume")


class DataError(ValueError):
    """Raised when market data is missing, malformed or unsafe to use."""


@dataclass
class Bars:
    """OHLCV history of one symbol. `ts` is the bar's open time in epoch seconds."""

    symbol: str
    ts: np.ndarray
    open: np.ndarray
    high: np.ndarray
    low: np.ndarray
    close: np.ndarray
    volume: np.ndarray
    cache: dict = field(default_factory=dict, repr=False, compare=False)
    peers: list["Bars"] = field(default_factory=list, repr=False, compare=False)  # its whole market, itself included; see `introduce`

    def __len__(self) -> int:
        return len(self.ts)

    def head(self, n: int) -> "Bars":
        """The first n bars as an independent object: nothing later can be reached from it."""
        return Bars(self.symbol, *(getattr(self, k)[:n].copy() for k in ("ts", *FIELDS)))

    def then(self, newer: "Bars") -> "Bars":
        """This history, continued with whatever comes after it in `newer`."""
        late = newer.ts > self.ts[-1]
        return Bars(self.symbol, *(np.concatenate([getattr(self, k), getattr(newer, k)[late]]) for k in ("ts", *FIELDS))).check()

    def check(self) -> "Bars":
        n = len(self.ts)
        if n < 2:
            raise DataError(f"{self.symbol}: precisa de pelo menos 2 barras, tem {n}")
        if np.any(np.diff(self.ts) <= 0):
            raise DataError(f"{self.symbol}: as datas têm de ser únicas e crescentes")
        prices = np.vstack([self.open, self.high, self.low, self.close])
        if not np.all(np.isfinite(prices)) or np.any(prices <= 0):
            raise DataError(f"{self.symbol}: os preços têm de ser números positivos")
        if not np.all(np.isfinite(self.volume)) or np.any(self.volume < 0):
            raise DataError(f"{self.symbol}: o volume tem de ser zero ou mais")
        # Vendors round adjusted prices, so repair hairline violations and refuse real ones.
        top, bottom = np.maximum(self.open, self.close), np.minimum(self.open, self.close)
        wrong = np.flatnonzero((self.high < top * 0.98) | (self.low > bottom * 1.02))
        if len(wrong):
            raise DataError(f"{self.symbol}: os preços de {iso(self.ts[wrong[0]])} contradizem-se "
                            "(high/low não contêm open/close), por isso estes dados não são de confiança")
        self.high, self.low = np.maximum(self.high, top), np.minimum(self.low, bottom)
        return self


def introduce(bars: list[Bars]) -> list[Bars]:
    """Let the symbols of one market be compared with each other.

    All must end at the same moment: what is cut off one symbol must not be reachable through another.
    """
    for b in bars:
        b.peers = bars
    return bars


def bars_per_year(ts: np.ndarray) -> float:
    return (len(ts) - 1) / ((ts[-1] - ts[0]) / YEAR_SECONDS)


def iso(ts: float) -> str:
    text = datetime.fromtimestamp(int(ts), timezone.utc).strftime("%Y-%m-%dT%H:%M")
    return text.removesuffix("T00:00")


# ---------------------------------------------------------------- CSV storage


def parse_time(text: str) -> int:
    text = text.strip()
    if re.fullmatch(r"\d{9,11}", text):
        return int(text)
    if re.fullmatch(r"\d{12,14}", text):
        return int(text) // 1000
    try:
        when = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        raise DataError(f"data ilegível: {text!r}; usa AAAA-MM-DD ou ISO 8601") from None
    return int((when if when.tzinfo else when.replace(tzinfo=timezone.utc)).timestamp())


def read_csv(path: Path, symbol: str | None = None) -> Bars:
    """Read a CSV with a date/timestamp column plus open, high, low, close and optional volume."""
    symbol = symbol or path.stem
    with open(path, newline="", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        names = {(name or "").strip().lower(): name for name in reader.fieldnames or []}
        when = next((names[k] for k in ("timestamp", "date", "datetime", "time") if k in names), None)
        missing = [k for k in FIELDS[:4] if k not in names]
        if when is None or missing:
            raise DataError(f"{path.name}: precisa das colunas date, open, high, low, close; tem {list(names)}")
        rows = []
        for line, row in enumerate(reader, start=2):
            try:
                rows.append([parse_time(row[when]), *(float(row[names[k]]) for k in FIELDS[:4]),
                             float(row[names["volume"]] or 0) if "volume" in names else 0.0])
            except (TypeError, ValueError) as err:
                raise DataError(f"{path.name}, linha {line}: {err}") from None
    if not rows:
        raise DataError(f"{path.name}: não tem linhas")
    rows.sort(key=lambda r: r[0])
    return from_rows(symbol, rows)


def from_rows(symbol: str, rows: list) -> Bars:
    table = np.array(rows, dtype=float)
    return Bars(symbol, table[:, 0].astype(np.int64), *(table[:, i].copy() for i in range(1, 6))).check()


def write_csv(bars: Bars, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    scratch = path.with_suffix(".tmp")
    with open(scratch, "w", newline="", encoding="utf-8") as fh:
        out = csv.writer(fh)
        out.writerow(["timestamp", *FIELDS])
        for i in range(len(bars)):
            out.writerow([iso(bars.ts[i]), *(repr(float(getattr(bars, k)[i])) for k in FIELDS)])
    for left in range(20, -1, -1):  # on Windows nobody may be reading the old file while it is replaced
        try:
            return scratch.replace(path)
        except PermissionError:
            if not left:
                raise
            time.sleep(0.1)


def read_costs(folder: Path) -> dict[str, dict]:
    """What the broker charges per symbol (fill_bps, long_annual, short_annual), if the folder says.

    Where the spread by time of day is known: spread_day (96 quarter hours, in basis points) and other_bps.
    """
    path = folder / "costs.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


# ---------------------------------------------------------------- downloads


def _get_json(url: str):
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    for attempt in range(4):
        try:
            with urllib.request.urlopen(request, timeout=30) as reply:
                return json.load(reply)
        except urllib.error.HTTPError as err:
            if err.code not in (429, 500, 502, 503, 504) or attempt == 3:
                raise DataError(f"transferência recusada (HTTP {err.code}): {url}") from None
        except (OSError, http.client.HTTPException, ValueError) as err:  # no connection, cut off halfway, or not JSON
            if attempt == 3:
                raise DataError(f"a transferência falhou ({err}): {url}") from None
        time.sleep(2**attempt)


def fetch_yahoo(symbol: str, interval: str, start: int) -> Bars:
    """Yahoo Finance daily bars, adjusted for splits and dividends."""
    query = urllib.parse.urlencode({"period1": start, "period2": int(time.time()) + 86400, "interval": interval})
    body = _get_json(f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(symbol)}?{query}")
    result = body["chart"]["result"][0]
    quote = result["indicators"]["quote"][0]
    if not result.get("timestamp"):
        raise DataError(f"{symbol}: o Yahoo não devolveu barras")
    adjusted = result["indicators"].get("adjclose", [{}])[0].get("adjclose") or quote["close"]
    session = result["meta"].get("currentTradingPeriod", {}).get("regular", {})
    offset = result["meta"].get("gmtoffset", 0)
    rows = {}
    for i, ts in enumerate(result["timestamp"]):
        raw = [quote[k][i] for k in FIELDS]
        if None in raw[:4] or adjusted[i] is None or min(raw[:4]) <= 0:
            continue
        if ts >= session.get("start", 1e18) and time.time() < session.get("end", 0):
            continue  # still trading: this bar would change after we act on it
        ratio = adjusted[i] / raw[3]
        day = (ts + offset) // 86400 * 86400
        rows[day] = [day, *(p * ratio for p in raw[:4]), raw[4] or 0]
    return from_rows(symbol, [rows[k] for k in sorted(rows)])


def fetch_binance(symbol: str, interval: str, start: int) -> Bars:
    """Binance spot klines from the public market-data mirror (no key, no account)."""
    rows, cursor = [], start * 1000
    while True:
        query = urllib.parse.urlencode({"symbol": symbol, "interval": interval, "startTime": cursor, "limit": 1000})
        page = _get_json(f"https://data-api.binance.vision/api/v3/klines?{query}")
        now = time.time() * 1000
        rows += [[k[0] // 1000, *map(float, k[1:6])] for k in page if k[6] < now]  # k[6]: close time
        if len(page) < 1000:
            break
        cursor = page[-1][0] + 1
    if not rows:
        raise DataError(f"{symbol}: a Binance não devolveu barras")
    return from_rows(symbol, rows)


FETCHERS = {"yahoo": fetch_yahoo, "binance": fetch_binance}
INTERVALS = {"yahoo": ["1d"], "binance": ["1d", "4h", "1h"]}


def fetch(source: str, symbols: list[str], interval: str, start: int) -> list[Bars]:
    if source not in FETCHERS:
        raise DataError(f"fonte desconhecida: {source!r}; escolhe entre {', '.join(FETCHERS)}")
    if interval not in INTERVALS[source]:
        raise DataError(f"{source} só tem estes intervalos: {', '.join(INTERVALS[source])}")
    for symbol in symbols:
        if not isinstance(symbol, str) or not SYMBOL_RE.fullmatch(symbol):
            raise DataError(f"nome de símbolo não suportado: {symbol!r}")
    return [FETCHERS[source](s, interval, start) for s in symbols]


# ---------------------------------------------------------------- synthetic series


def synthetic(symbol: str, seed: int, n: int = 3000, trending: bool = True, end: int = 1767225600) -> Bars:
    """Made-up daily bars. `trending` plants a real edge (persistent drifts); otherwise there is none."""
    rng = np.random.default_rng(seed)
    log_vol = np.zeros(n)
    for t in range(1, n):
        log_vol[t] = 0.97 * log_vol[t - 1] + 0.08 * rng.standard_normal()
    vol = 0.011 * np.exp(log_vol)
    drift = np.zeros(n)
    if trending:
        state = 1.0
        for t in range(n):
            if rng.random() < 1 / 70:
                state = -state
            drift[t] = 0.0016 * state + 0.0002
    gap = 0.25 * vol * rng.standard_normal(n)
    body = drift + 0.97 * vol * rng.standard_normal(n)
    log_open = np.cumsum(gap) + np.concatenate([[0], np.cumsum(body)[:-1]])
    log_close = log_open + body
    high = np.maximum(log_open, log_close) + 0.5 * vol * np.abs(rng.standard_normal(n))
    low = np.minimum(log_open, log_close) - 0.5 * vol * np.abs(rng.standard_normal(n))
    volume = 1e6 * np.exp(0.4 * rng.standard_normal(n) + 20 * np.abs(body))
    ts = end - 86400 * np.arange(n)[::-1]
    price = [100 * np.exp(x) for x in (log_open, high, low, log_close)]
    return Bars(symbol, ts.astype(np.int64), *price, volume).check()
