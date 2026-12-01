#!/usr/bin/env python3
"""
Event views: a fixed list of tickers measured against dated reference closes,
written to data/event_view.json for the jr-dash Technicals card.

    python event_view.py              # prices.db only; no network, about a second
    python event_view.py --check      # validate an existing data/event_view.json

Owner, 2026-12-01, of a table built in chat: "add this table to the dashboard".

THE DEFINITION IS DATA. event_views.json (tracked, beside this file) lists each
view: its title and caption, the row groups and labels, the trailing window for
the high, and the reference columns as {key, date, head, sub, note}. A later
view, or a moved date, is an edit to that file, not to this one.

WHAT IS WRITTEN, per view and per ticker (settled daily closes only):

  first   the first date of the ticker's price history
  last    the last settled close {d, c}; prev, the settled close before it
  refs    per reference key, the settled close on or before the reference
          date {d, c} -- d is the session actually used, so a reference date
          that fell on a weekend or holiday reads the session before it; or
          {d: null, c: null, why} when the history starts after that date
  high    the highest CLOSE over the trailing `high_weeks` weeks ending at the
          last settled close {c, d, since}, with short=true and the history's
          first date when the history is shorter than the window

Closes are the stored `close` column: fetch_prices re-bases every older row on
a split (close *= k_split), so the series is split-adjusted on the same footing
as technicals.py's levels, and it compares directly with a live quote. Dividend
adjustment (adj_close) is deliberately NOT applied: these are price moves.

A ticker the definition names but prices.db does not carry is written with a
`why` and no numbers; it never stops the run. The board computes the distances
(price / reference - 1) itself, from the live quote when one is fresh.

DISPLAY ONLY. Nothing here is a signal the board acts on.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import date, datetime, timedelta, timezone

import pricedb

HERE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(HERE, "data")
DB_PATH = os.path.join(HERE, "prices.db")
DEF_PATH = os.path.join(HERE, "event_views.json")
OUT_PATH = os.path.join(DATA_DIR, "event_view.json")
SCHEMA = 1
MAX_BYTES = 64 * 1024

# Words the card's own text may not use (the board register: description, never
# advice or forecast). Checked on every text field the definition carries.
ADVICE = re.compile(
    r"\b(buy\w*|sell\w*|should|will|likely|target\w*|recommend\w*|hold\w*|trim\w*|add|adds|"
    r"bounce\w*|support\w*|bottom\w*|bullish|bearish)\b", re.I)
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _r(x):
    return None if x is None else round(float(x), 4)


def load_def(path=DEF_PATH):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def def_problems(d):
    """Problems with a definition, as strings; [] when it is usable."""
    probs = []
    views = (d or {}).get("views")
    if not isinstance(views, list) or not views:
        return ["no views"]
    ids = set()
    for v in views:
        vid = v.get("id")
        if not vid or vid in ids:
            probs.append("view id missing or repeated: %r" % vid)
        ids.add(vid)
        if not v.get("title"):
            probs.append("%s: no title" % vid)
        hw = v.get("high_weeks")
        if not isinstance(hw, int) or hw < 1:
            probs.append("%s: high_weeks %r" % (vid, hw))
        keys = set()
        for r in v.get("refs") or []:
            k = r.get("key")
            if not k or k in keys:
                probs.append("%s: ref key missing or repeated: %r" % (vid, k))
            keys.add(k)
            if not DATE_RE.match(str(r.get("date") or "")):
                probs.append("%s: ref %s date %r" % (vid, k, r.get("date")))
            if not r.get("head"):
                probs.append("%s: ref %s has no head" % (vid, k))
        if not keys:
            probs.append("%s: no refs" % vid)
        seen = set()
        groups = v.get("groups") or []
        if not groups:
            probs.append("%s: no groups" % vid)
        for g in groups:
            if not g.get("label") or not g.get("rows"):
                probs.append("%s: a group without a label or rows" % vid)
            for row in g.get("rows") or []:
                t = row.get("t")
                if not t or t in seen:
                    probs.append("%s: ticker missing or repeated: %r" % (vid, t))
                seen.add(t)
        texts = [v.get("title"), v.get("caption")] + [g.get("label") for g in groups] + \
                [row.get("label") for g in groups for row in g.get("rows") or []] + \
                [r.get(f) for r in v.get("refs") or [] for f in ("head", "sub", "note")]
        for s in texts:
            m = ADVICE.search(s or "")
            if m:
                probs.append("%s: advice or forecast word %r in %r" % (vid, m.group(0), s))
    return probs


def load_closes(conn, ticker):
    """[(date, close)] in date order: the stored, split-adjusted close."""
    return conn.execute(
        "SELECT date, close FROM daily_prices WHERE ticker=? AND close IS NOT NULL ORDER BY date",
        (ticker,)).fetchall()


def ref_close(rows, on):
    """The last (date, close) on or before `on`; None when the history starts after it."""
    best = None
    for d, c in rows:
        if d > on:
            break
        best = (d, c)
    return best


def high_close(rows, weeks):
    """Highest close over the `weeks` weeks ending at the last row: (close, date, since,
    short). The window opens the day after last - weeks; ties keep the LATER date (the
    most recent time the level was reached). short = the history starts inside the window."""
    last = date.fromisoformat(rows[-1][0])
    opens = (last - timedelta(weeks=weeks)).isoformat()
    win = [(d, c) for d, c in rows if d > opens]
    best = None
    for d, c in win:
        if best is None or c >= best[1]:
            best = (d, c)
    short = rows[0][0] > opens
    return best[1], best[0], win[0][0], short


def ticker_row(rows, refs, weeks):
    if not rows:
        return {"why": "no price history in prices.db"}
    out = {"first": rows[0][0],
           "last": {"d": rows[-1][0], "c": _r(rows[-1][1])},
           "prev": ({"d": rows[-2][0], "c": _r(rows[-2][1])} if len(rows) > 1 else None),
           "refs": {}}
    for r in refs:
        got = ref_close(rows, r["date"])
        if got is None:
            out["refs"][r["key"]] = {"d": None, "c": None,
                                     "why": "price history starts %s, after %s" % (rows[0][0], r["date"])}
        else:
            out["refs"][r["key"]] = {"d": got[0], "c": _r(got[1])}
    c, d, since, short = high_close(rows, weeks)
    out["high"] = {"c": _r(c), "d": d, "since": since, "weeks": weeks, "short": short}
    return out


def build(defn, closes_of):
    """defn: the definition; closes_of(ticker) -> [(date, close)]. Returns the payload body."""
    views, lasts = [], []
    for v in defn["views"]:
        rows = {}
        for g in v["groups"]:
            for row in g["rows"]:
                t = row["t"]
                rows[t] = ticker_row(closes_of(t), v["refs"], v["high_weeks"])
                if "last" in rows[t]:
                    lasts.append(rows[t]["last"]["d"])
        views.append({
            "id": v["id"], "title": v["title"], "caption": v.get("caption") or "",
            "high_weeks": v["high_weeks"],
            "refs": [{k: r.get(k) for k in ("key", "date", "head", "sub", "note")} for r in v["refs"]],
            "groups": [{"label": g["label"],
                        "rows": [{"t": r["t"], "label": r.get("label") or r["t"]} for r in g["rows"]]}
                       for g in v["groups"]],
            "tickers": rows,
        })
    return {"schema": SCHEMA, "asof": max(lasts) if lasts else None, "views": views}


def check(path=OUT_PATH, max_bytes=MAX_BYTES):
    """Problems with a written payload, as strings; [] when it is good."""
    probs = []
    try:
        size = os.path.getsize(path)
        with open(path, encoding="utf-8") as f:
            txt = f.read()
        j = json.loads(txt)
    except (OSError, ValueError) as e:
        return ["unreadable: %s" % type(e).__name__]
    if size > max_bytes:
        probs.append("size %d bytes over %d" % (size, max_bytes))
    for k in ("schema", "asof", "generated_at", "views"):
        if k not in j:
            probs.append("missing key %s" % k)
    if j.get("schema") != SCHEMA:
        probs.append("schema %r" % j.get("schema"))
    probs += def_problems(j)
    for v in j.get("views") or []:
        tk = v.get("tickers") or {}
        keys = [r.get("key") for r in v.get("refs") or []]
        for g in v.get("groups") or []:
            for row in g.get("rows") or []:
                t = row.get("t")
                x = tk.get(t)
                if not isinstance(x, dict):
                    probs.append("%s: no entry for %s" % (v.get("id"), t))
                    continue
                if "why" in x and "last" not in x:
                    continue
                if not isinstance((x.get("last") or {}).get("c"), (int, float)):
                    probs.append("%s: %s has no last close" % (v.get("id"), t))
                for k in keys:
                    rc = (x.get("refs") or {}).get(k)
                    if not isinstance(rc, dict) or (rc.get("c") is None and not rc.get("why")):
                        probs.append("%s: %s ref %s is neither a close nor a reason" % (v.get("id"), t, k))
                h = x.get("high") or {}
                if not isinstance(h.get("c"), (int, float)) or not h.get("d"):
                    probs.append("%s: %s has no high" % (v.get("id"), t))
                elif (x.get("last") or {}).get("c") is not None and h["c"] < x["last"]["c"]:
                    probs.append("%s: %s high %s under its last close" % (v.get("id"), t, h["c"]))
    if "NaN" in txt or "Infinity" in txt:
        probs.append("non-finite number")
    from exhaustion import GUARD     # the public repo's one guard list (test_guard_words.py)
    m = GUARD.search(txt)
    if m:
        probs.append("guard word %r in a public payload" % m.group(0))
    return probs


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--db", default=DB_PATH)
    ap.add_argument("--defs", default=DEF_PATH)
    ap.add_argument("--out", default=OUT_PATH)
    ap.add_argument("--check", action="store_true", help="validate an existing payload and exit")
    a = ap.parse_args(argv)
    if a.check:
        probs = check(a.out)
        for p in probs:
            print("event_view --check: " + p, file=sys.stderr)
        print("event_view --check: %s" % ("ok" if not probs else "%d problem(s)" % len(probs)))
        return 1 if probs else 0
    defn = load_def(a.defs)
    probs = def_problems(defn)
    if probs:
        for p in probs:
            print("event_view: definition: " + p, file=sys.stderr)
        return 1
    conn = pricedb.connect(a.db, readonly=True)
    try:
        body = build(defn, lambda t: load_closes(conn, t))
    finally:
        conn.close()
    if not body["asof"]:
        print("event_view: no ticker has any price history", file=sys.stderr)
        return 1
    body["generated_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    tmp = a.out + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(body, f, separators=(",", ":"), sort_keys=True, allow_nan=False, ensure_ascii=False)
    os.replace(tmp, a.out)
    probs = check(a.out)
    for v in body["views"]:
        miss = [t for t, x in v["tickers"].items() if "last" not in x]
        short = [t for t, x in v["tickers"].items() if (x.get("high") or {}).get("short")]
        print("event_view: %s asof %s, %d tickers, missing %s, short history %s, %d bytes" % (
            v["id"], body["asof"], len(v["tickers"]), ",".join(miss) or "none",
            ",".join(short) or "none", os.path.getsize(a.out)))
    for p in probs:
        print("event_view --check: " + p, file=sys.stderr)
    return 1 if probs else 0


if __name__ == "__main__":
    sys.exit(main())
