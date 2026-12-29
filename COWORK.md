# How to get price data from this repo (instructions for Claude sessions)

> **Visibility note (2026-09-01, backlog #15):** this repository is being taken **private**. Once it is, the raw
> `raw.githubusercontent.com` / jsDelivr URLs below stop working for anyone not logged in. The dashboard already
> reads through its same-origin proxy (`jr-dash` `/data/*`, behind Cloudflare Access); tooling on Jake's machine uses
> the local clone or `tools/jr_prices.py` (Access service token). Claude.ai chat cannot read this data directly any more.

This repo (`jhirgit/daily-prices`) provides two kinds of price data. Pick the
right one for the question being asked.

## 1. End-of-day history — just read a URL, nothing to trigger

Updated automatically each weekday ~23:05 UTC. Use for anything about closes,
history, trends, or "how did X do this week/month".

- `https://raw.githubusercontent.com/jhirgit/daily-prices/main/data/latest.json`
  — newest daily bar + newest delayed spot quote per ticker (compact; start here)
- `https://raw.githubusercontent.com/jhirgit/daily-prices/main/data/daily_prices.csv.gz`
  — full daily OHLC + adj_close + volume history, all tickers. **gzip-compressed**
  (~4.7 MB; the raw 10-year CSV is ~17.5 MB) — gunzip before parsing (in the
  browser via `DecompressionStream`). The uncompressed `.csv` is gone (404).
- `https://raw.githubusercontent.com/jhirgit/daily-prices/main/data/spot_quotes.csv`
  — history of delayed spot snapshots

## 2. Live intraday quotes

Use for "where is X trading right now".

**Watchlist names, during US market hours: just read the URL.** The intraday
fetch runs every 20 minutes over the watchlist — at :03, :23 and :43, 09:03–15:43 Eastern
on weekdays — so
`https://raw.githubusercontent.com/jhirgit/daily-prices/main/data/intraday.json`
is at most ~35 minutes stale. Check `as_of` to see how fresh it is.

Two caveats on that URL. It needs **no auth today only because this repo is
PUBLIC**; jr-dash backlog #15 flips it private, after which the raw URL stops
answering and the board's `/data/` proxy is the only path (see README §1).
And the schedule is the `cron-dispatch` Cloudflare Worker, not a GitHub cron:
GitHub's own schedule block was deleted from this workflow on 2026-09-13 because
its late deliveries were overwriting the frozen pre-close mark. If the data
looks stuck, check `curl -s
https://jr-cron-dispatch.jakeradencom.workers.dev/heartbeat` before assuming the
fetch is broken.

**Arbitrary tickers, or fresher than that: dispatch the workflow.** Requires
GitHub access to this repo.

1. Dispatch the GitHub Actions workflow **`Intraday Prices`**
   (`.github/workflows/intraday-prices.yml`) on `jhirgit/daily-prices`, branch
   `main`, with input `tickers` = comma-separated list (e.g. `NVDA,MU,SMH`).
2. Wait for the run to complete — typically ~45–60 s (setup plus ~1 s per ticker).
3. Read `https://raw.githubusercontent.com/jhirgit/daily-prices/main/data/intraday.json`
   and **check `as_of` is newer than your dispatch time**. raw.githubusercontent
   caches for up to ~5 minutes, so if `as_of` is stale, either retry after a
   minute or read `data/intraday.json` via the GitHub API contents endpoint
   (uncached) instead.

### Interpreting intraday.json

- `quotes[]`: `price`, `change`, `change_pct`, `open`/`high`/`low`,
  `prev_close`, `quote_time` (UTC) per ticker.
- Outside US market hours `price == prev_close` is expected (last close), not a bug.
- Unknown/unsupported symbols land in `errors[]`, not `quotes[]`.
- Source is Finnhub free tier: US-listed symbols work; indices (`^SOX`) and
  most non-US listings (`.KS`, `.T`) generally do not — use the end-of-day
  data or Yahoo-based tools for those.

## Which tickers exist here?

The end-of-day watchlist is `tickers.txt` (one Yahoo symbol per line). The
intraday workflow accepts any symbols Finnhub supports — it is not limited to
the watchlist.
