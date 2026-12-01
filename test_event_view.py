#!/usr/bin/env python3
"""Offline tests for event_view.py: the reference close on or before a date
(weekend and holiday), a history that starts after the date (null with a
reason), the trailing 52-week closing high with its date and the short-history
flag, a ticker with no history, the definition and payload checks each with a
control that fails them, and an end-to-end run through pricedb on a temp
database that reproduces the shipped definition's row order.

    python test_event_view.py
"""
import json
import os
import shutil
import sys
import tempfile
from datetime import date, timedelta

import event_view as EV
import pricedb

fails = 0
count = 0


def ok(name, cond, detail=""):
    global fails, count
    count += 1
    print("  %s  %s%s" % ("PASS" if cond else "FAIL", name, "" if cond or not detail else "  (%s)" % (detail,)))
    if not cond:
        fails += 1


def weekdays(start, end):
    d, out = date.fromisoformat(start), []
    while d.isoformat() <= end:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d += timedelta(days=1)
    return out


REFS = [{"key": "low", "date": "2026-11-20", "head": "Since Nov 20"},
        {"key": "pre", "date": "2026-11-08", "head": "Against Nov 6"}]   # a Sunday on purpose

print("reference close")
rows = [(d, 100.0 + i) for i, d in enumerate(weekdays("2025-11-03", "2026-11-30"))]
by = dict(rows)
ok("a session date reads its own close", EV.ref_close(rows, "2026-11-20") == ("2026-11-20", by["2026-11-20"]))
ok("a Sunday reads the Friday before it", EV.ref_close(rows, "2026-11-08") == ("2026-11-06", by["2026-11-06"]))
holiday = [r for r in rows if r[0] != "2026-11-26"]
ok("a holiday reads the session before it", EV.ref_close(holiday, "2026-11-26") == ("2026-11-25", by["2026-11-25"]))
ok("a date before the history -> None", EV.ref_close(rows, "2025-01-01") is None)
ok("control: a date after the history is the last row, not None", EV.ref_close(rows, "2027-01-01") == rows[-1])

print("trailing 52-week closing high")
spike = [(d, (500.0 if d == "2025-12-01" else 900.0 if d == "2025-11-28" else c)) for d, c in rows]
c, d, since, short = EV.high_close(spike, 52)
# the window opens the day after 2026-11-30 - 52 weeks = 2025-12-01: 2025-11-28's 900 is OUTSIDE it
ok("a close just outside the window does not count", c != 900.0, (c, d))
ok("the window's first session is 2025-12-02", since == "2025-12-02", since)
ok("rising series: the high is the last close, dated", (c, d) == (rows[-1][1], rows[-1][0]), (c, d))
ok("long history -> short is False", short is False)
mid = [(dd, (999.0 if dd == "2026-06-30" else cc)) for dd, cc in rows]
ok("an interior peak is found with its date", EV.high_close(mid, 52)[:2] == (999.0, "2026-06-30"))
tie = [(dd, (999.0 if dd in ("2026-03-02", "2026-06-30") else cc)) for dd, cc in rows]
ok("a tie keeps the later date", EV.high_close(tie, 52)[1] == "2026-06-30")
young = [r for r in rows if r[0] >= "2026-07-10"]
c2, d2, since2, short2 = EV.high_close(young, 52)
ok("history from 2026-07-10 -> short, since = its first date", short2 is True and since2 == "2026-07-10", (short2, since2))

print("ticker row")
x = EV.ticker_row(rows, REFS, 52)
ok("first / last / prev", x["first"] == rows[0][0] and x["last"] == {"d": "2026-11-30", "c": rows[-1][1]}
   and x["prev"]["d"] == "2026-11-27", x)
ok("both refs carry a close and the session used", x["refs"]["low"]["d"] == "2026-11-20" and x["refs"]["pre"]["d"] == "2026-11-06")
late = [r for r in rows if r[0] >= "2026-11-10"]
y = EV.ticker_row(late, REFS, 52)
ok("history after a ref date -> null close with a reason", y["refs"]["pre"]["c"] is None and "after 2026-11-08" in y["refs"]["pre"]["why"], y["refs"]["pre"])
ok("...while the later ref still reads", y["refs"]["low"]["c"] == by["2026-11-20"])
ok("no history -> a reason, no numbers", EV.ticker_row([], REFS, 52) == {"why": "no price history in prices.db"})

print("definition checks")
DEF = EV.load_def()
ok("the shipped definition is clean", EV.def_problems(DEF) == [], EV.def_problems(DEF))
order = [r["t"] for g in DEF["views"][0]["groups"] for r in g["rows"]]
ok("the shipped view lists the 22 tickers in the table's order",
   order == ["SMH", "KLAC", "AMAT", "LRCX", "ASML", "NVDA", "MU", "SKHY", "SNDK", "WDC", "STX", "DRAM", "EWY",
             "COHR", "LITE", "CRWV", "NBIS", "IREN", "APLD", "WULF", "ORCL", "SPY"], order)
