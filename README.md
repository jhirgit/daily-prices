# daily-prices

> **Visibility note (2026-09-01, backlog #15):** this repository is being taken **private**. Once it is, the raw
> `raw.githubusercontent.com` / jsDelivr URLs below stop working for anyone not logged in. The dashboard already
> reads through its same-origin proxy (`jr-dash` `/data/*`, behind Cloudflare Access); tooling on Jake's machine uses
> the local clone or `tools/jr_prices.py` (Access service token). Claude.ai chat cannot read this data directly any more.

A tiny daily job that records **open/high/low/close**, **adjusted close**, **volume**,
and a **delayed spot quote** for a watchlist of tickers into a **SQLite** database —
so you accumulate a price history for market analysis.

Data source: **Yahoo Finance** via [`yfinance`](https://github.com/ranaroussi/yfinance).

> On "Google Finance": Google retired its public Finance API years ago. The only
> sanctioned route to Google's numbers is the `GOOGLEFINANCE()` Sheets function,
> which is awkward to automate. Yahoo via `yfinance` gives equivalent OHLC + a
> ~15-min-delayed quote with no API key, so it's used here. Swapping the source
> later only means editing `process_ticker()` in `fetch_prices.py`.

## What it stores

**`daily_prices`** — one settled row per `(ticker, date)`:

| ticker | date | open | high | low | close | adj_close | volume | source | updated_at |
|--------|------|------|------|-----|-------|-----------|--------|--------|------------|

**`spot_quotes`** — one delayed snapshot per `(ticker, captured_at)`:

| ticker | captured_at | price | previous_close | currency | source |
|--------|-------------|-------|----------------|----------|--------|

`close` is the official daily close; `spot_quotes.price` is the (delayed) last
trade at the moment the job ran — distinct values while the market is open.

### Where the tables live: one logical `prices.db`, several files (2026-11-20)

The database used to be one file, `prices.db`; at 78.8 MB it was closing on
GitHub's 100 MB per-file limit. It is now split by date:

| File | Holds | Written by |
|---|---|---|
| `prices-live.db` | every row dated on or after the boundary (1 January of the current year), plus `pricedb_meta` | every scheduled run |
| `prices-archive-1.db` | rows before 2021-01-01 | a run whose dividend/split re-base reaches them, a backfill of old dates, the yearly roll |
| `prices-archive-2.db` | 2021-01-01 up to the boundary | the same |

Each file stores final values, exactly as the single file did — a plain date
split. A dividend re-base multiplies a ticker's whole history, so an archive part
is re-committed whenever a run re-bases a ticker it holds (about 15–20 commits a
month, measured 2026-11-20; git stores each as a small binary delta).

**Open it only through `pricedb.py`** (Node: `pricedb.js`, read-only). Pass the
logical path `prices.db` — every script's `--db` still means that — and
`daily_prices` / `spot_quotes` read exactly as the single table did:

```python
import pricedb
conn = pricedb.connect("prices.db", readonly=True)     # or connect() with no argument
conn.execute("SELECT date, close FROM daily_prices WHERE ticker='NVDA' ORDER BY date DESC LIMIT 5")
```

Writers use `pricedb.upsert_daily / insert_spot / rebase / set_adj`, which route
each row by date; `rebase` runs the same UPDATE on every file, so the numbers
are bit-for-bit what one file would hold. `test_pricedb.py` fails on any direct
`sqlite3.connect` of the price files outside the helper.

Housekeeping, all through the helper:

```powershell
python pricedb.py verify                    # files paired, rows inside their date ranges
python pricedb.py roll                      # each January: move the finished year into the archive
python pricedb.py sql "SELECT ..."          # a one-off read-only query
python tools/split_prices_db.py --rejoin    # rollback: rebuild one prices.db, verified
```

## Configure

Edit **`tickers.txt`** — one Yahoo symbol per line, `#` comments allowed:

```
SPY      # benchmark
NVDA
BRK-B    # use dashes, not dots
^GSPC    # an index
BTC-USD  # crypto
```

## Run locally

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1        # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
python fetch_prices.py
```

Creates / updates the price database in this folder (`prices-live.db`, and an
archive part for a backfill of old dates; a fresh folder gets one `prices.db`,
which `tools/split_prices_db.py` splits). Re-running the same day is safe —
daily bars upsert by `(ticker, date)`, and the lookback window backfills any
days the job missed (weekends, holidays, outages).

Custom paths:

```powershell
python fetch_prices.py --tickers mylist.txt --db C:\data\prices.db
```

## Technicals (`technicals.py`)

Computes regime-gated indicators from the stored daily bars and writes
`data/technicals.json` (~230KB) for the dashboard's Technicals tab. Pure
stdlib — no extra dependency beyond what `fetch_prices.py` already needs.

```powershell
python technicals.py            # writes data/technicals.json
python technicals.py --stdout   # print instead
python test_technicals.py       # test suite
```

It is built from two papers that disagree, and the disagreement is the design:

* **Chio 2022** (`arXiv:2206.12282`) — naked MACD(12,26,9) is close to a coin
  flip (win rate 0.37–0.41). Adding *price-pressure* information (RSI, MFI, or
  his volume-and-volatility indicator VPVMA) lifts it. But he never compares
  against buy-and-hold, across 2015–2021.
* **Hurwitz & Marwala 2011** (`arXiv:1110.3383`) — an indicator only works when
  its own assumption holds. MACD assumes a trend, RSI assumes a cycle, and those
  are mutually exclusive.

So the **regime is classified first** and the indicator family whose assumption
fails is muted rather than displayed, and **every strategy is scored against
buy-and-hold** over the same window.

### The regime gate is calibrated, not eyeballed

Thresholds come from a Monte Carlo against a random-walk null (20,000 paths,
90-session windows). Two results drove the design and are worth keeping in mind:

* `R² ≥ 0.50` is **worthless** as a trend test — **44.7% of pure random walks
  clear it**. The bar is set at `R² ≥ 0.85`, the p90 of the null.
* The **variance ratio does not detect cycles** at these horizons. A sinusoid is
  locally smooth, so cyclical data returns VR of 3.9–11.3 — far *above* 1, not
  below. VR is reported as a diagnostic only. What separates a cycle from a
  random walk is *smoothness*: a clean swing crosses its SMA20 ~4–6 times per
  100 sessions, a random walk chops across ~11 times.

The gate publishes its own error rates (`regime_error_rates`): ~10% of random
walks still get labelled trending, ~8% mean-reverting. Over 90 sessions a random
walk genuinely can look like a trend — that is a fact about markets, not a bug.

### Two corrections to Chio's printed VPVMA spec

Both look like typesetting errors and are documented in `vpvma()`:

* eq 4.2-6 writes `EMA(SVWMA * DV, s)` for the **long** leg, which would make it
  identical to the short leg. `LVWMA` is used.
* Table 8's sell rule repeats the buy rule's `VPVMA(t-1) <= VPVMAS(t-1)`; taken
  literally the strategy can never sell. Mirrored to `>=`.

### Returns use adjusted closes, fills use raw closes

Momentum and relative strength run on `adj_close` so dividend payers (the gold
sleeve) are not understated against non-payers (the semis). The backtest uses
raw `close`, because Chio's argument that "no one can buy at Adj Close" is right
for simulating fills — and wrong for comparing total return across names.

## How these jobs are scheduled

**The scheduler is not GitHub.** It is the `cron-dispatch` Cloudflare Worker in
the jr-dash repo, which sweeps every 10 minutes, works out which slots each job
owed in the trailing six hours, and `workflow_dispatch`es the ones it has not
already served. GitHub's own scheduled delivery is the weakest link in the whole
stack: it lost ~40% of intraday slots on a good day and stopped creating
scheduled runs entirely for 12h+ on 2026-08-27 while the workflows still read
`active`. `workflow_dispatch` has never failed.

| Job | Slot (UTC) | Dispatched by | GitHub cron |
|---|---|---|---|
| Intraday Prices | :03, :23 and :43 in market hours (Eastern), Mon–Fri | Worker | **none** (deleted 2026-09-13) |
| Overnight Snapshot | 11:30, Mon–Fri | Worker | **none** (deleted 2026-09-13) |
| Daily Prices | 22:00, Mon–Fri | Worker | gated fallback |
| Valuation Multiples | 22:50, Mon–Fri | Worker | **none** |
| Weekly Insiders | 13:00, Sat | Worker | fallback |

The two deleted crons were not free redundancy. Intraday's delivered 12% of its
slots at a median 17–27 min late and kept delivering *after the bell* (20:07,
21:44, 23:26 UTC), each run overwriting the frozen pre-close mark the job is
designed to leave. Overnight's ran a median **221 minutes** late, replacing the
pre-open board with a mid-session one every weekday. Between them they produced
nearly all of the `_alert-failure` noise and most of the rebase conflicts.

`daily-prices.yml` keeps `0 22` because a missed close is the one slot the
SPEC-56 loop reads at 22:35 — but its first step now exits 0 and skips the whole
workflow when `data/latest.json` already carries the session of the most recent 22:00
UTC slot (`fallback_guard.py`), however late GitHub delivers it, so it only does work
when the Worker did not. No run stores a bar dated today before 16:15 ET
(`fetch_prices.drop_unfinished`; crypto, FX and futures excepted), and the run fails
without committing when SPY or more than 20% of the names could not be fetched; the
Worker then dispatches the close again, twice at most. The last job writes
`data/health.json` (`health.py`): what is stale, what failed, which stored Yahoo closes
differ from Finnhub's previous close by more than 0.5%, and `stale_after`, the instant
past which that file is itself overdue. `weekly-insiders.yml` keeps its Saturday cron
because nothing else pushes that day, so a late delivery overwrites nothing.

Run a slot by hand at any time:

```
gh workflow run overnight.yml --repo jhirgit/daily-prices
```

Is the Worker awake?

```
curl -s https://jr-cron-dispatch.jakeradencom.workers.dev/heartbeat | jq
```

`swept_at` should be within ten minutes; `last`/`slot`/`result` report each
logical schedule's most recent dispatch, and `lastfail` survives a later
success. Full contract: `cron-dispatch/README.md` in the jr-dash repo.

### Enabling the daily job in a fresh fork

`.github/workflows/daily-prices.yml` runs the script at **22:00 UTC on weekdays**
and commits the updated price files (`prices-live.db`, and any `prices-archive-N.db`
a run had to touch) back to the repo. To enable it:

1. Push **this folder as the repository root** (the workflow expects
   `fetch_prices.py` and `requirements.txt` at the root, and GitHub only runs
   workflows from `.github/workflows/` at the repo root):
   ```powershell
   cd daily-prices
   git init
   git add .
   git commit -m "Initial commit: daily price fetcher"
   git branch -M main
   git remote add origin https://github.com/<you>/daily-prices.git
   git push -u origin main
   ```
2. In the repo: **Settings -> Actions -> General -> Workflow permissions ->**
   enable **Read and write permissions** (lets the job push the updated DB).
3. **Actions** tab -> **Daily Prices** -> **Run workflow** to test immediately
   (don't wait for the cron). The scheduled run then fires each weekday.

To change *when* a job runs, edit the `SCHEDULES` table in
`cron-dispatch/src/index.js` (jr-dash) — not the `cron:` lines here, which are
fallbacks. Both are **UTC**, and both encode EDT market hours: from 2026-11-01
the last intraday slot lands 87 minutes before the close until the window is
moved to 14–20.

## Ask Claude about your prices

Two ways to make this data available to Claude.ai chat:

**1. Public URLs (simplest).** If this repo is **public**, the pipeline also
writes text exports under [`data/`](data/) that Claude can fetch directly — paste
a raw link into a chat and ask away. No server, no auth. See
[`data/README.md`](data/README.md).

```
Read https://raw.githubusercontent.com/jhirgit/daily-prices/main/data/latest.json
and tell me how NVDA and AMD are doing.
```

Generate the exports locally with `python export_data.py` (writes `data/`).

**2. MCP connector.** `mcp_server.py` exposes the database to Claude.ai (or
Claude Desktop) as a read-only [MCP](https://modelcontextprotocol.io) connector
with query tools, so you can ask *"how did NVDA do this week?"* and Claude
queries `prices.db`. It also has a live `get_intraday_quotes` tool that fetches
current delayed prices for a batch of tickers on demand (bypassing the DB), so
Claude can answer *"where is my watchlist trading right now?"*. Needs hosting;
see **[MCP.md](MCP.md)**.

```bash
pip install -r requirements-mcp.txt
export MCP_AUTH_TOKEN="$(python -c 'import secrets; print(secrets.token_urlsafe(32))')"
python mcp_server.py --port 8000      # streamable HTTP at /<token>/mcp, for Claude.ai
```

**Intraday, no hosting.** In a Claude Code / cowork shell (or by hand) you can
pull a batch of live quotes with the standalone CLI — no server required:

```bash
python intraday.py NVDA AMD SMH ^SOX --compact
python intraday.py --tickers-file tickers.txt        # whole watchlist, JSON
```

## On-demand intraday service (GitHub Actions + Finnhub)

For real-time quotes without hosting anything: the **Intraday Prices** workflow
(`.github/workflows/intraday-prices.yml`) is dispatched every 20 minutes during
US market hours — at :03, :23 and :43, 09:03–15:43 Eastern on weekdays, by the cron-dispatch
Worker (fetching the Finnhub-compatible watchlist symbols) — and is also
a `workflow_dispatch` that anyone with repo access (including a Claude/Cowork
session) can trigger with a comma-separated ticker list — leave the input empty
to fetch the watchlist. It fetches live quotes from
[Finnhub](https://finnhub.io/) via `scripts/fetch_intraday.py` (stdlib only, no
dependencies), then commits the result back to `main`:

- `data/intraday.json` — the latest snapshot, also served as a plain JSON
  endpoint: `https://raw.githubusercontent.com/jhirgit/daily-prices/main/data/intraday.json`
  (`data/latest.json` stays owned by the nightly daily-close export)
- `data/history/<stamp>.json` — a timestamped copy per run (pruned to the
  newest 20; older snapshots remain in git history)
- a Markdown price table in the workflow run's job summary

Setup (one time): add a Finnhub token as repo secret **`FINNHUB_API_KEY`**
(Settings -> Secrets and variables -> Actions).

Trigger it from the UI (Actions -> Intraday Prices -> Run workflow) or the CLI:

```bash
gh workflow run "Intraday Prices" -f tickers=AAPL,MSFT,NVDA
```

Caveats: outside US market hours Finnhub returns the last close (`price` ==
`prev_close` is expected, not a bug); unknown symbols land in the `errors`
array; the free tier allows 60 req/min, so the script sleeps 1s per ticker.

## News on covered names (`news.py`)

`news.py` fetches Finnhub **`/company-news`** for every name in `tickers.txt` on the
same `FINNHUB_API_KEY` secret and writes **`data/news.json`** — the last **36 hours**,
deduped on url, newest first, capped at 25 items per name. It runs as a second step of
the **Overnight Snapshot** workflow (11:30 UTC weekdays) and is committed beside
`data/overnight.json`. SPEC-83 phase 1: the morning missive is written by a cloud
routine that may cite *only* what is in this file, so the file is the guard.

```
{"generated_at": "...Z", "window_h": 36, "source": "finnhub company-news", "count": 141,
 "names": {"NVDA": [{"t": "...Z", "headline": "...", "source": "Reuters",
                     "url": "https://...", "summary": "..."}]},
 "empty": ["AXTI", ...],
 "unavailable": [{"ticker": "000660.KS", "why": "HTTP 403"}, ...]}
```

`empty` (served, nothing in the window) and `unavailable` (the API cannot serve it —
indices, futures and crypto pairs are skipped without a request; foreign listings are
attempted and report what they return) are deliberately different facts: "no news" and
"no feed" are not the same sentence in a missive. The news step is `continue-on-error`
— an outage must never cost the overnight board. Tests: `python test_news.py` (no
network).

## Sector-ladder holdings and contributions (`rotation_members.py`)

jr-dash SPEC-86 part A. For every row of the Technicals sector ladder (`regime.REG_ETFS`,
80 rows) it writes **`data/rotation_members.json`**: the row's holdings with weights, each
holding's own return over the ladder's windows (5, 21, 63 and 126 sessions), its
**contribution** to the row's return in each window, a rest-of-fund line, and participation
(share of weight up, number up, top-3 concentration). The board's row expansion reads it.

- **The row's return is never recomputed.** It is read from `data/technicals.json`, the
  exact number on screen, and the rest-of-fund line is `R - sum(contributions)`, so every
  column adds up to the ladder. The rest line therefore also carries unlisted holdings,
  holdings with no price, and any rebalancing inside the window.
- **Holdings tiers**, recorded per row: `basket` (the REG_ETFS members, equal weight,
  exact), `trust` (SLV, one line), `issuer_full` (State Street's daily holdings file for the
  SPDR funds), and `top10` (Yahoo's `funds_data.top_holdings` for everything else). Yahoo
  does not date its list, so a `top10` row's `holdings_asof` is the fetch date. iShares
  holdings downloads were tried and now return an HTML page, so those rows stay on `top10`.
- **Contributions:** ETF start weights are backed out of today's, `w0 = w(1+R)/(1+r)`, and
  `c = w0 * r`. Basket members are attributed buy-and-hold, `c = r / n` with n the members
  priced at the window start, so every line is its weight times its own return; the basket's
  own return minus those lines is its rest line with `kind: "rebalancing"`, what the daily
  reset added or cost. Foreign listings are converted to USD with Yahoo's `<CCY>USD=X`.
- **Top-3 concentration** is null unless the row moved more than one standard deviation in
  the window, because a small move cannot be attributed.
- **Resilience:** a row whose holdings fetch fails keeps yesterday's holdings (with their
  old date) and says so in `errors`. The workflow step is `continue-on-error` with a
  timeout, so it can never stop the prices committing.

- **What is in the rest line (`rest.drivers`).** `rest.c` stays `R - sum(listed)`, so the
  columns still add up to the ladder, and `rest.drivers` splits it into `names` and an `other`
  line that add back to it in every window:
  - `source: "sec_nport"` on a Yahoo top-10 row: the fund's latest public SEC N-PORT filing
    (every security, weighted as of the filing's period end). The lines the listed ten do
    not cover are mapped to Yahoo symbols by ISIN (Yahoo's own lookup, cached) and kept only
    when the symbol's close on the filing date is within 15 percent of the filing's own value
    per share. The heaviest 60 per fund are priced; their filing weights are drifted to today
    with their own return against the fund's, then backed out per window like the listed
    lines. Every priced name is in `names` (`show`, 15, are listed first and the board's
    "show all" lists the others); `other` is what no name explains: the unpriced names, with
    their weight, and whatever the method gets wrong. `breadth[k]` = how many of the names
    rose over window k and their share of those names' weight.
  - `source: "rebalance"` on a SPDR S&P Select Industry row (XBI, XPH, KRE and the rest:
    modified equal weight, reset after the close on the third Friday of Mar/Jun/Sep/Dec).
    One set of start weights backed out across a reset misattributes the move, so each
    quarter is attributed from its own book: the issuer file for this quarter, the fund's
    own quarter-end N-PORT (about eight sessions after each reset) for earlier ones. Each
    name's figure is that contribution minus its line above; a name that left the fund at a
    reset is flagged `gone`. A listed name carries only `t` and `c` (its name, weight and own
    return are its line above); a gone one carries its own.
  - The filings are cached in **`data/rotation_deep_holdings.json`** (committed; one security
    per line, guard-clean). A fund's filings are listed once a week and a document is
    downloaded once, so most days make no EDGAR call; the weekly check is about 60 listing
    calls plus one download per new filing (about 150 when every fund has one), all through
    `fetch_insiders.get` (its User-Agent, its 0.12s pacing). A fund SEC's
    `company_tickers_mf.json` does not list (SILJ, DRAM on 2026-09-25) keeps the plain rest
    line and says why in `errors`.

Run `python rotation_members.py` (network, about 5 minutes: some 900 rest-line names are
priced after the listed ones). Tests: `python test_rotation_members.py` (no network).

### Deeper books, the row's shape, and vehicle composites (B1, 2026-11-20)

- `rotation_members.py` reads every line, daily, for 6 more rows from the issuers' own files
  (First Trust CIBR FDN GRID, Amplify HACK SILJ, Invesco QQQ; `ISSUER_FUNDS`, one entry per issuer
  to switch it off). Global X is switched off (`ISSUER_OFF`): its file forbids reproduction,
  redistribution and derivative works, and this repo is public; its 8 rows stay on top 10 + N-PORT.
  It also adds the one-year window `r252`, each line's position against its own 50/200-session
  average, and a per-row `shape` block (concentration, trend breadth, who moved it). iShares,
  VanEck and WisdomTree block a plain client and stay on Yahoo's top 10 plus SEC N-PORT.
- `basket_fundamentals.py` (daily, after it) writes **`data/rotation_fundamentals.json`**:
  look-through P/E, EV/sales, growth, margins and leverage per row from each company's own SEC
  filings, shown only where covered companies make up at least 70% of the row's weight. Its
  company store is **`data/basket_companies.json`** (committed). Tests:
  `python test_basket_fundamentals.py` (no network). Schemas: `data/README.md`.

## International ladders and their currency split (`regime.py`, `intl_fx.py`, 2026-12-07)

`regime.py` emits two more ladders, each ranked only against itself:
`intl_ladder` (whole-market, developed/emerging size and style, and regional
funds; `REG_INTL`) and `country_ladder` (single-country funds; `REG_COUNTRY`),
with their one-year maps `*_r252`. Every row is a US-listed fund priced in
dollars, so the ranking is on the dollar return.

Beside each ladder, `intl_ladder_fx` / `country_ladder_fx` split each row's
return into the currency move and the local-currency return:
`local = (1 + dollar return) / (1 + currency return) - 1`, the currency
being Yahoo's `XXXUSD=X` (dollars per unit) on the same SPY-session axis as
the fund. A single-country fund uses its one currency; a multi-country fund a
basket weighted by the currency of its stock holdings in its latest SEC
N-PORT filing. A line priced in US or Hong Kong dollars counts in the currency
of the economy the company sits in (`intl_fx.line_ccy`): a company in China in
renminbi (onshore rate), a receipt of a Brazilian bank in reals, an offshore
holding company (Cayman, Bermuda, Luxembourg...) by the dated hand-kept
`ISSUER_HOME` list, MCHI's whole book in renminbi; a US company stays in
dollars. `data/intl_fx_weights.json` holds those weights; `python intl_fx.py
--refresh` updates it (the daily job runs it; EDGAR is asked at most weekly
per fund) with an atomic write, and a filing that parses to too few lines or
fails the coverage rule never replaces good weights (the error is kept on the
fund and `health.py` warns; it also warns at 150 days from the filing period).
Weights older than 200 days from the filing period, dated after the panel's
last session, or covering under 90% of a fund's book, give no figure rather
than a stale one. The exchange rates are cleaned first (`intl_fx.fx_panel`):
fixed-rate currencies (SAR, AED, QAR, BHD, OMR) use the stated rate, HKD is
kept inside 7.75-7.85, and a one-session move over 8% that the next session
takes back is replaced by the previous close; `intl_fx_filter` in the payload
lists every replacement. The 25 exchange rates added for this are
`technicals.INPUT_ONLY`: price inputs, no technicals row. Display only; tests
in `test_intl_fx.py`.

## Sector-ladder correlation (`rotation_corr.py`)

How the ladder's sleeves move together, for the jr-dash Macro tab. Daily, after `rotation_phase.py`;
reads `prices.db` only (no network) and writes **`data/rotation_corr.json`**:

- `tickers` — every ladder row (`regime.REG_ETFS`, baskets as the ladder's own basket index), then the
  benchmarks that are not rows (`BENCH`: TLT, HYG, GLD, UUP, BTC-USD).
- `corr["63"|"252"]` — Pearson correlation of daily returns, lower triangle (row *i* holds *i* values);
  `vol[...]` — annualised volatility per ticker. Annualised covariance is `corr × vol_i × vol_j`.
- `rows[T]` — the six most and least correlated non-twin sleeves, correlation / beta / R² against each
  benchmark, and `roll`: the 63-session correlation with SPY, QQQ, IWM, TLT and with the rest of the
  field, one point a week over three years.
- `roll` — the field's mean pairwise correlation and the share of variance on the first principal
  component, same grid. A point from before 90% of today's field had history is null.

A pair with under 80% of the window in common is null, never a number. Display only.
Tests: `python test_rotation_corr.py` (no network).

## Seller exhaustion (`exhaustion.py`)

Breadth-washout readings for three universes, and an honest backtest of what followed past
clusters. Daily, after `rotation_corr.py`; reads `prices.db` only (no network, a few seconds) and
writes **`data/exhaustion.json`**. Settled closes only.

- Universes: `coverage` (every US-listed single stock in `tickers.txt`, proxy SPY), `semis` (the
  single stocks `technicals.GROUP_PROXY` maps to SMH, proxy SMH), `market` (the ladder's GICS
  sector/industry ETF rows, one per twin group, proxy SPY; history backfilled to 2016-08 on
  2026-11-17, so it has a test period from 2019 like the stock universes).
- `universes[k].today[...]` — per capitulation reading: `value`, an expanding-window `pctile`
  (high = more exhausted), `pctile_obs`/`pctile_since`, and `extreme` under the fixed rule in
  `thresholds`. Plus `divergence`, `thrust`, `ftd` (fired, last_fired). `capitulation_count` /
  `capitulation_on`, `turn_signals` (last 10 sessions), `history` (last 252 sessions).
- `backtest.universes[k]` — `unconditional`, `naive_dd10` (proxy 10% under its 252-day high),
  `capitulation` (one entry per K = 2..11), `turn`; every cell has `n` and a `verdict`
  ("too few to conclude" under 10 episodes). `backtest.read` is the plain-English conclusion printed on the
  card (no statistics jargon or advice words; `--check` enforces it), and `backtest.read_detail`
  keeps the full statistical wording.
- `vix` — market-wide context from `^VIX`, `^VIX9D`, `^VIX3M` (added to `tickers.txt` 2026-11-17),
  never counted in a universe's `capitulation_count`. `vix.today`: `vix`, `vix9d`, `vix3m`,
  `ratio_1m_3m` (VIX/VIX3M), `ratio_9d_1m` (VIX9D/VIX), each `{value, pctile, pctile_obs,
  pctile_since}` with high = more fear; `inverted` (VIX/VIX3M > 1.0), `days_inverted` (current run),
  `uninverted_within_10`, `last_inverted`, `last_uninversion`. `vix.history`: last 252 sessions of
  `d`, `vix`, `ratio_1m_3m`. `backtest.vix`: `inverted`, `uninverted` and `cap3_inverted[universe]`
  (capitulation K>=3 on an inverted session), each `{start, end, unconditional, naive_dd10, events}`
  on SPY and SMH. The whole block is absent when any of the three series is missing, and `--check`
  accepts that.
- `universes[k].turn` and `vix.turn` (2026-11-19) — each turn signal's LAST fire and whether it is
  still standing: `{last_fired, status, failed_on, sessions_since, ref_low}` per signal, `status` one of
  `not_fired`, `intact`, `failed`, `lasted` (`unknown` only when no reference low exists), plus the
  universe's `index_now`. Intact: the equal-weight index has not closed below its lowest close of the 20
  sessions up to and including the signal date (`ref_low`); failed on the first such close; `lasted`
  after 60 sessions with no failure. The VIX un-inversion (`uninversion`) fails on the curve's next
  inversion. Signals: `thrust`, `ftd`, `divergence` and `upvol90` (a 90% up-volume day within 10
  sessions after a capitulation count of 3 or more; not added to `turn_signals`).
  `backtest.universes[k].stand` and `backtest.vix.stand` count, over each group's full history, how
  many de-clustered episodes were still intact 20 and 60 sessions later and the median forward return
  of the proxy against any day; `backtest.stand_read` says it in plain English. Both blocks are
  optional for `--check`, so a file from the older code still passes.

The thresholds were fixed before the backtest was run; do not tune them against it.
Put/call ratios and fund flows are not included: Cboe's current daily statistics endpoint refused
plain requests (403) and its free CSV archive ends in 2019; daily fund-flow data is paid.
`python exhaustion.py --check` validates an existing file. Tests: `python test_exhaustion.py`.

## Event views (`event_view.py`)

A fixed list of tickers measured against dated reference closes, for a jr-dash Technicals card
(2026-12-01: "AI names since the Nvidia leadership events"). Daily, after `exhaustion.py`; reads
`prices.db` only (no network, about a second) and writes **`data/event_view.json`**.

- The definition is data: **`event_views.json`** lists each view's title, caption, row groups and
  labels, `high_weeks`, and the reference columns `{key, date, head, sub, note}`. A new view or a
  moved date is an edit there, not code.
- Per ticker: `first` (first date of history), `last` and `prev` settled closes `{d, c}`,
  `refs[key]` = the settled close on or before the reference date `{d, c}` (`d` is the session
  used), or `{d: null, c: null, why}` when the history starts later, and `high` = the highest close
  of the trailing `high_weeks` weeks `{c, d, since, weeks, short}` (`short` when the history is
  shorter than the window). A ticker with no history is `{why}`.
- Closes are the stored split-adjusted `close` (technicals.py's level series), not dividend-adjusted.
  The board computes the distances itself, from the live quote when one is fresh.

`python event_view.py --check` validates an existing file. Tests: `python test_event_view.py`.

## Sector-ladder phase, thesis checks and evidence (`rotation_phase.py`, `rotation_evidence.py`)

jr-dash SPEC-86 parts B-D. **`rotation_theses.py`** is the per-row table as data: for each of the
63 primary rows, what its trend is a bet on, three to six row-specific checks (a driver, a ratio,
the curve, a level, holdings concentration / split / participation) with an expected sign, and
its own topping- and bottoming-side words. Twins inherit their primary's checks through
`regime.REG_ETFS` `grp`. Changing a row's checks is a one-line edit there.

- **`rotation_phase.py` (daily, after `rotation_members.py`)** writes
  **`data/rotation_phase.json`** for all 80 rows: the phase (one of nine labels from the row's
  own 126d log-price t-stat, 21/63/126d paces, acceleration in its own volatility, the 50d mean
  and the 63d high/low structure), each check's status (direction-aware, dead zone = half the
  measure's own window volatility), and a one-sentence read. Row closes come from `prices.db`;
  check inputs `prices.db` does not hold (futures, yields, FX, a few ETFs) come from one batched
  Yahoo download and are **not** added to `tickers.txt`. Holdings checks read
  `data/rotation_members.json` and say `n/a` without it.
- **`rotation_evidence.py` (on demand)** re-walks the same functions over Yahoo history from
  1998 (cached, gitignored, in `data/cache/`) and writes **`data/rotation_evidence.json`**: per
  phase label the episodes, persistence and median forward 63d return relative to SPY; per check
  kind x family whether confirming vs diverging was followed by different relative returns (two
  block-bootstrap intervals; `edge` only when both exclude 0 in the thesis direction with >= 20
  episodes a side, else `descriptive`). Holdings checks cannot be calibrated and say so. It
  re-proves no look-ahead on a real row every run. Re-run it when the thesis table changes.
- **The words are states, not forecasts.** No generated sentence uses buy, sell, should, will,
  likely, target or recommend; the tests enforce it on every row.

Run `python rotation_evidence.py` (first run downloads about 130 series; later runs reuse the
cache, `--refresh` re-downloads), then `python rotation_phase.py` (`--no-fetch` skips Yahoo).
Tests: `python test_rotation_phase.py` (no network).

## AI-hardware thesis gauge (`thesis_gauge.py`)

Two dials and a quadrant, recomputed in the daily EOD job straight after the
export step (where `technicals.py` runs), written to `data/thesis_gauge.json`.

```
python thesis_gauge.py            # writes data/thesis_gauge.json
python thesis_gauge.py --stdout   # print instead
python test_thesis_gauge.py       # offline tests
```

- **Demand dial:** SMH and SOXX vs SPY (21d, 63d), the OPTICS and POWERSEMI
  baskets vs SPY, memory (MU, DRAM) vs SMH, a semi-equipment basket vs SMH, and
  the share of a fixed AI-hardware list above its 50-day average.
- **Financing dial:** the NEOCLOUD basket vs the HYPERSCALE basket, CRWV and ORCL
  vs SPY, HYG vs IEF, the 10-year yield level and its 21d change, and the
  NEOCLOUD basket's drawdown from its 63d high.
- Each input is z-scored against its own trailing 252 sessions, sign-aligned so
  + = healthy, clipped at 3; a dial is the mean of its available scores (3
  needed). Quadrants: A demand up / financing open, B demand up / financing
  tightening, C both down, D demand down / financing open. A dial inside the
  neutral band (0.25) puts the day on an edge (`zone` = A/B, B/C, C/D, A/D or
  center).
- Every input is a **market proxy**. Hard-data events (capex guides, memory
  contract prices) enter only through `thesis_gauge.combine(market_z, events)`,
  called by a private consumer; this repo never reads them.
- `evidence`: label persistence and forward 21/63-session SMH returns by
  quadrant, with days and episodes. With about two years of history no label
  earns an edge, and the payload says so: the quadrants are states, not
  forecasts.

## Valuation multiples (`fundamentals.py`, `valuation.py`)

jr-dash's Name tab "Valuation multiples" section (SPEC-78 amendment, 2026-11-04). Workflow
`valuation.yml`, dispatched by cron-dispatch weekdays at 22:50 UTC (after Daily Prices).
Stdlib only.

```
python fundamentals.py              # SEC companyfacts -> data/fundamentals.json (network, <= 5 req/s)
python fundamentals.py --offline    # from the gitignored cache in data/cache/sec
python valuation.py                 # -> data/valuation.json + data/valuation_history.json
python valuation.py --at GOOGL=285.16 --show GOOGL   # a one-name check at a quoted price, writes nothing
python test_fundamentals.py         # offline tests
```

- **Fundamentals** (`fundamentals.py`, `sec_facts.py`). Every operating company in `tickers.txt`
  plus every peer in `data/peers.json` that has a CIK in `data/cik_map.json` (`CIK_OVERRIDE` pins
  a symbol whose SEC map entry is a different company: GOLD -> Barrick). Quarterly values are
  reported 3-month facts or derived (a longer period minus the same-start period one quarter
  shorter: Q4 = FY - 9M, and every 10-Q cash-flow quarter). TTM = the FY fact at a fiscal year
  end, else four consecutive quarters. A restated period keeps the LATEST filing's value; its
  `known` date is the FIRST filing that carried it. D&A is one combined tag or depreciation +
  intangibles amortization, picked per company and recorded in `da_method` (amortization tagged
  for only 2-3 quarters is annualised and flagged `da_partial`). No operating-income line: pretax
  + interest, flagged `oi_proxy`. Cash = cash + short-term marketable securities. Capex includes
  capitalized software (`PaymentsToDevelopSoftware`) when tagged.
- **Debt is never defaulted to zero** (coordinator review 2026-11-04: ORCL had been valued with
  debt = 0 and flagged on it). `DEBT_CHAIN`, best first, at each balance-sheet date:
  LongTermDebtNoncurrent + current | LongTermDebt | LongTermNotesPayable + NotesPayableCurrent |
  DebtLongtermAndShorttermCombinedAmount | convertible notes | DebtInstrumentCarryingAmount, plus
  CP/short-term borrowings where not included; the tag is recorded in `debt_src`. No tag at that
  date: the newest earlier balance sheet within 200 days, labelled `debt_asof` (EV multiples
  partial). Zero only if the filer never tagged debt or every debt tag it ever used reads zero
  ("no debt reported"); otherwise `debt_why` and EV multiples are n/a. A revolver or short-term
  borrowings alone are never taken as total debt. `DEBT_OVERRIDE` takes hand values read from the
  filing (form, accession, balance-sheet date and the line items summed; all borrowings at carrying
  amount, leases excluded) and is labelled "debt from filing (hand-entered)". It applies at its own
  balance-sheet date; at a later quarter it is an earlier balance sheet (`debt_asof`, partial, never
  flagged). Entries (2026-11-04): CAT (XBRL left out long-term debt due within one year), HUBS (no
  borrowings: 0, cited), ZS (2028 convertible notes).
- **Peer sets for precious metals** are explicit overrides: royalty/streaming companies (FNV, WPM,
  RGLD, TFPM) are compared only with each other, miners only with miners.
- **Partial inputs never flag.** A metric is shown with its reason and kept out of every flag and peer
  median when: its debt is from an earlier balance sheet; D&A is partly tagged (EV/EBITDA); EBIT is
  the pretax proxy; net income exceeds 1.5x operating income or is positive on an operating loss (P/E:
  investment gains, not earnings power); or the TTM rise in contract liabilities exceeds half of CFO
  (P/FCF, FCF yield: customer advances, not free cash flow). A history point with unknown debt has no
  EV value; it is dropped, never zero-filled.
- **Shares** are point-in-time per filing: dei cover (classes summed), else us-gaap
  CommonStockSharesOutstanding, else the weighted-average diluted count. Because prices.db closes
  are split-adjusted, shares are put on today's basis: a step in the count by a split ratio (2x-50x
  or the inverse) is a split ONLY if the filer restated an earlier period's share count or EPS by
  the same ratio. Mergers, IPOs and buybacks never restate, so they never rescale history (3-for-2
  is excluded outright: on this universe every 1.5x step was a merger). A mis-scaled filing (more
  than 3x off its neighbours) is dropped.
- **Honest n/a.** Banks/insurers get P/E and P/B only (no EBITDA, no EV). ETFs, trusts, indices,
  FX and crypto, foreign listings without SEC filings, and listings with fewer than four quarters
  of XBRL revenue each say why. 20-F/40-F filers file statements once a year (quarters go on 6-K,
  which has no XBRL); statements more than 400 days old are shown and never flagged. Non-USD
  filers convert at the session's `<CCY>USD=X` close from prices.db (the FX block in
  `tickers.txt`); until it is backfilled the name says "FX history pending".
- **Multiples** (`valuation.py`), daily from each name's closes: P/E (TTM), P/S, EV/S, EV/EBITDA,
  EV/EBIT, P/FCF, FCF yield, P/B. Forward P/E is n/a: the DCF street blocks carry targets, not EPS.
  A quarter applies from its `known` date and the share count from its filing date - no look-ahead.
  Above 150x (100x for sales/book) a multiple is "denominator near zero", n/m.
- **Stats and flags.** Per metric: own 5-year median, percentile and z-score (only with 24+ months
  of values, else "short history (N months)"), peer median from peers current on both price and
  statements, premium/discount, and EV/EBITDA per point of revenue growth vs peers. The thresholds
  are one constants block, `THRESHOLDS`, copied into the payload. Every kind needs at least
  `min_agree` (2) evaluable, non-partial core multiples agreeing; fewer, and the name gets no flag. Kinds: OPPORTUNITY (cheap vs own
  history AND peers on 2+ core metrics, revenue growing and operating margin not down > 2 pts),
  VALUE-TRAP WATCH (same, fundamentals deteriorating), STRETCHED (rich vs both), DISLOCATION
  (2+ core metrics beyond the 10th/90th percentile or 1.5 sd of own history, same side). Those four
  are the only flags. A gap to peers on its own is NOT a flag (Jake, 2026-11-04): it is often
  business mix, so it is shown in the multiples table ("cheap/rich vs peers", the gap) and the peer
  table as information, and never reaches the cross-name list or a name's flag line. The words are
  states; the tests refuse buy/sell/should/will/target/recommend. Flags never move an anchor.
- **Peers** (`data/peers.json`, hand-editable): `overrides` win; otherwise up to 6 names from the
  same `tickers.txt` section, nearest by market cap. A peer with no prices yet is "price history
  pending" and out of every median.

## Options flow (`options_flow.py`)

A once-a-day chain snapshot for every optionable name in `tickers.txt`, over the
**three nearest monthly expiries** (nearest three of any kind if a name lists
fewer than three monthlies). SPEC-62 phase 1. Source is **yfinance** — the same
OPRA end-of-day figures a brokerage API returns, but a brokerage token grants
account read, expires every few days behind an interactive browser login, and
carries no per-contract IV, none of which survives an unattended job in a
**public** repo.

**Read this first:** a daily snapshot is *positioning arithmetic, not flow*. It
cannot see the trade tape, the aggressor side, or whether a print opened or
closed a position — so it never says "bullish sweep". Open interest is the prior
session's OCC figure; volume is the session's own. Display-only, confidence LOW
to MODERATE, alert-never-action.

### Artifacts

| File | What it is |
|---|---|
| `data/options_flow.json` | the snapshot: one row per name, ~205 KB at 217 names |
| `data/options_iv_hist.json` | the IV history: one `iv30` float per name per session, self-capping at 252 |
| `data/options_oi_state.json` | carry-forward state: each name's 12 largest-OI contracts, read back next run for `d_oi`; overwritten every run |

```
{"generated_at": <utc>, "as_of": <session>, "source": "yfinance", "expiries": 3,
 "thresholds": {...}, "iv_history": "options_iv_hist.json", "oi_state": "options_oi_state.json",
 "universe_n": 195, "count": 195, "elapsed_s": 69.8,
 "skipped": {"BTC-USD": "crypto", "IFNNY": "no listed options"},
 "names": {"NVDA": {
    "spot":, "n":,                              # contracts across the 3 expiries
    "cv":, "pv":, "pc_vol":,                    # call/put volume and the skew
    "coi":, "poi":, "pc_oi":,                   # call/put open interest and the skew
    "d_coi":, "d_poi":,                         # day-over-day OI change
    "voloi_max":, "voloi_max_c":,               # largest vol/OI and its contract
    "iv30":, "iv60":, "kink":,                  # vol POINTS (41.2 == 41.2%)
    "iv_rank":, "iv_pct":, "iv_rank_n":, "iv_state":,
    "kink_event": {"date":, "estimated":},      # the print the kink is pricing, if known
    "n_unusual":, "flags": [],
    "top": [{"s","t","e","k","v","oi","iv","px","n","d_oi"}]}}} # 5 by premium notional
# options_oi_state.json: {"names": {"NVDA": {"<contract>": <oi>, ...}}}  # 12 largest, the carried state
```

### The signals

| Signal | Definition | Flag |
|---|---|---|
| **vol/OI** | `volume / open interest`, **null** when OI is 0 — never `0`, never `inf` | — |
| **premium notional** | `volume x 100 x mid` (mid when the book is two-sided, else last) | — |
| **UNUSUAL** | `vol/OI > 3` **AND** `volume > 500` **AND** `notional > $1M` — all three ANDed | `UNUSUAL` |
| **P/C skew** | `pc_vol = put volume / call volume`, likewise `pc_oi` | `SKEW` when `> 1.5` or `< 0.40` **and** total volume `> 1,000` |
| **OI delta** | `d_coi` / `d_poi` against yesterday's artifact, plus `d_oi` per contract on the 12 largest-OI contracts carried forward | — |
| **IV rank** | `(iv30 - min) / (max - min)` over the trailing history, plus `iv_pct`, the share of days below | `IV-HIGH` `> 0.8`, `IV-LOW` `< 0.2`, **only once `iv_state` is `full`** |
| **Term kink** | `iv30 - iv60` in vol points, cross-referenced against `data/earnings_dates.json` | `EVENT` when `> +5` |

The three legs of **UNUSUAL** are ANDed for a reason. The ratio alone fires
constantly on illiquid far-OTM strikes where open interest is single digits; the
500-contract floor removes single prints, and the $1M premium floor removes penny
lottery tickets that clear a ratio test trivially. `3x` rather than the `2x`
retail screens use keeps the false-positive rate low across a 195-name universe
scanned unattended.

### How to read a flag

- **`UNUSUAL`** — at least one contract traded more today than its entire
  standing open interest, in size, for real money. That is *new positioning
  rather than churn*. It does **not** say which way, or by whom. Open the `top`
  list and look at the strike and the expiry before drawing any conclusion.
- **`SKEW`** — the day's volume ran heavily one-sided. On an index ETF this is
  usually hedging, not a view; on a single name it is worth a glance.
- **`EVENT`** — the front expiry is pricing something the back expiry is not.
  If `kink_event` is populated, that something is a scheduled print and the flag
  is *explained, not interesting*. If it is `null`, nobody here knows what the
  front month is worried about.
- **`IV-HIGH` / `IV-LOW`** — the name's own 30-day vol against its own trailing
  year. Never against another name's.
- **A blank `iv_rank` is not a zero.** `iv_state` says why: `null` below 60
  sessions of history, `provisional` from 60 to 251, `full` at 252. A rank
  computed over three weeks is a number that means nothing, and shipping it
  would be worse than shipping a blank — which is why phase 1 ships alone and
  starts accumulating.

### State, and the size of it

The state the job carries is its own previous output: it reads
`data/options_flow.json` (yesterday's `coi`/`poi`) and `data/options_oi_state.json`
(the 12-entry `oi_top` map per name) before overwriting both. No database,
nothing to prune — both are whole-file snapshots of the current universe.

**2026-09-27: `oi_top` moved out of the snapshot.** The payload had reached
272 KB, 89% of the 300 KB hard cap, at 217 optionable names. None of it is
history: the payload is linear in the universe, and `tickers.txt` only grows, so
no rolling window or pruning applies. `oi_top` (~339 B/name, ~27% of a row) is
state only the next run reads — no board reader displays it — so it went to its
own file on the IV-history precedent. The payload is now ~935 B/name, ~205 KB at
217 names, with headroom to roughly 320 optionable names. A payload written before
the split still seeds the delta on the first run after it.

The IV history is a separate file because it cannot be anything else: 252 floats
per name projects to **~342 KB**, which inside the snapshot would put the payload
near 590 KB and breach the hard cap outright. It stores one float per name per
session against a shared date axis, `null` where a name had no reading, and trims
itself to 252 sessions.

Measured on a full run, 2026-09-08: **195 optionable names of 222 lines**,
27 skipped, **69.8 s** (0.36 s/name), payload **249,585 B** at ~1,270 B/name
(summary 326 + `oi_top` 339 + `top` 647). The guard **warns above 260 KB (raised from 200 on 2026-09-08 — 250 KB measured at 195 names) and
FAILS above 300 KB** — so it warns today. SPEC-62 section 5 budgeted 850 B/name,
but that estimate is not reachable with the ten-field `top` entry the same
section prescribes. The schema ships as specified rather than quietly trimmed;
headroom before the hard cap is ~236 names.

### It fails loud, after committing

`continue-on-error` on the emit step, then the commit, then an explicit `exit 1`
— the `earnings_detect.py` pattern. The board gets to see the partial data *and*
the failure still surfaces. It goes red when coverage drops below **80%** of the
optionable universe, when the optionable universe itself collapses below 80% of
yesterday's, when `as_of` trails the last settled session in `data/latest.json`,
or when the payload breaches 300 KB. `_alert-failure.yml` then opens an issue.

### Running it

```powershell
python options_flow.py                      # both artifacts
python options_flow.py --tickers NVDA,MU    # a small live run
python options_flow.py --dry-run            # compute and print, write nothing
python options_flow.py --verify             # parity against the frozen fixture, no network
python options_flow.py --freeze             # re-freeze the fixture after an intended change
python -m unittest test_options_flow        # 52 offline tests
```

`--verify` recomputes every signal from `data/fixtures/options_flow_fixture.json`
— a **synthetic** chain set, hand-authored so each name sits on a threshold, not
a capture of live data. The workflow runs it before the live emit: if the
arithmetic has drifted, nothing downstream is worth committing.

### The job

A separate `options` job in `daily-prices.yml` on the **same 22:00 UTC trigger** —
no new cron, no new Worker schedule, `cron-dispatch` already dispatches this
workflow. It needs `[fetch, earnings-dates]` because it is the third job pushing
to this branch and `needs:` is what serialises those pushes; the `always()` guard
keeps it running when `earnings-dates` goes red on an overdue print. Roughly
**+65 Actions min/month** (~3 billable min x 21 weekdays).

## Quarterly 13F owners (`holders13f.py`)

The last line of the board's "Who is positioned" panel: who owns each ladder fund's companies at
quarter end, by class of manager, and how the shares they own changed over the quarter at constant
quarter-end prices (change in shares x the quarter-end price, so a price move is not read as a flow).
Source: SEC's Form 13F structured data sets (one ~100 MB zip per three-month filing window) and SEC's
Form ADV adviser files, both public domain, fetched through `fetch_insiders.get`. It runs as a step in
`daily-prices.yml` before `flows.py`, but does real work only when SEC publishes a new data set (it
looks at most once a week) or a fund's N-PORT book changes; the zips sit in the Actions cache
(`data/cache/f13/`, never committed). Output: `data/flows/holders13f.json` (a compact per-fund
summary) and `data/flows/holders13f_adv.json` (the hedge-fund join); `flows.py` turns the summary into
the line. Always a snapshot of long positions in US-listed shares by managers over $100 million,
published up to 45 days after the quarter: no short positions, no swaps, not a flow. Evidence:
untested (the docstring says what a fair test would be).

**The class map.** Four classes, in this order of precedence. *Official sector* and *index and
quasi-index managers* are hand-kept in `data/flows/holders13f_classes.json`, matched by CIK: every
entry there is hand-assigned, official entries each carry the institution's own page as a source,
and the file lists what was considered and left out (US-state and provincial pension plans,
notice-only filers, look-alike names). Official counts only official owners that file a 13F.
*Hedge funds* come from Form ADV, never from a name: a filer is a hedge fund when the adviser it
joins to (by CRD number, then SEC file number, then CIK, from the 13F cover page) reports at least
one private fund of type "hedge fund", hedge funds are at least half of its private funds, and (for
a registered adviser) its private funds' gross assets are at least half of its regulatory assets
under management. Everyone else is *other long-only and unclassified*. `holders13f.json`
`class_map` states the coverage every build: how many filers and how much reported value each class
takes, and how many filers joined to Form ADV by which key.

## Querying the data

Always through `pricedb` (the tables span several files; see "Where the tables
live" above):

```powershell
python pricedb.py sql "SELECT date, close FROM daily_prices WHERE ticker='NVDA' ORDER BY date DESC LIMIT 10"
```

```python
import pandas as pd, pricedb
con = pricedb.connect("prices.db", readonly=True)
df = pd.read_sql("SELECT * FROM daily_prices WHERE ticker = 'NVDA' ORDER BY date", con)
```

## Caveats

- **Delayed, not real-time.** The spot quote lags ~15 min; daily bars settle
  shortly after the close.
- **Yahoo is unofficial.** It's free and reliable enough for a personal history,
  but not an SLA-backed feed. A bad symbol is skipped (logged `[FAIL]`); the job
  only fails if *every* ticker fails.
- **Repo growth.** Each run commits a new copy of the binary `prices-live.db`
  (~12 MB), and an archive part whenever a dividend or split re-base reaches its
  rows (about 15–20 a month). Git stores each as a binary delta, ~0.1 MB pushed
  per routine commit (measured 2026-11-20). Every file stays under GitHub's 50 MB warning: a roll starts
  a new archive part once the newest is past 35 MB, and the jr-dash gate
  "prices.db size" warns per file (archive 45 MB, live 30 MB).
