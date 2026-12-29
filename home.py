#!/usr/bin/env python3
"""home.py -- the landing tab's quick hits, as one file: data/home.json.

What the board's first screen asks for: the major US indices intraday (level,
move, day range, a 5-minute sparkline), the five best and five worst members
of the S&P 500, the Nasdaq 100 and the Dow 30 today with advancers/decliners,
a macro strip (Treasury yields, dollar, oil, gold, copper, bitcoin, two FX
rates) and the last day's economy and markets headlines.

    {"generated_at", "session", "market_state": "pre"|"open"|"closed", "source", "note",
     "indices": [{key, name, sym, last, prev_close, chg_pct, day_low, day_high,
                  quote_time, spark: [5-minute closes, today's session], stale}],
     "movers": {"spx"|"ndx"|"dow": {name, members, priced, asof, adv, dec,
                                    top: [{t, name, chg_pct, last}] x5, bottom: [...] x5}},
     "members_asof": {"spx": date, ...},
     "macro_strip": [{key, name, sym, last, chg, unit: "pp"|"%", asof, quote_time, intraday, source}],
     "headlines": [{t, headline, source, url, summary}], "headlines_dropped": n,
     "next_refresh": ISO, "errors": {section: reason}, "degraded": [section, ...]}
    indices[] and movers{} also carry "basis": "today" | "previous session".

SOURCES
-------
* Quotes: Yahoo Finance through yfinance (already this repo's one dependency).
  Two batched daily-bar downloads (the ~540 index members; the indices and the
  macro symbols), one 5-minute history per index for the sparkline and the
  quote time. Measured 2026-12-08 from a desktop: 537 symbols in ~7 s, 536
  priced. A member with no bar for the session is skipped and counted
  (``priced`` < ``members``), never guessed.
* Index members: the funds that track each index publish their full book every
  business day, and this repo already reads two of those files for the sector
  ladder (rotation_members.py): State Street's SPDR file for SPY (S&P 500) and
  DIA (Dow 30), Invesco's feed for QQQ (Nasdaq 100). Same parsers, same generic
  User-Agent. Cached in data/index_members.json (ticker and name only),
  refreshed at most once a day, and a fresh parse that lost more than a few
  names never replaces a good list.
* 2-year Treasury yield: Yahoo has no live 2-year yield (^IRX is 13 weeks, ^FVX
  5 years; 2YY=F stopped printing), so it is the US Treasury's own daily par
  yield curve, the official end-of-day figure, dated (``asof``) and flagged
  ``intraday: false``. The 10- and 30-year are Yahoo's ^TNX / ^TYX, live.
* Headlines: Finnhub /news?category=general (market news, free tier) on the
  FINNHUB_API_KEY secret news.py already uses. No key -> the section is empty
  with an ``errors`` entry and everything else still builds. The key is never
  printed or logged (error text is scrubbed of it).

RULES
-----
* chg_pct = last vs the previous session's official close (the daily bar
  before the session's bar), in percent.
* ``session`` is the US session the figures belong to: today from the 09:30 ET
  open onward, otherwise the last completed session (pre-market, weekends,
  holidays). NYSE holidays and 13:00 early closes are computed here; Eastern
  time follows the US daylight-saving rule (second Sunday of March, first
  Sunday of November), the same rule the cron-dispatch Worker projects with.
* A member move beyond BAD_TICK_PCT is kept only when a second read (Yahoo's
  quote) agrees within AGREE_PTS points; otherwise it is dropped and named in
  ``errors``.
* Fewer than MIN_PRICED_SHARE of an index's members priced: that index's top
  and bottom lists are empty and it is listed in ``degraded``.
* Dual share classes (GOOG/GOOGL, FOX/FOXA, NWS/NWSA) are both members and both
  counted, but one company shows once in a top or bottom list.
* Each section is built on its own: one that fails is empty, named in
  ``errors`` and ``degraded``, and the others still ship.

PUBLIC REPO: public index and market data only.

    python home.py                 # write data/home.json (and refresh data/index_members.json)
    python home.py --stdout        # print the payload instead
Test: python test_home.py           (offline, injected fetchers)
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import io
import json
import math
import os
import re
import sys
import time
import urllib.parse
import urllib.request

import rotation_members as rm     # the issuer-file parsers, candidates(), guard_safe()

HERE = os.path.dirname(os.path.abspath(__file__))
OUT_PATH = os.path.join(HERE, "data", "home.json")
MEMBERS_PATH = os.path.join(HERE, "data", "index_members.json")

SOURCE = "Yahoo Finance via yfinance; index members from SPY/DIA (State Street) and QQQ (Invesco) daily files; " \
         "2-year yield from the US Treasury daily par yield curve; headlines from Finnhub market news"

INDICES = [
    ("spx", "S&P 500", "^GSPC"),
    ("ndx", "Nasdaq 100", "^NDX"),
    ("dow", "Dow Jones Industrials", "^DJI"),
    ("rut", "Russell 2000", "^RUT"),
    ("comp", "Nasdaq Composite", "^IXIC"),
    ("sox", "PHLX Semiconductor", "^SOX"),
    ("vix", "VIX", "^VIX"),
]
# index key -> (display name, issuer kind, fund that tracks it)
MOVER_INDEX = {
    "spx": ("S&P 500", "ssga", "SPY"),
    "ndx": ("Nasdaq 100", "invesco", "QQQ"),
    "dow": ("Dow Jones Industrials", "ssga", "DIA"),
}
ISSUER_LABEL = {"ssga": "State Street SPDR daily file", "invesco": "Invesco daily feed"}
# A list with fewer names than this is never accepted as a first list.
MIN_MEMBERS = {"spx": 480, "ndx": 95, "dow": 29}
# (key, name, symbol, unit, decimals). "treasury:2 Yr" = the Treasury CSV column.
MACRO = [
    ("us2y", "2-year Treasury yield", "treasury:2 Yr", "pp", 3),
    ("us10y", "10-year Treasury yield", "^TNX", "pp", 3),
    ("us30y", "30-year Treasury yield", "^TYX", "pp", 3),
    ("dxy", "Dollar index", "DX-Y.NYB", "%", 3),
    ("wti", "WTI crude", "CL=F", "%", 2),
    ("brent", "Brent crude", "BZ=F", "%", 2),
    ("gold", "Gold", "GC=F", "%", 1),
    ("copper", "Copper", "HG=F", "%", 4),
    ("btc", "Bitcoin", "BTC-USD", "%", 0),
    ("eurusd", "EUR/USD", "EURUSD=X", "%", 4),
    ("usdjpy", "USD/JPY", "JPY=X", "%", 3),
]
# One company, two listed share classes: both are members; a top/bottom list shows it once.
SAME_COMPANY = {"GOOG": "GOOGL", "FOX": "FOXA", "NWS": "NWSA"}

TOP_N = 5
MIN_PRICED_SHARE = 0.90
BAD_TICK_PCT = 35.0
AGREE_PTS = 2.0
STALE_OPEN_MIN = 40          # an index quote older than this while the market is open is stale
SPARK_MAX = 80
HEADLINES_MAX = 20
HEADLINE_WINDOW_H = 24
SUMMARY_MAX = 300
UA = {"User-Agent": "Mozilla/5.0 (compatible; daily-prices market reader)"}   # generic, no owner or project
FINNHUB_NEWS = "https://finnhub.io/api/v1/news"
TREASURY_URL = ("https://home.treasury.gov/resource-center/data-chart-center/interest-rates/"
                "daily-treasury-rates.csv/{y}/all?type=daily_treasury_yield_curve&field_tdr_date_value={y}&page&_format=csv")


# ==========================================================================
# the US session calendar (Eastern time, NYSE holidays, early closes)
# ==========================================================================

def _nth_weekday(y, m, wd, n):
    """The n-th weekday ``wd`` (Mon=0) of month m; n=-1 is the last."""
    if n > 0:
        d = dt.date(y, m, 1)
        d += dt.timedelta(days=(wd - d.weekday()) % 7)
        return d + dt.timedelta(weeks=n - 1)
    d = dt.date(y + (m == 12), m % 12 + 1, 1) - dt.timedelta(days=1)
    return d - dt.timedelta(days=(d.weekday() - wd) % 7)


def et_offset_h(now_utc):
    """-4 in daylight time, -5 otherwise. Daylight time runs from 02:00 local on
    the second Sunday of March (07:00 UTC) to 02:00 local on the first Sunday of
    November (06:00 UTC)."""
    y = now_utc.year
    start = dt.datetime.combine(_nth_weekday(y, 3, 6, 2), dt.time(7), tzinfo=dt.timezone.utc)
    end = dt.datetime.combine(_nth_weekday(y, 11, 6, 1), dt.time(6), tzinfo=dt.timezone.utc)
    return -4 if start <= now_utc < end else -5


def to_et(now_utc):
    """A naive datetime on the Eastern wall clock."""
    return (now_utc + dt.timedelta(hours=et_offset_h(now_utc))).replace(tzinfo=None)


def et_to_utc(et_naive):
    """Eastern wall clock -> aware UTC (exact away from the 02:00 transition hours,
    which never hold a session)."""
    guess = et_naive.replace(tzinfo=dt.timezone.utc) + dt.timedelta(hours=5)
    return et_naive.replace(tzinfo=dt.timezone.utc) - dt.timedelta(hours=et_offset_h(guess))


def easter(y):
    """Gregorian Easter Sunday (the anonymous algorithm)."""
    a, b, c = y % 19, y // 100, y % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    l_ = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l_) // 451
    month = (h + l_ - 7 * m + 114) // 31
    day = (h + l_ - 7 * m + 114) % 31 + 1
    return dt.date(y, month, day)


def _observed(d):
    """Saturday -> the Friday before, Sunday -> the Monday after."""
    if d.weekday() == 5:
        return d - dt.timedelta(days=1)
    if d.weekday() == 6:
        return d + dt.timedelta(days=1)
    return d


# Unscheduled closures (national days of mourning); add as they are announced.
EXTRA_CLOSED = {"2025-01-09"}


def nyse_holidays(y):
    """NYSE full-day holidays of year y (rule-based). New Year's Day on a
    Saturday is NOT moved to the Friday before (NYSE rule 7.2)."""
    out = set()
    ny = dt.date(y, 1, 1)
    if ny.weekday() == 6:
        out.add(ny + dt.timedelta(days=1))
    elif ny.weekday() != 5:
        out.add(ny)
    out.add(_nth_weekday(y, 1, 0, 3))                   # Martin Luther King Jr. Day
    out.add(_nth_weekday(y, 2, 0, 3))                   # Washington's Birthday
    out.add(easter(y) - dt.timedelta(days=2))           # Good Friday
    out.add(_nth_weekday(y, 5, 0, -1))                  # Memorial Day
    if y >= 2022:
        out.add(_observed(dt.date(y, 6, 19)))           # Juneteenth
    out.add(_observed(dt.date(y, 7, 4)))                # Independence Day
    out.add(_nth_weekday(y, 9, 0, 1))                   # Labor Day
    out.add(_nth_weekday(y, 11, 3, 4))                  # Thanksgiving
    out.add(_observed(dt.date(y, 12, 25)))              # Christmas
    out.update(dt.date.fromisoformat(s) for s in EXTRA_CLOSED if s.startswith(str(y)))
    return out


def is_session(d):
    return d.weekday() < 5 and d not in nyse_holidays(d.year)


def close_time(d):
    """16:00, or 13:00 on the early-close days: July 3 (Mon-Thu), the day after
    Thanksgiving, December 24 (Mon-Thu)."""
    early = {_nth_weekday(d.year, 11, 3, 4) + dt.timedelta(days=1)}
    for m, dd in ((7, 3), (12, 24)):
        x = dt.date(d.year, m, dd)
        if x.weekday() <= 3:
            early.add(x)
    return dt.time(13) if d in early else dt.time(16)


def prev_session(d):
    d -= dt.timedelta(days=1)
    while not is_session(d):
        d -= dt.timedelta(days=1)
    return d


OPEN_T = dt.time(9, 30)
PRE_T = dt.time(4, 0)


def market_state(now_utc):
    """(state, session date). pre = 04:00 ET to the open on a session day; open =
    the open to the close; closed otherwise. The session is today from the open
    onward on a session day, else the last completed session."""
    et = to_et(now_utc)
    d, t = et.date(), et.time()
    if is_session(d):
        if t < OPEN_T:
            return ("pre" if t >= PRE_T else "closed"), prev_session(d)
        if t < close_time(d):
            return "open", d
        return "closed", d
    return "closed", prev_session(d)


def session_close_utc(d):
    return et_to_utc(dt.datetime.combine(d, close_time(d)))


# ==========================================================================
# helpers
# ==========================================================================

def iso(t):
    return t.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _num(v):
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(v) or math.isinf(v) else v


def _rnd(v, d=2):
    return None if v is None else round(v, d)


def _why(ex, secret=None):
    s = str(ex)
    if secret:
        s = s.replace(secret, "***")       # before the cut: a key straddling it would leave a prefix
    return "%s: %s" % (type(ex).__name__, s[:160])


def bars_for(bars, session):
    """(session bar, previous bar) from [(date, high, low, close)] sorted by date,
    or (None, None) when the symbol has no bar dated ``session``."""
    rows = [b for b in bars or [] if b[0] <= session and b[3] is not None]
    if not rows or rows[-1][0] != session or len(rows) < 2:
        return None, None
    return rows[-1], rows[-2]


def pct(last, prev):
    if last is None or not prev:
        return None
    return (last / prev - 1.0) * 100.0


# ==========================================================================
# index members (data/index_members.json)
# ==========================================================================

def max_loss(n_old):
    """How many names a fresh list may lose against the cached one: a few."""
    return max(3, int(round(0.01 * n_old)))


def member_rows(holdings):
    """[[yahoo symbol, name]] sorted by symbol, from rotation_members' parsed lines.
    Cash/futures are already gone (is_cash_line / the Invesco type filter);
    BRK.B is already BRK-B (candidates / bbg_yahoo). No weight: nothing here
    uses one, and issuer-derived figures stay out of this public file."""
    out, seen = [], set()
    for h in holdings:
        s = (h.get("sym") or "").strip().upper()
        if not s or s in seen:
            continue
        seen.add(s)
        out.append([s, rm.guard_safe(h.get("name") or "")])
    out.sort(key=lambda r: r[0])
    return out


def _slim(rows):
    """A cached list as [[symbol, name]] by symbol (an older cache carried a third column)."""
    return sorted(([str(r[0]), str(r[1])] for r in rows or [] if len(r) >= 2), key=lambda r: r[0])


def default_member_fetchers():
    def ssga(fund):
        return rm.parse_ssga(rm.fetch_ssga(fund))

    def invesco(fund):
        return rm.parse_invesco(rm._http(rm.INVESCO_URL.format(tk=fund)))
    return {"ssga": ssga, "invesco": invesco}


def refresh_members(prev, fetchers, today, log=print):
    """(doc, errors). One issuer request per index per day at most: an index
    already checked today keeps its cached list. A fresh parse is refused (the
    cached list kept) when it lost more than max_loss() names, or, with no
    cached list, when it is shorter than MIN_MEMBERS."""
    doc = {"indices": {k: _slim(v) for k, v in ((prev or {}).get("indices") or {}).items()},
           "sources": {k: dict(v) for k, v in ((prev or {}).get("sources") or {}).items()}}
    errors = {}
    for key, (_name, kind, fund) in MOVER_INDEX.items():
        src = doc["sources"].get(key) or {}
        if src.get("checked") == today and doc["indices"].get(key):
            continue
        try:
            asof, hs, n_file = fetchers[kind](fund)
            rows = member_rows(hs)
        except Exception as ex:  # noqa: BLE001
            errors[key] = "member list refresh failed (%s); cached list kept" % _why(ex)
            src["checked"] = today
            doc["sources"][key] = src
            continue
        old = doc["indices"].get(key) or []
        if old and len(rows) < len(old) - max_loss(len(old)):
            errors[key] = ("fresh %s list has %d names against %d cached; refused, cached list kept"
                           % (fund, len(rows), len(old)))
            src.update({"checked": today, "refused": {"n": len(rows), "asof": asof}})
        elif not old and len(rows) < MIN_MEMBERS[key]:
            errors[key] = "fresh %s list has only %d names; refused" % (fund, len(rows))
            src.update({"checked": today, "refused": {"n": len(rows), "asof": asof}})
        else:
            doc["indices"][key] = rows
            src = {"fund": fund, "issuer": ISSUER_LABEL[kind], "asof": asof, "checked": today,
                   "n_file": n_file, "n": len(rows)}
        doc["sources"][key] = src
        log("  members %s: %d names (%s file dated %s)%s" % (key, len(doc["indices"].get(key) or []), fund,
                                                           (src.get("asof") or "?"),
                                                           " REFUSED" if key in errors else ""))
    return doc, errors


def members_text(doc, now):
    """The members file, one member per line (small diffs), every line checked
    against the public repo's commit guard."""
    L = ["{", ' "generated_at": %s,' % json.dumps(iso(now)),
         ' "note": %s,' % json.dumps(
             "Index members as the tracking funds publish them each business day (S&P 500 = SPY and "
             "Dow 30 = DIA from State Street, Nasdaq 100 = QQQ from Invesco): Yahoo symbol and name, "
             "by symbol. Cash and futures lines dropped. Refreshed at most daily by home.py."),
         ' "sources": {']
    keys = [k for k in MOVER_INDEX if k in doc.get("sources", {})]
    for i, k in enumerate(keys):
        L.append("  %s: %s%s" % (json.dumps(k), json.dumps(doc["sources"][k], sort_keys=True),
                                 "," if i < len(keys) - 1 else ""))
    L.append(" },")
    L.append(' "indices": {')
    keys = [k for k in MOVER_INDEX if k in doc.get("indices", {})]
    for i, k in enumerate(keys):
        L.append("  %s: [" % json.dumps(k))
        rows = doc["indices"][k]
        for j, r in enumerate(rows):
            L.append("   %s%s" % (json.dumps(r, ensure_ascii=False), "," if j < len(rows) - 1 else ""))
        L.append("  ]%s" % ("," if i < len(keys) - 1 else ""))
    L.append(" }")
    L.append("}")
    bad = [ln for ln in L if rm.guard_trips(ln)]
    if bad:
        raise ValueError("%d members line(s) would trip the public repo's guard, first: %s" % (len(bad), bad[0][:120]))
    return "\n".join(L) + "\n"


