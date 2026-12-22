# TradeBrain

A trading research brain that invents strategies, tests them honestly, and remembers
everything it learns. It runs on your own computer, with a web app and a command line.

It does research and paper trading only. It never connects to a broker or places a real order.

## Start

Needs Python 3.10 or newer.

```bash
pip install -e .
tradebrain serve          # then open http://127.0.0.1:8765
```

The page asks for a market first. Pick "Made up, with a hidden edge" to see how the brain
behaves, or download a real one. The same things work from the command line:

```bash
tradebrain data fetch us-etfs SPY QQQ IWM EFA TLT GLD                # daily bars from Yahoo
tradebrain data fetch crypto BTCUSDT ETHUSDT --source binance --start 2017-08-01
tradebrain research -u us-etfs                                       # invent, test, remember
tradebrain list -u us-etfs                                           # what it remembers
tradebrain show <id>                                                 # one strategy in plain English
tradebrain research -u us-etfs --develop <id>                        # improve that strategy
tradebrain lessons -u us-etfs                                        # which building blocks help or hurt
tradebrain paper start <id> -u us-etfs                               # follow it with pretend money
tradebrain data update us-etfs && tradebrain paper status            # run daily: results and next orders
```

You can also use your own CSV files (`tradebrain data import NAME A.csv B.csv`, with columns
date, open, high, low, close, volume).

## How it works

**Inventing.** A strategy is a small recipe made of 14 building blocks (trend, momentum,
breakout, reversion, volatility, volume) plus exits, stops, targets and position sizing. The
brain starts from textbook ideas, then mutates, combines and simplifies them. It keeps the best
strategy *of each kind* rather than a single winner, so it does not collapse onto one idea.

**Remembering.** Every idea ever tested is stored in one file, `workspace/brain.db`, failures
included. The brain uses it to skip ideas it has already tried, favour blocks and methods that
have worked, and carry lessons between markets. It also writes a journal, and you can add notes.
Back up that file: it is the brain. It is not committed to git.

**Judging.** Test enough ideas and some will look brilliant by luck. These rules guard against it:

- The newest quarter of each market's history is sealed. The brain never learns from it, and
  the cut-off date never moves.
- The score ignores profit that comes from simply riding the market.
- Before the seal is opened, a strategy must have enough trades, survive small parameter
  changes and double costs, and work on most symbols.
- Each strategy sees the sealed data once. Every look is counted, and confidence is lowered for
  *all* examined strategies as looks add up. "Validated" can fall back to "promising".

| Status | Meaning |
|---|---|
| Validated | Passed everything, with 95% confidence after allowing for the number of looks |
| Promising | Did well on unseen data, but luck could still explain it |
| Idea | Good on development data only, which proves little |
| Failed | Did not hold up on unseen data |
| Rejected | Too fragile to be worth a look |

## Does the judging work?

Measured on 22 December 2026:

| Data | Markets | Ideas tested | Holdout looks | Validated | Promising |
|---|---|---|---|---|---|
| Made up, pure noise (nothing to find) | 12 | 4,800 | 22 | 0 | 2 |
| Made up, with a planted edge | 6 | 2,400 | 18 | 12 | 5 |
| Six US ETFs, daily, 2005 to 2026 | 1 | 2,600 | 7 | 0 | 0 |
| Four cryptocurrencies, daily, 2017 to 2026 | 1 | 2,600 | 7 | 0 | 1 |

It finds an edge when one exists and does not validate noise, though noise can still reach
"promising". On these real markets nothing has been validated. The best ETF idea scored a Sharpe
ratio of 1.5 in development and 0.2 on unseen data. Expect that: simple rules on well-known markets
rarely hold up, and a tool that said otherwise would be the one to worry about.

(In the two real markets, the first 4 looks came before the brain learned to skip lookalikes, so
several of them went to similar ideas.)

## Limits to know about

- Backtests are estimates. Fills assume the next bar's open plus a fixed cost (0.03% per fill for
  Yahoo, 0.12% for Binance; set your own with `--cost-bps`). Real fills can be worse.
- Position sizes may be fractional, idle cash earns nothing, and there is no leverage.
- Symbols you pick today are ones that survived, which flatters any backtest.
- The holdout guards against luck, not against markets changing. Follow a strategy on paper
  before trusting it. Nothing here is financial advice.
- Yahoo and Binance's public data feeds are free and unofficial, and may change or block access.

## Code

| File | Job |
|---|---|
| `tradebrain/strategy.py` | The strategy language: blocks, validation, plain-English descriptions |
| `tradebrain/backtest.py` | The engine, with pessimistic fill rules |
| `tradebrain/evaluate.py` | Scoring, robustness checks, the sealed holdout, luck adjustment |
| `tradebrain/brain.py` | Inventing, learning, and the research loop |
| `tradebrain/memory.py` | The SQLite memory |
| `tradebrain/workspace.py` | Markets, strategy reports, paper accounts |
| `tradebrain/data.py`, `indicators.py` | Prices and indicators |
| `tradebrain/server.py`, `web/index.html`, `cli.py` | The web app and command line |

To teach the brain a new building block, add one `Block` to the list in `strategy.py`. Run the
tests with `pip install -e ".[dev]" && pytest`.
