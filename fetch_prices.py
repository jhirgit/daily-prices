#!/usr/bin/env python3
"""
Fetch daily OHLC bars and a delayed spot quote for a list of tickers and
store them in a local SQLite database.

Designed to run once per weekday (e.g. from a GitHub Actions cron) so the
database accumulates a price history over time for later market analysis.

Data source: Yahoo Finance via the `yfinance` library.

Tables:
  daily_prices  - one settled OHLC row per (ticker, trading date)
  spot_quotes   - a delayed "spot" snapshot per (ticker, capture time)

Re-running is safe: daily bars are upserted by (ticker, date), so a run that
follows a weekend, holiday, or outage backfills any gap in the lookback window.

Adjusted closes stay consistent across runs. Yahoo's Adj Close for a date is
that close times the product of every dividend factor AFTER it, so each new
ex-date changes adj_close for the WHOLE history, and a split changes every
older close too. A run fetches only the lookback window, so before it writes,
`rebase_history` compares the oldest overlapping bar with the stored one and
carries the change back to every older row. Without it (review H1, 2026-09-26)
each dividend landed as a fake one-day loss that was credited back a week
later, and adj_close was in effect a price series.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sqlite3
import sys
import time
from datetime import datetime, time as clock, timedelta, timezone

import yfinance as yf

import pricedb
from home import to_et              # the repo's one Eastern-time rule (stdlib only)

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_DB = pricedb.DEFAULT_DB      # the logical name; pricedb resolves the split files
DEFAULT_TICKERS = os.path.join(HERE, "tickers.txt")

# Calendar-day window of daily bars to pull each run. A window >1 day means a
# run after a weekend/holiday/outage backfills the gap automatically (the
# upsert dedupes overlapping dates).
LOOKBACK = "7d"

# Seconds to pause between tickers to stay clear of Yahoo rate limits.
SLEEP_BETWEEN = 1.0

# Retry attempts per ticker for transient network / rate-limit errors.
ATTEMPTS = 3

# "The adjustment basis moved" threshold on the adj/close ratio at the overlap
# bar. Yahoo re-rounds its adjusted values, so an unchanged date's ratio can
# wobble by ~1e-6 (measured in the 2026-09-26 repair dry run); the smallest
# real dividend in coverage moves it by ~5e-5 (one cent on a $200 stock).
ADJ_TOL = 1e-5

# A close at the overlap bar that moved by more than this is a split (when the
# window carries a split event that explains it) or bad data (when it does not).
# A one-cent revision of a settled close is ~1e-4, far below it.
SPLIT_TOL = 0.02

# A bar dated today (Eastern) is unfinished until this clock time: the 16:00 close
# plus 15 minutes. A late fallback run at 10:56 ET on 2026-12-15 stored that
# morning's partial bar as the settled close. The same time applies on a 13:00
# early close: waiting costs nothing, because the scheduled run is at 22:00 UTC.
SETTLED_ET = clock(16, 15)
# Round-the-clock markets have no US close to wait for: crypto, FX and futures.
ROUND_THE_CLOCK = ("-USD", "=X", "=F")

# A full run (SPY in the list) fails, and commits nothing, when SPY itself failed or
# fewer than this share of the names worked: crypto alone must not keep the job green.
SESSION_TICKER = "SPY"
MIN_OK_SHARE = 0.80

# Tickers whose stored history could not be squared with Yahoo's window (rebase_history's
# "close-mismatch" and "no-overlap"); health.py reports the file.
DEFAULT_UNSURE = os.path.join(HERE, "data", "rebase_unsure.json")


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _f(v):
    """Best-effort float; None for missing / NaN / garbage."""
    try:
        if v is None:
            return None
        v = float(v)
        return None if math.isnan(v) else v
    except (TypeError, ValueError):
        return None


def _i(v):
    f = _f(v)
    return None if f is None else int(f)


def _fmt(v):
    return f"{v:.2f}" if isinstance(v, (int, float)) else "n/a"


def load_tickers(path: str) -> list[str]:
    """One ticker per line; '#' comments (inline or full-line) and blanks ignored."""
    out, seen = [], set()
    with open(path, "r", encoding="utf-8") as fh:
        for line in fh:
            sym = line.split("#", 1)[0].strip().upper()
            if sym and sym not in seen:
                seen.add(sym)
                out.append(sym)
    return out


def init_db(conn: sqlite3.Connection) -> None:
    """Create the two tables if missing (pricedb.SCHEMA is the original DDL, verbatim).
    A split database (prices-live.db + prices-archive-N.db) already has them."""
    pricedb.init_db(conn)


def _fast_get(fast_info, *keys):
    """Read a field from yfinance fast_info across versions (attr or mapping)."""
    for k in keys:
        v = getattr(fast_info, k, None)
        if v is not None:
            return v
        try:
            v = fast_info[k]
        except (KeyError, TypeError, AttributeError):
            v = None
        if v is not None:
            return v
    return None


def rebase_history(conn, ticker, bars) -> dict:
    """Carry an adjustment-basis change back to the stored rows older than `bars`.

    Call BEFORE upsert_daily writes the window. Takes the oldest fetched bar
    that is already stored (d0) and compares its two versions:

      k_div   = (adj_new/close_new) / (adj_old/close_old)   a new dividend
      k_close = close_new / close_old                        a new split

    Every stored row older than d0 gets adj_close *= k_div * k_split and, on a
    split, open/high/low/close *= k_split and volume /= k_split. d0 carries the
    product of every factor the stored history has not seen yet, so one
    comparison re-bases the whole tail however many ex-dates fell in the window.

    k_div is a ratio of ratios, so a cent-level revision of a settled close
    (which moves close and adj together) never reads as a dividend. A split is
    applied only when the window's "Stock Splits" events explain the close
    move; a move with no event to explain it is reported and never applied (a
    bad bar, or a split Yahoo has not published yet -- repair_adj.py fixes the
    history once it settles).

    Returns {"status", "d0", "k_adj", "k_split", "rows"}; status is one of
    "same", "rebased", "no-overlap", "empty", "close-mismatch".
    """
    fresh = []
    for ts, row in bars.iterrows():
        fresh.append((ts.strftime("%Y-%m-%d"), _f(row.get("Close")),
                      _f(row.get("Adj Close")), _f(row.get("Stock Splits")) or 0.0))
    if not fresh:
        return {"status": "empty", "rows": 0}
    stored = {d: (c, a) for d, c, a in conn.execute(
        "SELECT date, close, adj_close FROM daily_prices WHERE ticker=? AND date>=? AND date<=?",
        (ticker, fresh[0][0], fresh[-1][0]))}
    d0 = None
    for d, c_new, a_new, _ in fresh:
        c_old, a_old = stored.get(d, (None, None))
        if all(v is not None and v > 0 for v in (c_new, a_new, c_old, a_old)):
            d0 = (d, c_new, a_new, c_old, a_old)
            break
    if d0 is None:
        older = conn.execute("SELECT COUNT(*) FROM daily_prices WHERE ticker=? AND date<?",
                             (ticker, fresh[0][0])).fetchone()[0]
        return {"status": "no-overlap" if older else "empty", "rows": 0}
    d, c_new, a_new, c_old, a_old = d0
    k_div = (a_new / c_new) / (a_old / c_old)
    k_close = c_new / c_old
    out = {"d0": d, "k_adj": 1.0, "k_split": 1.0, "rows": 0}
    # A split event stays inside the window for a week after it happens, so
    # the event alone does not say whether the stored d0 predates it; the close
    # move does. Unmoved: nothing new. Moved by exactly the events: a new split.
    if abs(k_close - 1.0) <= SPLIT_TOL:
        k_split = 1.0
    else:
        ratio = 1.0
        for dd, _, _, s in fresh:
            if dd > d and s > 0:
                ratio *= s
        if ratio == 1.0 or abs(k_close * ratio - 1.0) > SPLIT_TOL:
            return dict(out, status="close-mismatch", k_close=k_close)
        k_split = 1.0 / ratio
    if abs(k_div - 1.0) <= ADJ_TOL and k_split == 1.0:
        return dict(out, status="same")
    k_adj = k_div * k_split
    n = conn.execute("SELECT COUNT(*) FROM daily_prices WHERE ticker=? AND date<?",
                     (ticker, d)).fetchone()[0]
    # The write goes through pricedb: the same UPDATE as before, run on each file
    # of the price database (one file, or the archive parts and the live file).
    pricedb.rebase(conn, ticker, d, k_adj, k_split)
    return dict(out, status="rebased", k_adj=k_adj, k_split=k_split, rows=n)


def last_settled_date(now=None) -> str:
    """The newest bar date that can be final at `now`: today (Eastern) from 16:15 ET,
    else yesterday. A calendar date, not a session: a weekend or a holiday has no US
    bar to drop, and a foreign bar dated later waits for the next run."""
    et = to_et(now or datetime.now(timezone.utc))
    d = et.date() if et.time() >= SETTLED_ET else et.date() - timedelta(days=1)
    return d.isoformat()


def drop_unfinished(bars, symbol, now=None):
    """`bars` (ascending) without the bars dated after last_settled_date. That covers a
    US session still open, and an Asian session that opened after midnight UTC."""
    if symbol.endswith(ROUND_THE_CLOCK):
        return bars
    cut = last_settled_date(now)
    return bars.head(sum(1 for ts, _ in bars.iterrows() if ts.strftime("%Y-%m-%d") <= cut))


def upsert_daily(conn, ticker, bars, skip=frozenset()) -> int:
    """Insert/update every bar in the lookback window except the dates in `skip`;
    returns rows touched.
    pricedb routes each row by date (live file, or an archive part for a backfill
    of old dates) with the same ON CONFLICT upsert as before."""
    now = utc_now_iso()
    rows = [
        (
            ticker, ts.strftime("%Y-%m-%d"),
            _f(row.get("Open")), _f(row.get("High")), _f(row.get("Low")),
            _f(row.get("Close")), _f(row.get("Adj Close")),
            _i(row.get("Volume")), "yfinance", now,
        )
        for ts, row in bars.iterrows() if ts.strftime("%Y-%m-%d") not in skip
    ]
    return pricedb.upsert_daily(conn, rows)


def store_window(conn, ticker, bars):
    """Re-base the older rows, then write the window; returns (rows touched, rebase result).

    On a close-mismatch the dates already stored are left alone and only new dates are
    written. Yahoo can adjust its prices for a split a day before it publishes the
    event; overwriting the overlap bar then hid the split from the next run, and the
    unadjusted history before the window stayed wrong for good."""
    rb = rebase_history(conn, ticker, bars)
    skip = frozenset()
    if rb["status"] == "close-mismatch":
        skip = frozenset(d for (d,) in conn.execute(
            "SELECT date FROM daily_prices WHERE ticker=? AND date>=? AND close IS NOT NULL",
            (ticker, next(bars.iterrows())[0].strftime("%Y-%m-%d"))))
    return upsert_daily(conn, ticker, bars, skip), rb


def record_spot(conn, ticker, tkr):
    """Capture the current delayed quote; returns the last price (or None)."""
    fi = tkr.fast_info
    price = _f(_fast_get(fi, "last_price", "lastPrice"))
    prev = _f(_fast_get(fi, "previous_close", "previousClose"))
    cur = _fast_get(fi, "currency")
    pricedb.insert_spot(conn, (ticker, utc_now_iso(), price, prev, cur, "yfinance"))
    return price


def process_ticker(conn, symbol, lookback=LOOKBACK, now=None):
    tkr = yf.Ticker(symbol)
    # actions=True only keeps the Dividends / Stock Splits columns (Yahoo sends
    # the events either way); rebase_history reads the split events.
    bars = tkr.history(period=lookback, auto_adjust=False, actions=True)
    if bars is None or bars.empty:
        raise RuntimeError("no daily bars returned (delisted or bad symbol?)")
    bars = drop_unfinished(bars, symbol, now)
    if bars.empty:               # e.g. a first trading day, still open: a quote but no bar yet
        spot = record_spot(conn, symbol, tkr)
        conn.commit()
        return 0, None, None, spot, {"status": "empty", "rows": 0}
    n, rb = store_window(conn, symbol, bars)
    spot = record_spot(conn, symbol, tkr)
    conn.commit()
    last = bars.iloc[-1]
    return n, _f(last.get("Open")), _f(last.get("Close")), spot, rb


def rebase_note(rb) -> str:
    """One log suffix for rebase_history's result ('' when nothing happened)."""
    st = rb.get("status")
    if st == "rebased":
        what = "split+adj" if rb["k_split"] != 1.0 else "adj"
        return f"  rebased {what} x{rb['k_adj']:.6f} on {rb['rows']} rows before {rb['d0']}"
    if st == "no-overlap":
        return "  WARN no overlap with stored history: older rows NOT re-based (run repair_adj.py)"
    if st == "close-mismatch":
        return (f"  WARN close at {rb['d0']} moved x{rb['k_close']:.4f} with no split event: "
                "older rows NOT re-based and stored dates NOT overwritten; the next run retries "
                "(run repair_adj.py if it persists)")
    return ""


