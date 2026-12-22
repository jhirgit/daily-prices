#!/usr/bin/env python3
"""
health.py (review M1): each silent failure path reads as DEGRADED, offline.

A temp data dir of minimal payloads that the real emitters would write, healthy
first (a positive control: status ok, nothing listed), then one fault at a time.

Run:  python test_health.py
"""

import datetime as dt
import json
import os
import shutil
import sys
import tempfile

import health as H
import pricedb

FAILS = []


def check(name, got, want):
    ok = got == want
    print(f"  {'PASS' if ok else 'FAIL'}  {name}: got {got!r}" + ("" if ok else f", want {want!r}"))
    if not ok:
        FAILS.append(name)


S = "2026-09-25"                    # a Friday
AT = dt.datetime(2026, 9, 25, 22, 40, tzinfo=dt.timezone.utc)


def healthy():
    tick = {t: {"asof": S} for t in ("SPY", "NVDA", "MU")}
    return {
        "latest.json": {"generated_at": S + "T22:06:00Z", "session": S, "lagging": [],
                        "tickers": [{"ticker": t, "date": S} for t in ("SPY", "NVDA", "MU")]},
        "technicals.json": {"generated_at": S + "T22:06:00Z", "tickers": tick, "regime": {"asof": S}},
        "closes.json": {"generated_at": S + "T22:06:00Z", "asof": S, "tickers": tick},
        "crowd.json": {"generated_at": S + "T22:06:00Z", "tickers": tick},
        "rotation_members.json": {"generated_at": S + "T22:20:00Z", "asof": S, "rows": {}, "errors": {}},
        "rotation_phase.json": {"generated_at": S + "T22:21:00Z", "asof": S, "rows": {}, "errors": {}},
        "rotation_corr.json": {"generated_at": S + "T22:22:00Z", "asof": S, "rows": {}, "errors": {}},
        "rotation_fundamentals.json": {"generated_at": S + "T22:24:00Z", "asof": S, "status": "ok", "rows": {}},
        "exhaustion.json": {"generated_at": S + "T22:22:00Z", "asof": S, "universes": {}},
        "event_view.json": {"generated_at": S + "T22:22:00Z", "asof": S, "views": []},
        "thesis_gauge.json": {"generated_at": S + "T22:06:00Z", "asof": S, "inputs": []},
        "options_flow.json": {"generated_at": S + "T22:09:00Z", "as_of": S, "names": {"NVDA": {}}},
        "earnings_dates.json": {"generated_at": S + "T22:07:00Z", "dates": {}, "errors": {}},
        "earnings_detected.json": {"generated_at": S + "T22:07:00Z", "names": {},
                                   "counts": {"errors": 0, "overdue": 0}},
        "overnight.json": {"generated_at": S + "T11:31:00Z",
                           "groups": [{"group": "Asia", "items": [{"ticker": "^N225", "last": 1.0}]}]},
        "news.json": {"generated_at": S + "T11:31:00Z", "names": {"NVDA": []}, "empty": ["MU"],
                      "unavailable": []},
        "intraday.json": {"as_of": S + "T19:45:00Z", "quotes": [], "errors": []},
        "insiders_12m.json": {"generated_at": "2026-09-19T16:10:11Z", "tickers": {"NVDA": {"status": "ok"}}},
        "flows.json": {"generated_at": S + "T22:20:00Z", "asof": S, "funds": {}},
        "fundamentals.json": {"generated_at": "2026-09-24T22:50:00Z", "names": {"NVDA": {}}, "errors": {}},
        "valuation.json": {"generated_at": "2026-09-24T22:51:00Z", "names": {"NVDA": {}}},
        "home.json": {"generated_at": S + "T22:05:00Z", "session": S, "indices": [], "errors": {}, "degraded": []},
    }


def make_db(path, closes):
    conn = pricedb.connect(path)
    pricedb.init_db(conn)
    pricedb.upsert_daily(conn, [(t, d, c, c, c, c, c, 1, "test", "t") for t, d, c in closes])
    conn.commit()
    conn.close()
    return path


