#!/usr/bin/env python3
"""
Offline tests for fetch_prices.rebase_history (review H1, 2026-09-26).

A synthetic "Yahoo" serves split-adjusted closes and dividend-adjusted closes
AS OF a given day, exactly the way Yahoo re-bases history after every ex-date
and split. The test replays the production loop -- a 7-session window fetched
every day, rebase_history then upsert_daily -- and asserts the stored history
equals what a fresh full fetch would return. A positive control replays the
same days WITHOUT the rebase (the pre-fix code) and must fail the same check.

No network: bars are a stand-in object with the two methods the code uses.

Run:  python test_fetch_prices.py
"""

import datetime as dt
import json
import os
import sqlite3
import sys
import tempfile

import fetch_prices as F

FAILS = []


def check(name, got, want):
    ok = got == want
    print(f"  {'PASS' if ok else 'FAIL'}  {name}: got {got!r}" + ("" if ok else f", want {want!r}"))
    if not ok:
        FAILS.append(name)


def check_true(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{(' -- ' + detail) if detail else ''}")
    if not cond:
        FAILS.append(name)


# --------------------------------------------------------------------------
# a synthetic Yahoo
# --------------------------------------------------------------------------

class Row(dict):
    """pandas Series stand-in: .get(key) is all fetch_prices reads."""


class Stamp:
    def __init__(self, iso):
        self.iso = iso

    def strftime(self, fmt):
        assert fmt == "%Y-%m-%d"
        return self.iso


class Bars:
    """DataFrame stand-in: iterrows() and iloc[-1]."""

    def __init__(self, rows):
        self.rows = rows            # [(iso, Row)]
        self.empty = not rows

    def iterrows(self):
        for iso, r in self.rows:
            yield Stamp(iso), r

    @property
    def iloc(self):
        return [r for _, r in self.rows]

    def head(self, n):
        return Bars(self.rows[:n])


def sessions(n, start=dt.date(2026, 6, 1)):
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d += dt.timedelta(days=1)
    return out


class Yahoo:
    """Raw traded prices plus corporate actions; answers "what would Yahoo
    return for dates [a, b] if asked on day `asof`".

      Close(t)     = raw(t) / prod(split ratio S_e for split dates t < e <= asof)
      Adj Close(t) = Close(t) * prod(dividend factor f_e for ex-dates t < e <= asof)
      Volume(t)    = raw_vol(t) * prod(S_e ...)
    """

    def __init__(self, days, divs=None, splits=None):
        self.days = days
        self.divs = divs or {}        # ex-date -> factor f (e.g. 0.9975)
        self.splits = splits or {}    # split date -> ratio S (2.0 = 2-for-1)
        self.raw = {}
        px = 100.0
        for i, d in enumerate(days):
            if d in self.splits:
                px /= self.splits[d]
            px *= 1.0 + 0.003 * ((i * 7) % 5 - 2)      # deterministic wiggle
            self.raw[d] = px

    def view(self, a, b, asof, revise=None):
        rows = []
        for d in self.days:
            if d < a or d > b or d > asof:
                continue
            s_mult = 1.0
            f_mult = 1.0
            for e, S in self.splits.items():
                if d < e <= asof:
                    s_mult *= S
            for e, f in self.divs.items():
                if d < e <= asof:
                    f_mult *= f
            close = self.raw[d] / s_mult
            if revise and d in revise:
                close *= revise[d]
            rows.append((d, Row({
                "Open": close * 0.99, "High": close * 1.01, "Low": close * 0.98,
                "Close": close, "Adj Close": close * f_mult,
                "Volume": 1_000_000 * s_mult,
                "Dividends": 0.0,
                "Stock Splits": self.splits.get(d, 0.0) if d <= asof else 0.0,
            })))
        return Bars(rows)


def fresh_db():
    conn = sqlite3.connect(":memory:")
    F.init_db(conn)
    return conn


def stored(conn, tk="T"):
    return {d: (o, h, lo, c, a, v) for d, o, h, lo, c, a, v in conn.execute(
        "SELECT date, open, high, low, close, adj_close, volume FROM daily_prices "
        "WHERE ticker=? ORDER BY date", (tk,))}


def run_day(conn, y, asof, window=7, rebase=True, tk="T", revise=None):
    """One production run on day `asof`: fetch the last `window` sessions."""
    i = y.days.index(asof)
    bars = y.view(y.days[max(0, i - window + 1)], asof, asof, revise=revise)
    rb = F.rebase_history(conn, tk, bars) if rebase else None
    F.upsert_daily(conn, tk, bars)
    conn.commit()
    return rb


def worst_gap(conn, y, asof, tk="T"):
    """Largest relative error of stored close/adj/volume vs a fresh full fetch."""
    truth = {d: r for d, r in y.view(y.days[0], asof, asof).rows}
    worst = 0.0
    for d, (o, h, lo, c, a, v) in stored(conn, tk).items():
        t = truth[d]
        for got, want in ((c, t["Close"]), (a, t["Adj Close"]), (o, t["Open"]), (v, t["Volume"])):
            worst = max(worst, abs(got / want - 1.0))
    return worst


# --------------------------------------------------------------------------
print("\n# 1. a dividend inside the window re-bases every older row")
DAYS = sessions(60)
EX1 = DAYS[40]
y = Yahoo(DAYS, divs={EX1: 0.9975})
conn = fresh_db()
run_day(conn, y, DAYS[30], window=31)             # the initial backfill
check("backfill matches a fresh fetch", worst_gap(conn, y, DAYS[30]) < 1e-12, True)
results = [run_day(conn, y, d) for d in DAYS[31:]]
gap = worst_gap(conn, y, DAYS[-1])
check_true("after 29 daily runs across an ex-date, history == a fresh full fetch",
           gap < 1e-9, f"worst relative gap {gap:.2e}")
rebased = [r for r in results if r["status"] == "rebased"]
check("exactly one run re-based (the first run that saw the ex-date)", len(rebased), 1)
check_true("it applied the dividend factor", abs(rebased[0]["k_adj"] - 0.9975) < 1e-12,
           f"k_adj {rebased[0]['k_adj']!r}")
check("closes were not touched by a dividend", rebased[0]["k_split"], 1.0)
check_true("every other run was a no-op",
           all(r["status"] == "same" for r in results if r is not rebased[0]))
old = stored(conn)[DAYS[0]]
check_true("the oldest row carries the dividend", abs(old[4] / old[3] - 0.9975) < 1e-12)

print("\n# 1b. positive control: the pre-fix loop (no rebase) fails the same check")
ctrl = fresh_db()
run_day(ctrl, y, DAYS[30], window=31, rebase=False)
for d in DAYS[31:]:
    run_day(ctrl, y, d, rebase=False)
cgap = worst_gap(ctrl, y, DAYS[-1])
check_true("without the rebase, old rows keep the stale basis (the H1 bug)",
           abs(cgap - (1 / 0.9975 - 1)) < 1e-9, f"worst relative gap {cgap:.6f}")

print("\n# 2. two ex-dates inside one window compound into one factor")
y2 = Yahoo(DAYS, divs={DAYS[41]: 0.99, DAYS[43]: 0.995})
c2 = fresh_db()
run_day(c2, y2, DAYS[39], window=40)
rb = run_day(c2, y2, DAYS[45])                       # one late run after both
check("one re-base", rb["status"], "rebased")
check_true("k_adj is the product of both factors", abs(rb["k_adj"] - 0.99 * 0.995) < 1e-12,
           f"{rb['k_adj']!r}")
check_true("history == fresh fetch", worst_gap(c2, y2, DAYS[45]) < 1e-9)

print("\n# 3. a split: OHLC, adj and volume of every older row re-scale")
SPLIT = DAYS[50]
y3 = Yahoo(DAYS, divs={EX1: 0.9975}, splits={SPLIT: 4.0})
c3 = fresh_db()
run_day(c3, y3, DAYS[30], window=31)
res3 = [run_day(c3, y3, d) for d in DAYS[31:]]
g3 = worst_gap(c3, y3, DAYS[-1])
check_true("dividend then 4-for-1 split: history == fresh fetch", g3 < 1e-9, f"gap {g3:.2e}")
sp = [r for r in res3 if r["status"] == "rebased" and r["k_split"] != 1.0]
check("one split re-base", len(sp), 1)
check_true("k_split = 1/4", abs(sp[0]["k_split"] - 0.25) < 1e-15)
after = res3[DAYS.index(SPLIT) - 31 + 1:]
check_true("the week the split event stays in the window, it is not applied again",
           len(after) >= 7 and all(r["status"] == "same" for r in after),
           f"{[r['status'] for r in after]}")
v0 = stored(c3)[DAYS[0]][5]
check("volume of an old row x4 and stays an integer", (v0, type(v0).__name__), (4_000_000, "int"))

print("\n# 4. noise and bad bars never re-base")
c4 = fresh_db()
y4 = Yahoo(DAYS)
run_day(c4, y4, DAYS[30], window=31)
before = stored(c4)
rb = run_day(c4, y4, DAYS[32], revise={DAYS[26]: 1.0001})   # a one-cent revision at d0
check("a revised close at the overlap bar is not a dividend", rb["status"], "same")
check_true("older rows untouched", all(stored(c4)[d] == before[d] for d in DAYS[:26]))
before = stored(c4)
rb = run_day(c4, y4, DAYS[33], revise={DAYS[27]: 1.5})       # a bad bar, no split event
check("a 50% close jump with no split event is refused", rb["status"], "close-mismatch")
check_true("... and nothing older moved", all(stored(c4)[d] == before[d] for d in DAYS[:27]))
check_true("the warning names the fix", "repair_adj.py" in F.rebase_note(rb))

print("\n# 5. no overlap with stored history is reported, not guessed")
c5 = fresh_db()
run_day(c5, y, DAYS[20], window=21)
rb = run_day(c5, y, DAYS[45])                        # 25-session outage > 7-day window
check("a gap wider than the window", rb["status"], "no-overlap")
check_true("the warning names the fix", "repair_adj.py" in F.rebase_note(rb))
c6 = fresh_db()
check("a brand-new ticker is not a warning", run_day(c6, y, DAYS[10])["status"], "empty")
check("... and the quiet note is empty", F.rebase_note({"status": "empty"}), "")

print("\n# 6. repair_adj.plan puts a pre-fix history back on one basis")
import repair_adj as R  # noqa: E402

def as_triples(bars):
    return [(d, r["Close"], r["Adj Close"]) for d, r in bars.rows]

def apply_plan(conn, updates, tk="T"):
    conn.executemany("UPDATE daily_prices SET adj_close=? WHERE ticker=? AND date=?",
                     [(a, tk, d) for d, a in updates])

broken = fresh_db()                                  # the H1 shape, from 1b
run_day(broken, y, DAYS[30], window=31, rebase=False)
for d in DAYS[31:]:
    run_day(broken, y, d, rebase=False)
rows = broken.execute("SELECT date, close, adj_close FROM daily_prices WHERE ticker='T' "
                      "ORDER BY date").fetchall()
ups, st = R.plan(rows, as_triples(y.view(DAYS[0], DAYS[-1], DAYS[-1])))
# The run on the ex-date fetched DAYS[34..40]; everything older kept the stale basis.
check_true("exactly the rows older than the ex-date's window change",
           sorted(d for d, _ in ups) == DAYS[:DAYS.index(EX1) - 6], f"{len(ups)} rows")
apply_plan(broken, ups)
g6 = worst_gap(broken, y, DAYS[-1])
check_true("after the plan, history == a fresh full fetch", g6 < 1e-9, f"gap {g6:.2e}")
check("a second plan is a no-op", R.plan(
    broken.execute("SELECT date, close, adj_close FROM daily_prices ORDER BY date").fetchall(),
    as_triples(y.view(DAYS[0], DAYS[-1], DAYS[-1])))[1]["changed"], 0)

yv = as_triples(y.view(DAYS[0], DAYS[-1], DAYS[-1]))
gappy = [t for t in yv if t[0] != DAYS[5]]           # Yahoo dropped one date
st_rows = [(d, c, c) for d, c, _ in yv]             # stored adj == close (no dividend)
ups, st = R.plan(st_rows, gappy)
fac_next = dict((d, a / c) for d, c, a in gappy)[DAYS[6]]
check_true("a date Yahoo dropped takes the next date's factor",
           abs(dict(ups)[DAYS[5]] / st_rows[5][1] - fac_next) < 1e-12)
bad = list(st_rows)
bad[3] = (bad[3][0], bad[3][1] * 1.05, bad[3][2])     # one stored close off by 5%
ups, st = R.plan(bad, yv)
check("a close that disagrees with Yahoo is counted", st["mismatch"], 1)
check_true("... and its row is left alone", DAYS[3] not in dict(ups))
check("... but one bad row does not skip the ticker", st["skipped"], False)
worse = [(d, c * 2.0, a) if i < 10 else (d, c, a) for i, (d, c, a) in enumerate(st_rows)]
ups, st = R.plan(worse, yv)
check("an unabsorbed split (many mismatched rows) skips the ticker whole",
      (st["skipped"], ups), (True, []))
check("no Yahoo history: skipped, nothing planned", R.plan(st_rows, [])[1]["skipped"], True)

print("\n# 7. a session that is not over is never stored as a settled close")
UTC = dt.timezone.utc


def at(y_, m_, d_, hh, mm):
    return dt.datetime(y_, m_, d_, hh, mm, tzinfo=UTC)


for label, now, want in (
        ("12/15 15:56 UTC, 10:56 EST (the partial-bar run)", at(2026, 12, 15, 15, 56), "2026-12-14"),
        ("21:14 UTC in winter is 16:14 ET", at(2026, 12, 15, 21, 14), "2026-12-14"),
        ("21:15 UTC in winter is 16:15 ET", at(2026, 12, 15, 21, 15), "2026-12-15"),
        ("20:14 UTC in summer is 16:14 ET", at(2026, 7, 15, 20, 14), "2026-07-14"),
        ("20:15 UTC in summer is 16:15 ET", at(2026, 7, 15, 20, 15), "2026-07-15"),
        ("20:30 UTC the Friday before daylight time starts", at(2026, 3, 6, 20, 30), "2026-03-05"),
        ("20:30 UTC the Monday after", at(2026, 3, 9, 20, 30), "2026-03-09"),
        ("20:30 UTC the Friday before daylight time ends", at(2026, 10, 30, 20, 30), "2026-10-30"),
        ("20:30 UTC the Monday after", at(2026, 11, 2, 20, 30), "2026-11-01"),
        ("03:00 UTC is still the evening before in New York", at(2026, 12, 16, 3, 0), "2026-12-15"),
        ("a 13:00 early close, at 13:30 ET, waits for 16:15 too", at(2026, 12, 24, 18, 30), "2026-12-23"),
        ("an early close at the scheduled run", at(2026, 12, 24, 22, 0), "2026-12-24"),
        ("the scheduled run in winter", at(2026, 12, 15, 22, 0), "2026-12-15"),
        ("the scheduled run in summer", at(2026, 7, 15, 22, 0), "2026-07-15")):
    check(label, F.last_settled_date(now), want)


def dates_of(bars):
    return [ts.strftime("%Y-%m-%d") for ts, _ in bars.iterrows()]


def flat(*days):
    return Bars([(d, Row({"Open": 1.0, "High": 1.0, "Low": 1.0, "Close": 10.0, "Adj Close": 10.0,
                          "Volume": 5, "Stock Splits": 0.0})) for d in days])


w = flat("2026-12-14", "2026-12-15")
mid = at(2026, 12, 15, 15, 56)
check("today's bar is dropped mid-session", dates_of(F.drop_unfinished(w, "SPY", mid)), ["2026-12-14"])
check("...and kept after 16:15 ET", dates_of(F.drop_unfinished(w, "SPY", at(2026, 12, 15, 22, 0))),
      ["2026-12-14", "2026-12-15"])
check("crypto, FX and futures keep today's bar",
      [len(F.drop_unfinished(w, s, mid).rows) for s in ("BTC-USD", "EURUSD=X", "GC=F")], [2, 2, 2])
check("a US holiday: the last US bar stays, a foreign bar of that day waits",
      (dates_of(F.drop_unfinished(flat("2026-12-23", "2026-12-24"), "SPY", at(2026, 12, 25, 15, 0))),
       dates_of(F.drop_unfinished(flat("2026-12-24", "2026-12-25"), "6981.T", at(2026, 12, 25, 15, 0)))),
      (["2026-12-23", "2026-12-24"], ["2026-12-24"]))
check("a Tokyo session that opened after 00:00 UTC is unfinished at 03:00 UTC",
      dates_of(F.drop_unfinished(flat("2026-12-15", "2026-12-16"), "6981.T", at(2026, 12, 16, 3, 0))),
      ["2026-12-15"])


class FakeTicker:
    window = w
    fast_info = {"last_price": 11.0, "previous_close": 10.0, "currency": "USD"}

    def __init__(self, symbol):
        pass

    def history(self, **kw):
        return self.window


real_ticker, F.yf.Ticker = F.yf.Ticker, FakeTicker
c7 = fresh_db()
n, _, close, spot, _ = F.process_ticker(c7, "T", now=mid)
check("process_ticker stores only the finished bar, and the quote", (sorted(stored(c7)), n, spot),
      (["2026-12-14"], 1, 11.0))
FakeTicker.window = flat("2026-12-15")
check("a first trading day still open: no bar, no failure", F.process_ticker(c7, "NEW", now=mid)[0], 0)
import pandas as pd  # noqa: E402  (what yfinance really returns)
FakeTicker.window = pd.DataFrame(
    {"Open": [1.0, 1.0], "High": [1.0, 1.0], "Low": [1.0, 1.0], "Close": [10.0, 9.0], "Adj Close": [10.0, 9.0],
     "Volume": [5, 5], "Stock Splits": [0.0, 0.0]},
    index=pd.DatetimeIndex(["2026-12-14", "2026-12-15"], tz="America/New_York"))
F.process_ticker(c7, "PD", now=mid)
check("the same with a real DataFrame", sorted(stored(c7, "PD")), ["2026-12-14"])

print("\n# 8. a split Yahoo adjusts for before it publishes the event")
y8 = Yahoo(DAYS, splits={SPLIT: 2.0})
i8 = DAYS.index(SPLIT)


def window8(i, published):
    bars = y8.view(DAYS[i - 6], DAYS[i], DAYS[i])
    if not published:
        for _, r in bars.rows:
            r["Stock Splits"] = 0.0
    return bars


c8 = fresh_db()
F.store_window(c8, "T", y8.view(DAYS[0], DAYS[i8 - 1], DAYS[i8 - 1]))
before = stored(c8)
_, rb1 = F.store_window(c8, "T", window8(i8, published=False))
check("the first run cannot explain the move", rb1["status"], "close-mismatch")
check("...and overwrites no stored date", {d: stored(c8)[d] for d in before} == before, True)
check("...but stores the new one", SPLIT in stored(c8), True)
broken8 = {"T": {"status": "close-mismatch", "date": rb1["d0"], "close_ratio": round(rb1["k_close"], 4)}}
check("the jump is still there", F.gap_remains(c8, "T", broken8["T"]), True)
late = fresh_db()
c8.commit(); late.commit()                             # backup waits for ever on an open transaction
c8.backup(late)
_, rb2 = F.store_window(c8, "T", window8(i8 + 1, published=True))
check("the next run, with the event, applies the split", (rb2["status"], rb2["k_split"]), ("rebased", 0.5))
check_true("history == a fresh full fetch", worst_gap(c8, y8, DAYS[i8 + 1]) < 1e-9)
check("...and the jump is gone", F.gap_remains(c8, "T", broken8["T"]), False)
ctrl8 = fresh_db()                                       # positive control: the old overwrite
F.store_window(ctrl8, "T", y8.view(DAYS[0], DAYS[i8 - 1], DAYS[i8 - 1]))
F.upsert_daily(ctrl8, "T", window8(i8, published=False))
F.store_window(ctrl8, "T", window8(i8 + 1, published=True))
check_true("overwriting the window leaves the false 50% drop (the F5 bug)",
           worst_gap(ctrl8, y8, DAYS[i8 + 1]) > 0.4)

print("\n# 9. the list of tickers that could not be re-based (health.py reads it)")
for j in range(i8 + 1, i8 + 9):                          # the event never shows up
    _, rbj = F.store_window(late, "T", window8(j, published=False))
check("after a week the window no longer sees the mismatch", rbj["status"], "same")
tmp9 = tempfile.mkdtemp(prefix="unsure_")
p9 = os.path.join(tmp9, "u.json")


def unsure9():
    return json.load(open(p9, encoding="utf-8"))["tickers"]


F.write_unsure(late, p9, {"T": rb1, "GAP": {"status": "no-overlap", "rows": 0}}, {"T", "GAP"})
check("both kinds are listed", {t: r["status"] for t, r in unsure9().items()},
      {"GAP": "no-overlap", "T": "close-mismatch"})
F.write_unsure(late, p9, {}, {"GAP"})
check("a clean fetch clears its ticker; one not fetched stays", list(unsure9()), ["T"])
F.write_unsure(late, p9, {}, {"T"})
check("a mismatch stays listed while the stored history still jumps", list(unsure9()), ["T"])
F.write_unsure(c8, p9, {}, {"T"})
check("...and clears once the history is repaired", unsure9(), {})

print("\n# 10. a failed attempt rolls back; a thin run is a failure")


def boom(conn, ticker, tkr):
    raise RuntimeError("quote failed")


real_spot, F.record_spot, real_sleep, F.time.sleep = F.record_spot, boom, F.time.sleep, lambda s: None
FakeTicker.window = window8(i8 + 1, published=True)
c10 = fresh_db()
F.store_window(c10, "T", y8.view(DAYS[0], DAYS[i8 - 1], DAYS[i8 - 1]))
c10.commit()
before = stored(c10)
try:
    F.process_with_retry(c10, "T", now=at(2027, 1, 4, 22, 0))
    check("the error is raised", False, True)
except RuntimeError:
    pass
c10.commit()
check("three failed attempts leave the stored history as it was", stored(c10) == before, True)
F.record_spot, F.time.sleep, F.yf.Ticker = real_spot, real_sleep, real_ticker
names = ["SPY"] + ["N%d" % i for i in range(9)]
check("all fetched", F.exit_code(names, 10, []), 0)
check("one bad symbol does not break the job", F.exit_code(names, 9, ["N1"]), 0)
check("exactly 80% passes", F.exit_code(names, 8, ["N1", "N2"]), 0)
check("under 80% fails", F.exit_code(names, 7, ["N1", "N2", "N3"]), 2)
check("SPY missing fails", F.exit_code(names, 9, ["SPY"]), 2)
check("nothing fetched fails", F.exit_code(names, 0, names), 2)
check("a hand-picked subset without SPY only needs one success", F.exit_code(["A", "B", "C"], 1, ["A", "B"]), 0)

print()
if FAILS:
    print(f"FAILED: {len(FAILS)} check(s): {', '.join(FAILS)}")
    sys.exit(1)
print("all tests passed")