def process_with_retry(conn, symbol, lookback=LOOKBACK, now=None):
    for attempt in range(1, ATTEMPTS + 1):
        try:
            return process_ticker(conn, symbol, lookback, now)
        except Exception as e:  # noqa: BLE001 - per-ticker isolation is intentional
            conn.rollback()      # a re-base without its window must not be committed or applied twice
            if attempt == ATTEMPTS:
                raise
            wait = 2 ** attempt
            print(f"    [warn] {symbol}: attempt {attempt} failed ({e}); retry in {wait}s")
            time.sleep(wait)


def gap_remains(conn, ticker, entry) -> bool:
    """True while the stored closes still jump by a recorded mismatch's ratio. The window
    leaves the last old-basis bar behind after a week and reads "same" from then on, so
    without this the only record of a history left half-adjusted would disappear."""
    ratio, since = entry.get("close_ratio"), entry.get("date")
    if not ratio or not since or abs(ratio - 1.0) < 0.2:      # smaller looks like a normal move
        return False
    c = [r[0] for r in conn.execute(
        "SELECT close FROM daily_prices WHERE ticker=? AND date>=? AND close>0 ORDER BY date LIMIT 15",
        (ticker, since))]
    return any(abs(b / a / ratio - 1.0) < 0.1 for a, b in zip(c, c[1:]))