def run(payloads, steps="", drop=(), raw=None, now=AT, jobs="", quotes=None):
    d = tempfile.mkdtemp(prefix="health_")
    for name, j in payloads.items():
        if name in drop:
            continue
        with open(os.path.join(d, name), "w", encoding="utf-8") as fh:
            fh.write(json.dumps(j) if raw is None or name not in raw else raw[name])
    tk = os.path.join(d, "tickers.txt")
    with open(tk, "w", encoding="utf-8") as fh:
        fh.write("SPY\nNVDA\nMU\n")
    try:
        return H.build(d, tk, steps_env=steps, jobs_env=jobs, now=now,
                       db=quotes and make_db(os.path.join(d, "prices.db"), quotes))
    finally:
        shutil.rmtree(d, ignore_errors=True)


print("# positive control: a healthy run")
h = run(healthy())
check("status ok", h["status"], "ok")
check("nothing degraded", h["degraded"], [])
check("session is latest.json's", h["session"], S)
check("every payload reported", sorted(h["payloads"]), sorted(healthy()))
check("rows counted", h["payloads"]["latest.json"]["rows"], 3)

print("\n# an EOD payload that re-exported an old session")
p = healthy(); p["closes.json"]["asof"] = "2026-09-24"
check("closes behind the session is degraded", run(p)["degraded"],
      ["closes.json speaks for 2026-09-24, behind the 2026-09-25 session"])

print("\n# the regime layer failed (technicals.py swallows it into regime.error)")
p = healthy(); p["technicals.json"]["regime"] = {"error": "KeyError: 'XLE' token=abc123 /some/path"}
h = run(p)
check("degraded names the failure by type", [x for x in h["degraded"] if "regime" in x],
      ["technicals.json: the regime layer failed (KeyError); ladders render nothing"])
check("the exception text never reaches the public file",
      any(s in json.dumps(h) for s in ("abc123", "/some/path", "'XLE'")), False)

print("\n# a payload missing or unreadable")
h = run(healthy(), drop=("rotation_phase.json",))
check("missing is degraded", h["degraded"], ["rotation_phase.json missing"])
h = run(healthy(), raw={"crowd.json": "{not json"})
check("unreadable is degraded", h["degraded"], ["crowd.json unreadable (JSONDecodeError)"])

print("\n# a partial price outage: covered names trail the session")
p = healthy()
p["latest.json"]["lagging"] = [{"ticker": "MU", "date": "2026-09-23"}, {"ticker": "PBS", "date": "2026-07-17"}]
h = run(p)
check("only tickers.txt names are counted (PBS is not covered)",
      h["payloads"]["latest.json"]["errors"], {"lagging": ["MU"]})
check("1 of 3 is over the 5% line", h["degraded"],
      ["latest.json: 1 of 3 covered names trail the 2026-09-25 session"])

print("\n# EDGAR detection errors and overdue prints")
p = healthy(); p["earnings_detected.json"]["counts"] = {"errors": 2, "overdue": 1}
check("both are degraded", run(p)["degraded"],
      ["earnings_detected.json: 2 EDGAR error(s)", "earnings_detected.json: 1 print(s) overdue"])

print("\n# the news key expired: every name unavailable")
p = healthy(); p["news.json"].update(names={}, empty=[], unavailable=[{"ticker": "NVDA"}, {"ticker": "MU"}])
check("degraded", run(p)["degraded"], ["news.json: 2 of 2 names unavailable (key or feed down?)"])

print("\n# continue-on-error steps report through STEP_OUTCOMES")
h = run(healthy(), steps="rotation_members=success rotation_phase=failure junk =x")
check("outcomes parsed, junk ignored", h["steps"],
      {"rotation_members": "success", "rotation_phase": "failure"})
check("a failed step is degraded", h["degraded"],
      ["step rotation_phase failed (continue-on-error; its payload is yesterday's)"])

print("\n# B1: an issuer whose every holdings file failed (rotation_members issuer_files)")
p = healthy()
p["rotation_members.json"]["issuer_files"] = {
    "globalx": {"ok": [], "failed": ["COPX", "LIT"], "status": "failed"},
    "amplify": {"ok": ["HACK"], "failed": ["SILJ"], "status": "partial"}}
h = run(p)
check("a wholly failed issuer is degraded; a partial one is not",
      h["degraded"], ["rotation_members.json: every globalx holdings file failed (2 funds; source changed?)"])
