# TradeBrain

A trading research brain that works by itself. It picks markets, invents strategies, tests them
honestly, follows the best with pretend money, remembers everything, and tells you what it did
and why. It runs on your own computer, with a web app and a command line.

It does research and paper trading only. It never connects to a broker or places a real order.

## Start

Needs Python 3.10 or newer.

```bash
pip install -e .
tradebrain serve          # then open http://127.0.0.1:8765
```

Press **Start autopilot**. That is all it needs: it finds a market and carries on from there. You
can close the page. It keeps going as long as `tradebrain serve` is running, and picks up where
it left off when you start it again.

It speaks up by itself when something matters: a strategy took its exam, a market is finished, a paper
account was opened or closed or has orders for the next open, or something broke. You find it in the
conversation, and a dot on the Home tab points there from other pages. On the Home page you can also
have it read aloud, or shown as a notification while you are looking elsewhere, as long as the page
stays open in a tab.

You can talk to it, by typing or with the Speak button:

> brief me · what are you doing · why? · is it luck? · best strategies · explain 7f48 ·
> what have you learned · paper accounts · focus on crypto · favour momentum · avoid shorts ·
> add NVDA, AMD, MSFT · paper trade 7f48 · remember that … · pause

It understands these requests in many wordings and forgives typos, but only these: it matches what
you say against a fixed list, all on your own computer. To talk to it freely, connect it to Claude.

Everything also works from the command line:

```bash
tradebrain autopilot                                                 # run until nothing useful is left (--forever to keep going)
tradebrain ask what have you learned                                 # the same conversation
tradebrain data fetch us-etfs SPY QQQ IWM EFA TLT GLD                # add a market yourself: daily bars from Yahoo
tradebrain data fetch crypto BTCUSDT ETHUSDT --source binance --start 2017-08-01
tradebrain research -u us-etfs                                       # one research run
tradebrain list -u us-etfs                                           # what it remembers
tradebrain show <id>                                                 # one strategy in plain English
tradebrain research -u us-etfs --develop <id>                        # improve that strategy
tradebrain paper start <id> -u us-etfs                               # follow it with pretend money
```

You can also use your own CSV files (`tradebrain data import NAME A.csv B.csv`, with columns
date, open, high, low, close, volume).

## Talk freely, through Claude

Claude, Anthropic's AI model, can do the talking. Then you can say anything, in any language: "how
did last night go, and should I believe it?", "stop wasting time on currencies", or "buy when it
closes above its 50-day average and sell after two weeks: does that work on US stocks?" It looks
the answer up in the brain's memory, and does what you ask with the same controls you have.