def write_atomic(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    os.replace(tmp, path)


def load_json(path):
    try:
        with open(path, encoding="utf-8") as fh:
            j = json.load(fh)
        return j if isinstance(j, dict) else None
    except (OSError, ValueError):
        return None


# ==========================================================================
# Yahoo fetchers (replaced by fakes in test_home.py)
# ==========================================================================

def _frame_bars(df, sym, multi):
    sub = df[sym] if multi else df
    out = []
    for ts, row in sub.iterrows():
        c = _num(row.get("Close"))
        if c is None:
            continue
        out.append((ts.strftime("%Y-%m-%d"), _num(row.get("High")), _num(row.get("Low")), c))
    out.sort(key=lambda b: b[0])
    return out


def yahoo_daily(symbols):
    """{symbol: [(date, high, low, close)]} for the last ~5 sessions, one batched
    download, then one retry download for the symbols the first one missed."""
    import warnings
    import yfinance as yf
    warnings.filterwarnings("ignore")
    got = {}
    want = list(dict.fromkeys(symbols))
    for _attempt in range(2):
        if not want:
            break
        df = yf.download(want, period="5d", interval="1d", group_by="ticker", threads=True,
                         auto_adjust=False, actions=False, progress=False)
        multi = getattr(df.columns, "nlevels", 1) > 1
        have = set(df.columns.get_level_values(0)) if multi else set(want)
        for s in want:
            if s in have:
                try:
                    bars = _frame_bars(df, s, multi)
                except Exception:  # noqa: BLE001
                    bars = []
                if bars:
                    got[s] = bars
        want = [s for s in want if s not in got]
        if want:
            time.sleep(2)
    return got


def yahoo_intraday(sym):
    """{"time": epoch of the last trade or None, "spark": [(epoch, close)]} from
    5-minute bars over the last five days (filtered to the session later)."""
    import warnings
    import yfinance as yf
    warnings.filterwarnings("ignore")
    t = yf.Ticker(sym)
    h = t.history(period="5d", interval="5m", auto_adjust=False, actions=False, prepost=False)
    spark = []
    for ts, c in zip(h.index, h["Close"].tolist()):
        c = _num(c)
        if c is not None:
            spark.append((int(ts.timestamp()), c))
    meta = getattr(t, "history_metadata", None) or {}
    return {"time": meta.get("regularMarketTime"), "spark": spark}


def yahoo_last(sym):
    """{"last", "prev", "time"} from Yahoo's chart metadata (the last trade, its
    time, the previous close or settle) -- the macro strip's read. The batched
    daily bar can lag the last trade for futures (2026-12-08 review: CL=F
    showed the prior settle while a same-minute read differed)."""
    import warnings
    import yfinance as yf
    warnings.filterwarnings("ignore")
    t = yf.Ticker(sym)
    t.history(period="1d", interval="5m", auto_adjust=False, actions=False)
    m = getattr(t, "history_metadata", None) or {}
    return {"last": _num(m.get("regularMarketPrice")),
            "prev": _num(m.get("previousClose")) or _num(m.get("chartPreviousClose")),
            "time": m.get("regularMarketTime")}


def yahoo_quote(sym):
    """(last, previous close) from Yahoo's quote (fast_info): the second read
    the bad-tick rule compares a daily bar against."""
    import yfinance as yf
    fi = yf.Ticker(sym).fast_info
    return _num(getattr(fi, "last_price", None)), _num(getattr(fi, "previous_close", None))


def treasury_csv(year):
    req = urllib.request.Request(TREASURY_URL.format(y=year), headers=UA)
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.read().decode("utf-8-sig", "replace")


def finnhub_general(token):
    qs = urllib.parse.urlencode({"category": "general", "token": token})
    req = urllib.request.Request(FINNHUB_NEWS + "?" + qs, headers=UA)
    with urllib.request.urlopen(req, timeout=20) as resp:
        body = json.load(resp)
    if isinstance(body, dict) and body.get("error"):
        raise ValueError(str(body["error"])[:80])
    if not isinstance(body, list):
        raise ValueError("unexpected payload: " + type(body).__name__)
    return body


# ==========================================================================
# sections
# ==========================================================================

def build_indices(daily, intraday_fn, session, state, now, errors):
    out = []
    for key, name, sym in INDICES:
        bar, prev = bars_for(daily.get(sym), session.isoformat())
        row = {"key": key, "name": name, "sym": sym, "last": None, "prev_close": None, "chg_pct": None,
               "day_low": None, "day_high": None, "quote_time": None, "spark": [], "stale": True}
        if bar:
            row.update({"last": _rnd(bar[3]), "prev_close": _rnd(prev[3]), "chg_pct": _rnd(pct(bar[3], prev[3])),
                        "day_low": _rnd(bar[2]), "day_high": _rnd(bar[1])})
        qt = None
        try:
            intr = intraday_fn(sym) or {}
            if intr.get("time"):
                qt = dt.datetime.fromtimestamp(int(intr["time"]), tz=dt.timezone.utc)
            o = et_to_utc(dt.datetime.combine(session, OPEN_T)).timestamp()
            c = session_close_utc(session).timestamp()
            pts = [v for ts, v in intr.get("spark") or [] if o <= ts <= c]
            row["spark"] = [round(v, 2) for v in pts[-SPARK_MAX:]]
        except Exception as ex:  # noqa: BLE001
            errors["indices.%s" % key] = "intraday read failed (%s); no sparkline" % _why(ex)
        row["quote_time"] = iso(qt) if qt else None
        stale = bar is None
        if state == "open" and not stale:
            stale = qt is None or (now - qt).total_seconds() > STALE_OPEN_MIN * 60
        row["stale"] = stale
        out.append(row)
    if all(r["last"] is None for r in out):
        raise RuntimeError("no index priced for the %s session" % session)
    missing = [r["sym"] for r in out if r["last"] is None]
    if missing:
        errors["indices"] = "no bar for the session: " + ", ".join(missing)
    return out


_NAME_TAIL = {"INC", "INC.", "CORP", "CORP.", "CORPORATION", "CO", "CO.", "COMPANY", "COS", "PLC", "LTD", "LIMITED",
              "NV", "N.V.", "SA", "S.A.", "AG", "SE", "LP", "L.P.", "REIT", "NEW", "DEL", "THE", "/THE", "&",
              "CL", "CLASS", "A", "B", "C", "SHS", "ORD", "ADR", "COM", "-"}
_VOWELS = set("AEIOUY")


def display_name(raw):
    """A short display name: legal suffixes and share-class words off the end
    ('ALPHABET INC CL A' -> 'Alphabet'), all-capitals text in title case with
    short vowel-less words kept as capitals (CSX, TJX)."""
    # State Street writes '&' as '+' and an apostrophe-s as a lone S (MCDONALD S)
    words = (raw or "").replace(",", " ").replace("+", "&").split()
    words = [w[:-4] if w.upper().endswith("/THE") and len(w) > 4 else w for w in words]
    merged = []
    for w in words:
        if w in ("S", "s") and merged:
            merged[-1] += "'" + w
        else:
            merged.append(w)
    words = merged
    while len(words) > 1 and words[-1].upper() in _NAME_TAIL:
        words.pop()
    s = " ".join(words)
    if s and s == s.upper():
        s = " ".join(w if ((len(w) <= 4 and not (set(w) & _VOWELS)) or "&" in w or any(ch.isdigit() for ch in w))
                     else w[:1] + w[1:].lower() for w in s.split())
    return s or (raw or "")


def pretty_names(members):
    """symbol -> display name, preferring a source that writes mixed case."""
    out = {}
    for rows in members.values():
        for t, nm, *_ in rows:
            if t not in out or (out[t] == out[t].upper() and nm != nm.upper()):
                out[t] = nm
    return {t: display_name(n) for t, n in out.items()}


def rank(rows, n=TOP_N, reverse=False):
    """Top (reverse=False: biggest gain first) or bottom n, ties broken by ticker;
    a second share class of a company already listed is skipped."""
    key = (lambda r: (r["chg_pct"], r["t"])) if reverse else (lambda r: (-r["chg_pct"], r["t"]))
    out, cos = [], set()
    for r in sorted(rows, key=key):
        co = SAME_COMPANY.get(r["t"], r["t"])
        if co in cos:
            continue
        cos.add(co)
        out.append(r)
        if len(out) >= n:
            break
    return out


def build_movers(members, daily, quote_fn, session, asof, errors, degraded):
    out = {}
    names = pretty_names(members)
    for key, (name, _kind, _fund) in MOVER_INDEX.items():
        mem = members.get(key) or []
        rows, bad = [], []
        for t, nm, *_ in mem:
            bar, prev = bars_for(daily.get(t), session)
            if not bar:
                continue
            p = pct(bar[3], prev[3])
            if p is None:
                continue
            if abs(p) > BAD_TICK_PCT:
                try:
                    ql, qp = quote_fn(t)
                    qpct = pct(ql, qp)
                except Exception:  # noqa: BLE001
                    qpct = None
                if qpct is None or abs(qpct - p) > AGREE_PTS:
                    bad.append("%s bar %+.1f%% vs quote %s" % (t, p, "none" if qpct is None else "%+.1f%%" % qpct))
                    continue
            rows.append({"t": t, "name": names.get(t) or nm, "chg_pct": round(p, 2), "last": round(bar[3], 2)})
        blk = {"name": name, "members": len(mem), "priced": len(rows),
               "asof": asof.get(key) if isinstance(asof, dict) else asof,
               "adv": sum(1 for r in rows if r["chg_pct"] > 0), "dec": sum(1 for r in rows if r["chg_pct"] < 0),
               "top": [], "bottom": []}
        msgs = []
        if bad:
            msgs.append("dropped bad tick(s): " + "; ".join(bad))
        if not mem:
            msgs.append("no member list")
        if not mem or len(rows) < MIN_PRICED_SHARE * len(mem):
            blk["degraded"] = True
            degraded.append("movers.%s" % key)
            msgs.append("only %d of %d members priced (under %d%%); no top/bottom published"
                        % (len(rows), len(mem), int(MIN_PRICED_SHARE * 100)))
        else:
            blk["top"] = rank(rows)
            blk["bottom"] = rank(rows, reverse=True)
        if msgs:
            errors["movers.%s" % key] = "; ".join(msgs)
        out[key] = blk
    return out


def parse_treasury(text, col="2 Yr"):
    """[(date iso, value)] newest first from the Treasury daily par yield CSV."""
    rd = csv.DictReader(io.StringIO(text))
    if col not in (rd.fieldnames or []) or "Date" not in (rd.fieldnames or []):
        raise ValueError("Treasury CSV has no %r column (the source changed shape)" % col)
    out = []
    for r in rd:
        v = _num(r.get(col))
        m = re.match(r"(\d{2})/(\d{2})/(\d{4})$", (r.get("Date") or "").strip())
        if v is None or not m:
            continue
        out.append((dt.date(int(m.group(3)), int(m.group(1)), int(m.group(2))).isoformat(), v))
    out.sort(key=lambda x: x[0], reverse=True)
    return out


def build_macro(daily, treasury_fn, today, errors, last_fn=None):
    """Yahoo items read the last trade (last_fn: {last, prev, time}); the batched
    daily bar is the fallback, dated but with no quote time."""
    out = []
    for key, name, sym, unit, dec in MACRO:
        row = {"key": key, "name": name, "sym": sym, "last": None, "chg": None, "unit": unit, "asof": None,
               "quote_time": None}
        try:
            if sym.startswith("treasury:"):
                obs = parse_treasury(treasury_fn(today.year), sym.split(":", 1)[1])
                if len(obs) < 2:
                    obs += parse_treasury(treasury_fn(today.year - 1), sym.split(":", 1)[1])
                if len(obs) < 2:
                    raise ValueError("fewer than two observations")
                (d1, v1), (_d0, v0) = obs[0], obs[1]
                row.update({"sym": "UST 2Y (par)", "last": round(v1, dec), "chg": round(v1 - v0, 3), "asof": d1,
                            "intraday": False, "source": "US Treasury daily par yield curve (end of day)"})
            else:
                q, why_q = None, None
                if last_fn:
                    try:
                        q = last_fn(sym) or {}
                        if q.get("last") is None or not q.get("prev") or not q.get("time"):
                            why_q, q = "last-trade read incomplete", None
                    except Exception as ex:  # noqa: BLE001
                        why_q, q = "last-trade read failed (%s)" % _why(ex), None
                if q:
                    last, prev = q["last"], q["prev"]
                    qt = dt.datetime.fromtimestamp(int(q["time"]), tz=dt.timezone.utc)
                    row.update({"quote_time": iso(qt), "asof": to_et(qt).date().isoformat()})
                else:
                    bars = [b for b in daily.get(sym) or [] if b[3] is not None]
                    if len(bars) < 2:
                        raise ValueError("no quote" + ("; " + why_q if why_q else ""))
                    last, prev = bars[-1][3], bars[-2][3]
                    row["asof"] = bars[-1][0]
                    if why_q:
                        errors["macro.%s" % key] = why_q + "; daily bar used, no quote time"
                chg = (last - prev) if unit == "pp" else pct(last, prev)
                row.update({"last": round(last, dec), "chg": _rnd(chg, 3 if unit == "pp" else 2),
                            "intraday": True, "source": "Yahoo"})
        except Exception as ex:  # noqa: BLE001
            errors["macro.%s" % key] = _why(ex)
        out.append(row)
    if all(r["last"] is None for r in out):
        raise RuntimeError("no macro item priced")
    return out


def _norm_headline(s):
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()


# The relevance rule (2026-12-08 review section 7). Finnhub's general feed mixes market
# news with personal finance, stock-picking shows and lifestyle pieces. Dropped:
# those URL sections and headline words. Kept: only an item whose headline or summary
# names a macro or market subject -- no source is admitted wholesale (a wire also
# carries world news with no market angle). No top-up: fewer than HEADLINES_MAX is fine.
DROP_PATHS = ("/make-it/", "/investingclub/", "/video/")
DROP_HEAD = re.compile(r"^PODCAST|Cramer|retire|CFP|Kalshi|Polymarket|sports index", re.I)
# The review's word list, with the stems completed so they can match at a word end
# (Treasur -> Treasury/Treasuries, unemploy -> unemployment, sanction -> sanctions),
# plus commodities and central banks (gold, copper, crude, commodities, central bank).
KEEP_HEAD = re.compile(r"\b(Fed|FOMC|rates?|yields?|Treasur[a-z]*|inflation|CPI|PCE|jobs|payrolls?|unemploy[a-z]*|"
                       r"GDP|tariffs?|oil|OPEC|dollar|stocks?|S&P|Nasdaq|Dow|markets?|earnings|sanctions?|"
                       r"shutdown|deficit|bonds?|ECB|BOJ|recession|gold|copper|crude|commodit[a-z]*|"
                       r"central banks?|"
                       # widened 2026-12-08 (owner: "too thin"): economy, trade, credit, corporate actions,
                       # other central banks and currencies, energy and metals, market moves
                       r"econom[a-z]*|growth|trade|exports?|imports?|manufactur[a-z]*|PMI|retail sales|"
                       r"consumers?|spending|housing|mortgages?|wages?|layoffs?|hiring|labor|labour|"
                       r"budget|tax(?:es)?|debt|credit|banks?|lenders?|loans?|defaults?|bankruptc[a-z]*|"
                       r"downgrades?|Moody's|Fitch|IMF|World Bank|stimulus|bailout|"
                       r"BoE|Bank of England|Bank of Japan|PBOC|RBA|SNB|Powell|Lagarde|Bessent|"
                       r"euro|yen|yuan|sterling|pound|currenc[a-z]*|forex|bitcoin|crypto[a-z]*|"
                       r"shares|equit[a-z]*|futures|Wall Street|investors?|rall[a-z]*|sell-?off|"
                       r"IPOs?|mergers?|acquisitions?|takeovers?|buyouts?|buybacks?|dividends?|"
                       r"profits?|revenues?|forecasts?|guidance|"
                       r"energy|natural gas|LNG|gasoline|refiner[a-z]*|mining|mines?|steel|silver|"
                       r"chips?|semiconductors?|supply chains?|shipping|freight)\b", re.I)


def relevant(item):
    """True when a headline passes the relevance rule."""
    url, head = item.get("url") or "", item.get("headline") or ""
    if any(p in url for p in DROP_PATHS) or DROP_HEAD.search(head):
        return False
    return bool(KEEP_HEAD.search(head) or KEEP_HEAD.search(item.get("summary") or ""))


def select_headlines(raw, now, window_h=HEADLINE_WINDOW_H, cap=HEADLINES_MAX):
    """(items, dropped). Window -> newest first -> de-duplicate (same url, or the
    same headline text up to case and punctuation) -> the relevance rule ->
    cap. Items with no time, url or headline are dropped silently; ``dropped``
    counts the in-window, de-duplicated items the relevance rule removed."""
    cutoff = now.timestamp() - window_h * 3600
    rows = []
    for it in raw or []:
        if not isinstance(it, dict):
            continue
        try:
            ts = int(it.get("datetime") or 0)
        except (TypeError, ValueError):
            continue
        url = str(it.get("url") or "").strip()
        head = str(it.get("headline") or "").strip()
        if ts <= 0 or ts < cutoff or ts > now.timestamp() + 3600 or not url or not head:
            continue
        summ = str(it.get("summary") or "").strip()
        if len(summ) > SUMMARY_MAX:
            summ = summ[:SUMMARY_MAX - 1].rstrip() + "…"
        rows.append((ts, {"t": iso(dt.datetime.fromtimestamp(ts, tz=dt.timezone.utc)), "headline": head,
                          "source": str(it.get("source") or "").strip(), "url": url, "summary": summ}))
    rows.sort(key=lambda r: -r[0])
    out, urls, heads, dropped = [], set(), set(), 0
    for _ts, item in rows:
        h = _norm_headline(item["headline"])
        dup = item["url"] in urls or h in heads
        urls.add(item["url"])          # a dropped copy still claims its url and its text
        heads.add(h)
        if dup:
            continue
        if not relevant(item):
            dropped += 1
            continue
        if len(out) < cap:
            out.append(item)
    return out, dropped


# ==========================================================================
# the payload
# ==========================================================================

def build(now=None, members_prev=None, member_fetchers=None, daily_fn=None, intraday_fn=None,
          quote_fn=None, treasury_fn=None, news_fn=None, token=None, log=print, last_fn=None):
    """(payload, members doc). Every fetcher is injected so the tests run offline."""
    now = now or dt.datetime.now(dt.timezone.utc)
    state, session = market_state(now)
    sess = session.isoformat()
    errors, degraded = {}, []

    # members (cached file, refreshed at most daily)
    members_doc = members_prev or {}
    try:
        members_doc, merr = refresh_members(members_prev, member_fetchers or {}, now.date().isoformat(), log=log)
        for k, v in merr.items():
            errors["members.%s" % k] = v
    except Exception as ex:  # noqa: BLE001
        errors["members"] = _why(ex)
    members = members_doc.get("indices") or {}

    # daily bars: the small strip and the members in separate downloads, so one cannot sink the other
    small = [s for _k, _n, s in INDICES] + [m[2] for m in MACRO if not m[2].startswith("treasury:")]
    try:
        daily_small = daily_fn(small)
    except Exception as ex:  # noqa: BLE001
        daily_small = {}
        errors["quotes.indices_macro"] = _why(ex)
    member_syms = sorted({r[0] for rows in members.values() for r in rows})
    try:
        daily_members = daily_fn(member_syms) if member_syms else {}
    except Exception as ex:  # noqa: BLE001
        daily_members = {}
        errors["quotes.members"] = _why(ex)

    sections = {}
    try:
        sections["indices"] = build_indices(daily_small, intraday_fn, session, state, now, errors)
    except Exception as ex:  # noqa: BLE001
        sections["indices"] = []
        errors["indices"] = _why(ex)
        degraded.append("indices")

    # movers.asof: a real quote time. Closed or pre-market, the members' figures are the
    # session's official closes, so it is the session's close. Open, the member quotes come
    # from the same Yahoo pass as the index's own, so it is that index's last-trade time.
    basis = "today" if session == to_et(now).date() else "previous session"
    close_iso = iso(session_close_utc(session))
    qt_by = {r["key"]: r.get("quote_time") for r in sections["indices"]}
    asof = {k: ((qt_by.get(k) or iso(now)) if state == "open" else close_iso) for k in MOVER_INDEX}
    try:
        sections["movers"] = build_movers(members, daily_members, quote_fn, sess, asof, errors, degraded)
        for blk in sections["movers"].values():
            blk["basis"] = basis
    except Exception as ex:  # noqa: BLE001
        sections["movers"] = {}
        errors["movers"] = _why(ex)
        degraded.append("movers")
    for r in sections["indices"]:
        r["basis"] = basis

    try:
        sections["macro_strip"] = build_macro(daily_small, treasury_fn, now.date(), errors, last_fn=last_fn)
    except Exception as ex:  # noqa: BLE001
        sections["macro_strip"] = []
        errors["macro_strip"] = _why(ex)
        degraded.append("macro_strip")

    sections["headlines"], dropped, hnote = [], 0, ""
    if not token:
        errors["headlines"] = "FINNHUB_API_KEY is not set; no headlines"
        degraded.append("headlines")
    else:
        try:
            sections["headlines"], dropped = select_headlines(news_fn(token), now)
            if not sections["headlines"]:
                hnote = ("No economy or markets headlines in the last %d hours passed the relevance rule "
                         "(%d other items left out)." % (HEADLINE_WINDOW_H, dropped))
        except Exception as ex:  # noqa: BLE001
            errors["headlines"] = _why(ex, token)
            degraded.append("headlines")

    srcs = members_doc.get("sources") or {}
    payload = {
        "generated_at": iso(now),
        "session": sess,
        "market_state": state,
        "source": SOURCE,
        "note": ("Index levels and member prices are Yahoo Finance quotes, delayed up to about 15 minutes "
                 "(index feeds vary). chg_pct is the last price against the previous session's official "
                 "close. session is the US session the figures belong to: before the 09:30 ET open, on "
                 "weekends and on holidays it is the last completed session. Movers rank each index's "
                 "members (from the tracking fund's daily file, dated in members_asof) by today's percent "
                 "change; a member with no quote is counted in members but not in priced; under 90 "
                 "percent priced, no top or bottom list is published; a move over 35 percent that a second "
                 "quote does not confirm within 2 points is dropped. Yields change in percentage points "
                 "(pp), everything else in percent; the 2-year is the Treasury's end-of-day par yield, "
                 "dated in its asof. Futures, FX and bitcoin are the last trade (quote_time) against "
                 "Yahoo's previous close or settle. basis says which day a figure describes: 'today' or "
                 "'previous session' (pre-market, weekends, holidays). movers asof is the session close, "
                 "or while open the index's own last-quote time from the same pass. Headlines keep wire and "
                 "financial-press sources and headlines naming a macro or market subject; "
                 "headlines_dropped counts the rest. next_refresh is the next scheduled pass (nominal slot; "
                 "it usually lands 5 to 20 minutes later)."),
        "next_refresh": iso(next_refresh(now)),
        "indices": sections["indices"],
        "movers": sections["movers"],
        "members_asof": {k: (srcs.get(k) or {}).get("asof") for k in MOVER_INDEX},
        "macro_strip": sections["macro_strip"],
        "headlines": sections["headlines"],
        "headlines_dropped": dropped,
        "errors": errors,
        "degraded": degraded,
    }
    if hnote:
        payload["headlines_note"] = hnote
    return payload, members_doc


def next_refresh(now):
    """The next nominal slot of a workflow that runs home.py, all dispatched by the
    cron-dispatch Worker on weekdays (Mon-Fri, holidays included): overnight.yml
    11:30 UTC, intraday-prices.yml :03, :23 and :43 from 09:03 to 15:43 ET,
    daily-prices.yml 22:00 UTC."""
    for i in range(8):
        d = (now + dt.timedelta(days=i)).date()
        if d.weekday() >= 5:
            continue
        slots = [dt.datetime.combine(d, dt.time(11, 30), tzinfo=dt.timezone.utc),
                 dt.datetime.combine(d, dt.time(22, 0), tzinfo=dt.timezone.utc)]
        for h in range(9, 16):
            for m in (3, 23, 43):
                slots.append(et_to_utc(dt.datetime.combine(d, dt.time(h, m))))
        later = sorted(s for s in slots if s > now)
        if later:
            return later[0]
    return now + dt.timedelta(days=1)


def print_table(p):
    print("home: session %s, market %s, generated %s" % (p["session"], p["market_state"], p["generated_at"]))
    for r in p["indices"]:
        print("  %-22s %-7s %11s %8s  spark %2d  %s%s" % (
            r["name"], r["sym"], "-" if r["last"] is None else "%.2f" % r["last"],
            "-" if r["chg_pct"] is None else "%+.2f%%" % r["chg_pct"], len(r["spark"]),
            r["quote_time"] or "-", "  STALE" if r["stale"] else ""))
    for k, b in p["movers"].items():
        print("  movers %s: %d/%d priced, %d up / %d down%s" % (k, b["priced"], b["members"], b["adv"], b["dec"],
                                                              "  DEGRADED" if b.get("degraded") else ""))
        print("    top:    " + ", ".join("%s %+.2f%%" % (x["t"], x["chg_pct"]) for x in b["top"]))
        print("    bottom: " + ", ".join("%s %+.2f%%" % (x["t"], x["chg_pct"]) for x in b["bottom"]))
    print("  macro: %d of %d priced; headlines: %d" % (sum(1 for m in p["macro_strip"] if m["last"] is not None),
                                                      len(p["macro_strip"]), len(p["headlines"])))
    for k, v in p["errors"].items():
        print("  error %s: %s" % (k, v))


def write_outputs(payload, mdoc, prev, out_path, members_path):
    """The members file (when it changed), then home.json. A members write that
    fails -- its text would trip the public repo's guard, or the disk -- is
    recorded in the payload's errors and never stops home.json."""
    changed = any(mdoc.get(k) != (prev or {}).get(k) for k in ("indices", "sources"))
    if mdoc.get("indices") and changed:
        try:
            write_atomic(members_path, members_text(mdoc, dt.datetime.now(dt.timezone.utc)))
        except Exception as ex:  # noqa: BLE001
            payload["errors"]["members"] = "member list not written (%s); previous file kept" % _why(ex)
    write_atomic(out_path, json.dumps(payload, indent=1, ensure_ascii=False) + "\n")


def main(argv=None):
    ap = argparse.ArgumentParser(description="Write data/home.json.")
    ap.add_argument("--out", default=OUT_PATH)
    ap.add_argument("--members", default=MEMBERS_PATH)
    ap.add_argument("--stdout", action="store_true")
    a = ap.parse_args(argv)
    token = os.environ.get("FINNHUB_API_KEY") or None
    prev = load_json(a.members)
    t0 = time.time()
    payload, mdoc = build(members_prev=prev, member_fetchers=default_member_fetchers(), daily_fn=yahoo_daily,
                          intraday_fn=yahoo_intraday, quote_fn=yahoo_quote, treasury_fn=treasury_csv,
                          news_fn=finnhub_general, token=token, last_fn=yahoo_last)
    secs = time.time() - t0
    if a.stdout:
        print(json.dumps(payload, indent=1))
        return 0
    write_outputs(payload, mdoc, prev, a.out, a.members)
    print_table(payload)
    print("home: built in %.1f s -> %s" % (secs, a.out))
    ok = any(r["last"] is not None for r in payload["indices"]) or any(
        b["top"] for b in payload["movers"].values())
    return 0 if ok else 2


if __name__ == "__main__":
    sys.exit(main())