p = healthy()
p["rotation_members.json"]["store"] = {"store": "partial", "failed": 900, "wanted": 3000}
check("a partial constituents store is a warning", run(p)["warnings"],
      ["rotation_members.json constituents store: partial"])
p = healthy()
p["rotation_fundamentals.json"]["status"] = "partial"
h = run(p)
check("rotation_fundamentals.json partial: a warning, not degraded",
      (h["status"], h["warnings"]), ("ok", ["rotation_fundamentals.json is partial (see its error field)"]))
p["rotation_fundamentals.json"]["status"] = "failed"
check("...failed: degraded", run(p)["degraded"], ["rotation_fundamentals.json is failed (see its error field)"])

print("\n# 12/7/26 review 3a: the international funds' currency weights (intl_fx_weights.json)")
NOW = dt.datetime(2026, 12, 7, 22, 30, tzinfo=dt.timezone.utc)


def run_fx(funds, steps=""):
    p = json.loads(json.dumps(healthy()).replace("2026-09-2", "2026-12-0").replace("2026-12-05", "2026-12-07"))
    p["intl_fx_weights.json"] = {"generated_at": "2026-12-07", "funds": funds}
    d = tempfile.mkdtemp(prefix="health_fx_")
    for name, j in p.items():
        with open(os.path.join(d, name), "w", encoding="utf-8") as fh:
            json.dump(j, fh)
    tk = os.path.join(d, "tickers.txt")
    with open(tk, "w", encoding="utf-8") as fh:
        fh.write("SPY\nNVDA\nMU\n")
    try:
        return H.build(d, tk, steps_env=steps, now=NOW)
    finally:
        shutil.rmtree(d, ignore_errors=True)


ok_f = {"EFA": {"period": "2026-07-31", "weights": {"EUR": 1.0}},
        "EEM": {"period": "2026-08-31", "weights": {"TWD": 1.0}}}
h = run_fx(ok_f)
check("fresh weights, no error: ok, no warning", (h["status"], h["warnings"]), ("ok", []))
check("the file is reported", h["payloads"]["intl_fx_weights.json"]["rows"], 2)
f2 = json.loads(json.dumps(ok_f))
f2["EEM"].update(error_last="URLError: <urlopen error token=abc123 /x/y>", error_at="2026-12-07")
h = run_fx(f2)
check("a fund whose refresh errored is a warning, by type only",
      h["warnings"], ["intl_fx_weights.json: EEM refresh failed (URLError) on 2026-12-07; older weights kept"])
check("the error text never reaches the public file", "abc123" in json.dumps(h), False)
check("still ok (the old weights stand)", h["status"], "ok")
f3 = json.loads(json.dumps(ok_f))
f3["EFA"]["period"] = "2026-06-14"        # 176 days before 12/7
h = run_fx(f3)
check("a filing period over 175 days old is a warning",
      h["warnings"], ["intl_fx_weights.json: EFA weights are from a filing period of 2026-06-14 (over 175 days old)"])
f3["EFA"]["period"] = "2026-06-15"        # exactly 175 days
check("...175 days is not", run_fx(f3)["warnings"], [])
# N5: normal cadence never warns. A July period, the October filing published 60 days
# after 10/31 (12/30) and picked up within a week: 1/6/27 is 159 days after 7/31.
f3["EFA"]["period"] = "2026-07-01"        # 159 days before 12/7
check("a period 159 days old (the normal worst case) is not a warning", run_fx(f3)["warnings"], [])
check("the threshold covers quarter + 60-day filing lag + weekly listing", H.INTL_FX_WARN_DAYS >= 92 + 60 + 7, True)
f4 = json.loads(json.dumps(ok_f))
f4["EEM"]["refused"] = {"acc": "x", "period": "2026-10-31", "why": "Refused: 5 lines", "since": "2026-12-01"}
check("a refused newer filing is a warning naming the way through",
      run_fx(f4)["warnings"], ["intl_fx_weights.json: EEM newer filing (period 2026-10-31) not accepted; older "
                               "weights kept (intl_fx.py --refresh --accept EEM if the fund really changed)"])