ok("the reference dates are data: 2026-11-20 and 2026-11-06",
   [(r["key"], r["date"]) for r in DEF["views"][0]["refs"]] == [("low", "2026-11-20"), ("pre", "2026-11-06")])


def broken(mut):
    d = json.loads(json.dumps(DEF))
    mut(d["views"][0])
    return EV.def_problems(d)


ok("control: an advice word in the caption fails", any("advice" in p for p in broken(lambda v: v.update(caption="Names to buy now"))))
ok("control: 'bounce' in a head fails", any("advice" in p for p in broken(lambda v: v["refs"][0].update(head="Bounce off Nov 20"))))
ok("control: a repeated ticker fails", any("repeated" in p for p in broken(lambda v: v["groups"][0]["rows"].append({"t": "NVDA"}))))
ok("control: a bad ref date fails", any("date" in p for p in broken(lambda v: v["refs"][0].update(date="Nov 20"))))
ok("control: no refs fails", any("no refs" in p for p in broken(lambda v: v.update(refs=[]))))
ok("control: high_weeks 0 fails", any("high_weeks" in p for p in broken(lambda v: v.update(high_weeks=0))))
ok("control: no views fails", EV.def_problems({"views": []}) == ["no views"])

print("end to end through pricedb (temp database)")
tmp = tempfile.mkdtemp()
db = os.path.join(tmp, "prices.db")
conn = pricedb.connect(db)
pricedb.init_db(conn)
bars = []
for t in order:
    if t == "WULF":
        continue                                   # a ticker the database does not carry
    start = "2026-07-10" if t == "SKHY" else "2026-04-02" if t == "DRAM" else "2025-06-02"
    for i, d in enumerate(weekdays(start, "2026-11-30")):
        bars.append((t, d, None, None, None, 50.0 + (i % 40), None, 1000, "test", "2026-11-30T22:00:00Z"))
pricedb.upsert_daily(conn, bars)
conn.commit()
conn.close()
out = os.path.join(tmp, "event_view.json")
rc = EV.main(["--db", db, "--out", out])
ok("the run exits 0", rc == 0, rc)
P = json.load(open(out, encoding="utf-8"))
V = P["views"][0]
ok("asof is the last settled session", P["asof"] == "2026-11-30", P["asof"])
ok("a missing ticker is written with a reason", V["tickers"]["WULF"] == {"why": "no price history in prices.db"})
ok("SKHY and DRAM are flagged short, with their first dates",
   V["tickers"]["SKHY"]["high"]["short"] and V["tickers"]["SKHY"]["first"] == "2026-07-10"
   and V["tickers"]["DRAM"]["high"]["short"] and V["tickers"]["DRAM"]["first"] == "2026-04-02")
ok("NVDA is not short", V["tickers"]["NVDA"]["high"]["short"] is False)
ok("the payload echoes the groups and labels", V["groups"][1]["rows"][1] == {"t": "SKHY", "label": "SK Hynix (SKHY)"})
ok("--check passes the written file", EV.check(out) == [], EV.check(out))
rc2 = EV.main(["--db", db, "--out", out])
P2 = json.load(open(out, encoding="utf-8"))
P.pop("generated_at"); P2.pop("generated_at")
ok("a rerun is identical apart from the stamp", rc2 == 0 and P == P2)


def bad_payload(mut):
    j = json.load(open(out, encoding="utf-8"))
    mut(j)
    p = os.path.join(tmp, "bad.json")
    with open(p, "w", encoding="utf-8") as f:
        f.write(json.dumps(j) if not isinstance(j, str) else j)
    return EV.check(p)


ok("control: a guard word in the payload fails", any("guard word" in p for p in bad_payload(
    lambda j: j["views"][0].update(caption="the names in the account"))))
ok("control: a dropped ticker fails", any("no entry for NVDA" in p for p in bad_payload(
    lambda j: j["views"][0]["tickers"].pop("NVDA"))))
ok("control: a ref with neither close nor reason fails", any("neither" in p for p in bad_payload(
    lambda j: j["views"][0]["tickers"]["NVDA"]["refs"].update(low={"d": None, "c": None}))))
ok("control: a high under the last close fails", any("under its last close" in p for p in bad_payload(
    lambda j: j["views"][0]["tickers"]["NVDA"]["high"].update(c=1.0))))
ok("control: a missing generated_at fails", any("generated_at" in p for p in bad_payload(lambda j: j.pop("generated_at"))))
ok("control: an oversized file fails", any("size" in p for p in [*EV.check(out, max_bytes=100)]))

print("the shipped payload, when present")
if os.path.exists(EV.OUT_PATH):
    ok("data/event_view.json passes --check", EV.check(EV.OUT_PATH) == [], EV.check(EV.OUT_PATH))
else:
    print("  SKIP  data/event_view.json not written yet")

shutil.rmtree(tmp, ignore_errors=True)
print("\n%d checks, %d failed" % (count, fails))
sys.exit(1 if fails else 0)