def write_unsure(conn, path, unsure, fetched, now=None):
    """Write the tickers whose history could not be re-based ({ticker: rebase result}). An
    earlier entry stays when this run did not fetch the ticker, or its gap_remains."""
    try:
        with open(path, encoding="utf-8") as fh:
            old = json.load(fh).get("tickers") or {}
    except (OSError, ValueError, AttributeError):
        old = {}
    out = {t: r for t, r in old.items() if t not in fetched or gap_remains(conn, t, r)}
    for t, rb in unsure.items():
        out[t] = {"status": rb["status"]}
        if rb["status"] == "close-mismatch":
            out[t].update(date=rb["d0"], close_ratio=round(rb["k_close"], 4))
    with open(path, "w", encoding="utf-8") as fh:
        json.dump({"generated_at": (now or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                   "note": "Tickers whose stored closes disagree with the fetched window and no split event "
                           "explains it (close-mismatch), or whose window does not reach the stored history "
                           "(no-overlap). Their older rows were not re-based.",
                   "tickers": dict(sorted(out.items()))}, fh, indent=1)
        fh.write("\n")


def exit_code(symbols, ok, failed) -> int:
    """0, or 2 when nothing worked or a full run is too thin to publish."""
    if not ok:
        return 2
    if SESSION_TICKER in symbols and (SESSION_TICKER in failed or ok / len(symbols) < MIN_OK_SHARE):
        return 2
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Fetch daily prices into SQLite.")
    ap.add_argument("--db", default=DEFAULT_DB,
                    help="price database (logical prices.db path; see pricedb.py)")
    ap.add_argument("--tickers", default=DEFAULT_TICKERS, help="ticker list file")
    ap.add_argument("--lookback", default=LOOKBACK,
                    help="history window per run, yfinance period syntax (default %(default)s; "
                         "use e.g. 1y for a one-time backfill — upsert dedupes overlap)")
    ap.add_argument("--unsure-out", default=DEFAULT_UNSURE,
                    help="where to list the tickers that could not be re-based (JSON)")
    args = ap.parse_args()

    symbols = load_tickers(args.tickers)
    if not symbols:
        print(f"No tickers found in {args.tickers}", file=sys.stderr)
        return 1

    conn = pricedb.connect(args.db)
    init_db(conn)

    print(f"Fetching {len(symbols)} ticker(s) into {args.db}")
    started = datetime.now(timezone.utc)      # one clock for the run: every name gets the same cut-off
    ok, failed, rebased, unsure = 0, [], 0, {}
    for i, sym in enumerate(symbols):
        try:
            n, o, c, spot, rb = process_with_retry(conn, sym, args.lookback, started)
            print(f"  [ok]   {sym:8s} bars+{n}  open={_fmt(o)} close={_fmt(c)} spot={_fmt(spot)}"
                  + rebase_note(rb))
            ok += 1
            rebased += rb.get("status") == "rebased"
            if rb.get("status") in ("no-overlap", "close-mismatch"):
                unsure[sym] = rb
        except Exception as e:  # noqa: BLE001
            print(f"  [FAIL] {sym:8s} {e}")
            failed.append(sym)
        if i < len(symbols) - 1:
            time.sleep(SLEEP_BETWEEN)

    try:
        write_unsure(conn, args.unsure_out, unsure, {s for s in symbols if s not in failed}, started)
    except OSError as e:         # a report file must never cost the prices
        print(f"  [warn] {args.unsure_out} not written ({type(e).__name__})")
    conn.close()
    summary = f"{ok} ok, {len(failed)} failed"
    if failed:
        summary += f" ({', '.join(failed)})"
    summary += f"; {rebased} re-based for a dividend or split"
    if unsure:
        summary += f"; {len(unsure)} NOT re-based ({', '.join(unsure)})"
    print(f"\nDone: {summary}")

    # One bad symbol never breaks the job; a run without SPY, or with too few names
    # to stand for the session, does (the scheduler then runs the close again).
    code = exit_code(symbols, ok, failed)
    if code:
        print(f"FAILED: {SESSION_TICKER} missing or under {MIN_OK_SHARE:.0%} of names fetched; "
              "nothing should be published from this run", file=sys.stderr)
    return code


if __name__ == "__main__":
    sys.exit(main())