p = healthy()
p["technicals.json"]["regime"]["intl_fx_filter"] = {"limit": 0.08, "unlisted_jumps": {"BRLUSD=X": [["2026-10-26", -0.091]]}}
h = run(p)
check("an unlisted exchange-rate jump is a warning, and the figures keep it (N3)",
      (h["status"], [w for w in h["warnings"] if "BRLUSD" in w]),
      ("ok", ["technicals.json: BRLUSD=X moved -9.1% on the 2026-10-26 session, over the 8% review limit "
              "and not on the bad-print list; kept"]))
h = run_fx(ok_f, steps="intl_fx=failure")
check("the refresh step's own failure is degraded through STEP_OUTCOMES", h["degraded"],
      ["step intl_fx failed (continue-on-error; its payload is yesterday's)"])

print("\n# options payload near its hard cap: a warning, not a failure")
p = healthy(); p["options_flow.json"]["pad"] = "x" * int(0.95 * H.options_size_fail())
h = run(p)
check("status stays ok", h["status"], "ok")
check("one warning about the cap", len(h["warnings"]) == 1 and "cap" in h["warnings"][0], True)

print("\n# home.json (landing tab): failed sections reported; an old member list warns")
p = healthy()
p["home.json"].update({"errors": {"headlines": "x", "movers.spx": "y"}, "degraded": ["headlines"]})
p["index_members.json"] = {"sources": {"spx": {"asof": "2020-01-02"}, "ndx": {"asof": "2099-01-01"}}}
h = run(p)
check("home sections reported", h["payloads"]["home.json"]["errors"],
      {"degraded": ["headlines"], "sections": ["headlines", "movers.spx"]})
check("home's session is its asof", h["payloads"]["home.json"]["asof"], S)
check("home never degrades the pipeline", h["status"], "ok")
check("an old member list warns, a fresh one does not",
      [w for w in h["warnings"] if "index_members" in w],
      ["index_members.json: the spx member list is from 2020-01-02 (over 7 days old)"])

h = run(healthy(), steps="home=failure flows=success")
check("a failed home step is informational: status stays ok", h["status"], "ok")
check("...and is reported as a warning", [w for w in h["warnings"] if w.startswith("step home")],
      ["step home failed (informational; its payload says what failed)"])
check("...while any other failed step still degrades", run(healthy(), steps="flows=failure")["status"], "degraded")

print("\n# F4: the calendar, not only SPY's own bar, says whether the pipeline ran")
h = run(healthy())
check("the due session and the next deadline", (h["due_session"], h["stale_after"]), (S, "2026-09-29T01:00:00Z"))
h = run(healthy(), now=dt.datetime(2026, 9, 30, 12, 0, tzinfo=dt.timezone.utc))
check("a full stop is degraded though every file agrees with every other", h["degraded"],
      ["latest.json's session is 2026-09-25; the most recent 22:00 UTC run was due to publish 2026-09-29"])
check("a weekend and a Monday morning are not a stop",
      [run(healthy(), now=dt.datetime(2026, 9, d, 12, 0, tzinfo=dt.timezone.utc))["status"] for d in (26, 27, 28)],
      ["ok", "ok", "ok"])
p = healthy(); p["crowd.json"]["tickers"] = {"SPY": {"asof": "2026-09-24"}, "EURUSD=X": {"asof": "2026-09-26"}}
check("an FX bar cannot hide an old crowd.json", run(p)["degraded"],
      ["crowd.json speaks for 2026-09-24, behind the 2026-09-25 session"])
p = healthy(); del p["closes.json"]["asof"]
check("an undated payload is degraded", run(p)["degraded"], ["closes.json carries no session date"])
p = healthy(); p["flows.json"]["asof"] = "2026-09-24"
check("flows.json is judged", run(p)["degraded"], ["flows.json speaks for 2026-09-24, behind the 2026-09-25 session"])
p = healthy(); p["valuation.json"]["generated_at"] = "2026-09-23T22:51:00Z"
check("valuation.json may be one session old (it runs later), not two", run(p)["degraded"],
      ["valuation.json was written 2026-09-23, before the 2026-09-24 session's run"])
p = healthy(); p["fundamentals.json"].update(names={}, errors={"NVDA": "x", "MU": "y"})
check("fundamentals.json emptied by an SEC outage", run(p)["degraded"],
      ["fundamentals.json: 0 names, 2 errored (source down?)"])
h = run(healthy(), jobs="fetch=success earnings-dates=success options=failure")
check("a failed job is degraded, a successful one is not", h["degraded"], ["job options: failure"])