It uses your own account on the [Claude Console](https://platform.claude.com), with its own billing,
separate from a claude.ai subscription.

```bash
pip install -e ".[claude]"
ant auth login            # or set ANTHROPIC_API_KEY, ant CLI: https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart
tradebrain claude on      # or tick "Talk freely, through Claude" on the Home page
```

To use an [API key](https://platform.claude.com/keys/api-keys) on Windows, run
`setx ANTHROPIC_API_KEY your-key`, open a new terminal, and start TradeBrain from there.

- **What is sent.** When you say something: your message, up to 40 recent ones, your notes, and
  whatever Claude looks up to answer. Nothing is sent while you are silent, and the research itself never
  uses Claude. The model needs an account with Anthropic's standard 30-day data retention.
- **What it costs.** Roughly 2 to 10 US cents an answer at December 2026 prices. That is calculated,
  not measured; the Console shows what you really spend.
- **What it can do.** Start, pause and steer the autopilot, load markets, open and close paper
  accounts, keep notes, and test strategies you describe. "Done" lines under an answer come from the
  program, not from Claude, so you can see what really changed.
- **What it cannot do.** Open sealed data, trade real money, or read the news.

If Claude cannot be reached, it says why and does nothing. `tradebrain claude off` brings the built-in
commands back.

## How it works

**Deciding.** At every step the autopilot asks what is most worth doing, does it, and writes down
why. In order: fetch prices that are due, review paper accounts, open new ones, study a market,
look for a new market, rest. Each market goes through the same life: study it, find out what luck
alone could do there, examine the best ideas, then leave it alone until new prices arrive. Three
switches on the Home page control what it may do without asking.

**Inventing.** A strategy is a small recipe made of 14 building blocks (trend, momentum,
breakout, reversion, volatility, volume) plus exits, stops, targets and position sizing. The
brain starts from textbook ideas, then mutates, combines and simplifies them.

**Not going round in circles.** It keeps the best strategy *of each kind*, and:

- a strategy that moves like one it already has (over 90% alike) is a copy, however different its
  rules look, and is only kept if it is clearly better, in place of the old one;
- each design gets at most 12 settings, so it cannot polish one idea forever;
- a strategy whose variations keep disappointing is built on less and less, and when only repeats
  come to mind, it starts from scratch;
- a market gets a limited number of ideas (one per bar of history it may learn from), fewer if
  almost nothing new is worth keeping, and is then left alone.

**Remembering.** Every idea ever tested is stored in one file, `workspace/brain.db`, failures
included. The brain uses it to skip ideas it has already tried, favour blocks and methods that
have worked, and carry lessons between markets. Back up that file: it is the brain. It is not
committed to git.

**Not fooling itself.** Test enough ideas and some will look brilliant by luck. So:

- The newest quarter of each market's history is sealed. The brain never learns from it, and
  the cut-off date never moves.
- The score ignores profit that comes from simply riding the market.
- An idea must beat *pure luck*: the brain repeats its whole search on four copies of the market
  where a coin decides whether each bar goes up or down. There is nothing to find there, so the
  best score it reaches is what luck can do. Anything below that never sees the sealed data.
- It must also have enough trades, survive small parameter changes and double costs, and work on
  most symbols.
- Each strategy sees the sealed data once, and a variation that moves like it (over 80% alike)
  cannot have another go. Every look lowers the confidence in *all* results, on every real market.
- A market gets three looks, and one more for every 60 new bars.
- Paper accounts only trade prices that did not exist when the strategy was invented. One that
  falls much further than it ever did in its history is closed.

| Status | Meaning |
|---|---|
| Validated | Passed everything, with 95% confidence after allowing for the number of looks |
| Promising | Did well on unseen data, but luck could still explain it. Worth following on paper |
| Idea | Good on development data only, which proves little |
| Failed | Did not hold up on unseen data, or no better than luck would among this many tries |
| Rejected | Too fragile to be worth a look |

## Does the judging work?

Measured on 22 December 2026:

| Data | Markets | Ideas tested | Holdout looks | Validated | Promising |
|---|---|---|---|---|---|
| Made up, pure noise (nothing to find) | 12 | 4,800 | 5 | 0 | 1 |
| Made up, with a planted edge | 6 | 2,400 | 18 | 13 | 5 |
| Real, chosen and studied by the autopilot | 6 | 15,908 | 3 | 0 | 1 |

It finds an edge when one exists and does not validate noise, though noise can still reach
"promising" now and then.

The real markets are the six the autopilot turns to by itself. It took about 15 minutes on a 4-core
machine, and then it rested:

| Market, daily bars | Ideas | Best score | Pure luck | Holdout looks |
|---|---|---|---|---|
| US stocks, bonds and gold | 2,200 | 0.75 | 0.78 | 0 |
| US stock sectors | 3,200 | 0.64 | 0.75 | 0 |
| Large cryptocurrencies | 2,308 | 1.32 | 1.23 | 3 |
| Country stock funds | 3,000 | 0.80 | 0.83 | 0 |
| Currency funds | 3,000 | 0.55 | 0.82 | 0 |
| Commodity funds | 2,200 | 0.51 | 0.91 | 0 |

In five of the six, the best idea was no better than luck, so the sealed data stayed closed. In crypto,
three ideas beat luck: two failed on unseen data and one came out "promising", at 75% confidence. Even
that flatters it. The first version of this program had already looked at the same period 7 times,
which a fresh workspace cannot know. Counting those, confidence is 38%.

That caution is earned. The first version had no luck test, and spent 14 looks on US ETFs and
cryptocurrencies. The ideas it examined typically scored 1.12 in development and 0.05 on unseen
data, and none was validated. Expect that: simple rules on well-known markets rarely hold up, and a
tool that said otherwise would be the one to worry about.

## Limits to know about

- Backtests are estimates. Fills assume the next bar's open plus a fixed cost (0.03% per fill for
  Yahoo, 0.12% for Binance; set your own with `--cost-bps`). Real fills can be worse.
- Position sizes may be fractional, idle cash earns nothing, and there is no leverage.
- Symbols you pick today are ones that survived, which flatters any backtest.
- The holdout guards against luck, not against markets changing. Follow a strategy on paper
  before trusting it. Nothing here is financial advice.
- The luck test measures the search, not the future. A strategy can beat luck and still stop working.
- Your browser turns speech into text for the Speak button. Some browsers, such as Chrome, send the
  recording to their own online service to do it. Typed text stays on your computer, unless you talk
  through Claude.
- Claude has read about how past markets behaved, sealed period included. A strategy you ask it to think
  up may pass the exam for that reason alone, so trust only its paper account. The autopilot's search
  never sees that period.
- Claude can misread you or a result. The pages of the app show the numbers themselves.
- Yahoo and Binance's public data feeds are free and unofficial, and may change or block access.

## Code

| File | Job |
|---|---|
| `tradebrain/strategy.py` | The strategy language: blocks, validation, plain-English descriptions |
| `tradebrain/backtest.py` | The engine, with pessimistic fill rules |
| `tradebrain/evaluate.py` | Scoring, robustness checks, the sealed holdout, luck adjustment |
| `tradebrain/brain.py` | Inventing, learning, and the research loop |
| `tradebrain/luck.py` | The coin-flip markets that show what luck can do |
| `tradebrain/autopilot.py` | Deciding what to do next, doing it, and the briefing |
| `tradebrain/assistant.py` | Understanding what you say, without Claude |
| `tradebrain/claude.py` | Talking through Claude: what it is told, and the tools it may use |
| `tradebrain/memory.py` | The SQLite memory |
| `tradebrain/workspace.py` | Markets, strategy reports, paper accounts |
| `tradebrain/data.py`, `indicators.py` | Prices and indicators |
| `tradebrain/server.py`, `web/index.html`, `cli.py` | The web app and command line |

To teach the brain a new building block, add one `Block` to the list in `strategy.py`. Run the
tests with `pip install -e ".[dev]" && pytest`.
