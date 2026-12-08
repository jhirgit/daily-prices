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

FAILS = []


def check(name, got, want):
    ok = got == want
    print(f"  {'PASS' if ok else 'FAIL'}  {name}: got {got!r}" + ("" if ok else f", want {want!r}"))
    if not ok:
        FAILS.append(name)


S = "2026-09-25"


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
        "home.json": {"generated_at": S + "T22:05:00Z", "session": S, "indices": [], "errors": {}, "degraded": []},
    }


def run(payloads, steps="", drop=(), raw=None):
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
        return H.build(d, tk, steps_env=steps)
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
    p = healthy()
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

print("\n# main(): writes the file; --strict exits 1 only when degraded")
d = tempfile.mkdtemp(prefix="health_main_")
for name, j in healthy().items():
    with open(os.path.join(d, name), "w", encoding="utf-8") as fh:
        json.dump(j, fh)
tk = os.path.join(d, "t.txt")
with open(tk, "w", encoding="utf-8") as fh:
    fh.write("SPY\nNVDA\nMU\n")
out = os.path.join(d, "health.json")
check("healthy --strict exits 0", H.main(["--data", d, "--tickers", tk, "--out", out, "--strict"]), 0)
check("the file was written", json.load(open(out, encoding="utf-8"))["status"], "ok")
os.remove(os.path.join(d, "closes.json"))
check("degraded --strict exits 1", H.main(["--data", d, "--tickers", tk, "--out", out, "--strict"]), 1)
check("degraded without --strict still exits 0", H.main(["--data", d, "--tickers", tk, "--out", out]), 0)
shutil.rmtree(d, ignore_errors=True)

print()
if FAILS:
    print(f"FAILED: {len(FAILS)} check(s): {', '.join(FAILS)}")
    sys.exit(1)
print("all tests passed")