print("\n# F5: tickers whose history could not be re-based")
p = healthy()
p["rebase_unsure.json"] = {"tickers": {"MU": {"status": "close-mismatch", "date": "2026-09-18", "close_ratio": 0.5},
                                       "NVDA": {"status": "no-overlap"}}}
h = run(p)
check("an unexplained move is degraded", [x[:62] for x in h["degraded"]],
      ["prices: MU's close on 2026-09-18 moved x0.5 with no split even"])
check("a window that misses the history is a warning", [w[:20] for w in h["warnings"]], ["prices: NVDA's windo"])

print("\n# F6: Yahoo's stored close against Finnhub's previous close")
NAMES = ["SPY", "NVDA", "MU"] + ["N%02d" % i for i in range(27)]


def quoted(names=NAMES, day=S):
    p = healthy()
    p["intraday.json"]["quotes"] = [{"ticker": t, "prev_close": 100.0, "quote_time": day + "T19:45:00Z"} for t in names]
    return p


def stored(**over):
    return [(t, "2026-09-24", over.get(t, 100.0)) for t in NAMES]


h = run(quoted(), quotes=stored())
check("all agree: ok, and counted", (h["status"], h["warnings"], h["close_check"]["compared"], h["close_check"]["session"]),
      ("ok", [], 30, "2026-09-24"))
check("0.4% off is inside the tolerance", run(quoted(), quotes=stored(MU=100.4))["warnings"], [])
h = run(quoted(), quotes=stored(MU=101.0))
check("one name 1% off is a warning", (h["status"], h["warnings"]),
      ("ok", ["closes: 1 of 30 stored Yahoo closes differ from Finnhub's previous close by more than 0.5%: MU +1.00%"]))
check("SPY off is degraded", run(quoted(), quotes=stored(SPY=100.8))["status"], "degraded")
check("many names off is degraded", run(quoted(), quotes=stored(MU=99.0, NVDA=99.0))["status"], "degraded")
h = run(quoted(["SPY", "ABCDY"]), quotes=[("SPY", "2026-09-24", 100.0), ("ABCDY", "2026-09-24", 103.0)])
check("an over-the-counter line is listed, never warned about",
      (h["warnings"], [x["ticker"] for x in h["close_check"]["off_otc"]]), ([], ["ABCDY"]))
h = run(quoted(["SPY"], day="2026-09-28"), quotes=[("SPY", S, 100.0), ("SPY", "2026-09-24", 90.0)])
check("a Monday quote is compared with Friday's close", (h["close_check"]["session"], h["close_check"]["off"]), (S, []))
h = run(quoted(["SPY", "NEW"]), quotes=[("SPY", "2026-09-24", 100.0)])
check("no stored close is counted, not compared", (h["close_check"]["compared"], h["close_check"]["no_stored_close"]), (1, 1))

print("\n# main(): writes the file; --strict exits 1 only when degraded")
d = tempfile.mkdtemp(prefix="health_main_")
for name, j in healthy().items():
    with open(os.path.join(d, name), "w", encoding="utf-8") as fh:
        json.dump(j, fh)
tk = os.path.join(d, "t.txt")
with open(tk, "w", encoding="utf-8") as fh:
    fh.write("SPY\nNVDA\nMU\n")
out = os.path.join(d, "health.json")
ARGS = ["--data", d, "--tickers", tk, "--out", out, "--db", os.path.join(d, "none.db")]
check("healthy --strict exits 0", H.main(ARGS + ["--strict"], now=AT), 0)
check("the file was written", json.load(open(out, encoding="utf-8"))["status"], "ok")
check("no price database: the close check says it did not run", json.load(open(out, encoding="utf-8"))["warnings"],
      ["the Yahoo / Finnhub close check did not run (PriceDBError)"])
os.remove(os.path.join(d, "closes.json"))
check("degraded --strict exits 1", H.main(ARGS + ["--strict"], now=AT), 1)
check("degraded without --strict still exits 0", H.main(ARGS, now=AT), 0)
shutil.rmtree(d, ignore_errors=True)

print()
if FAILS:
    print(f"FAILED: {len(FAILS)} check(s): {', '.join(FAILS)}")
    sys.exit(1)
print("all tests passed")
