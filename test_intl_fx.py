"""Tests for intl_fx.py -- the international ladders' currency-adjusted (local) returns.

    python test_intl_fx.py
"""
import datetime as dt
import json
import os
import shutil
import sys
import tempfile

import intl_fx as FX
import pricedb
import regime as RG
import technicals as T

fails = 0


def check(name, got, want, tol=None):
    global fails
    ok = (abs(got - want) <= tol) if (tol is not None and got is not None and want is not None) else got == want
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + ("" if ok else f"  got={got!r} want={want!r}"))
    if not ok:
        fails += 1


def _r(v, d=6):
    return None if v is None else round(v, d)


print("quote direction: Yahoo XXXUSD=X is dollars per unit")
check("the yen's symbol", FX.fx_symbol("JPY"), "JPYUSD=X")
check("the dollar has no symbol (its move is zero)", FX.fx_symbol("USD"), None)
# Hand case: the fund rose 10% in dollars while the yen rose 5% against the dollar
# (0.0060 -> 0.0063 USD per yen). A dollar holder got 10%; in yen the market made
# 1.10 / 1.05 - 1 = 4.7619%.
check("local = (1 + 10%) / (1 + 5%) - 1", FX.local_return(0.10, 0.0063 / 0.0060 - 1), 0.047619, 1e-6)
# A falling currency flatters nothing: fund -2% in dollars, euro -8% -> local +6.52%.
check("a weaker currency means the local return is the larger one",
      FX.local_return(-0.02, -0.08), 0.98 / 0.92 - 1, 1e-12)
check("missing leg -> None", FX.local_return(0.1, None), None)

print("\none row, hand-computed, on a series pair")
ser = {"EWJ": [100.0] * 252 + [110.0], "JPYUSD=X": [0.0060] * 252 + [0.0063]}
out = FX.fx_rows(ser, [{"t": "EWJ"}], _r, None, dt.date(2026, 12, 4), windows=(21, 252))
check("EWJ is a single-currency row", out["EWJ"]["method"], "single")
check("EWJ 252d currency move = +5%", out["EWJ"]["fx"]["252"], 0.05, 1e-9)
check("EWJ 252d local return = 4.7619%", out["EWJ"]["loc"]["252"], 0.047619, 1e-6)
check("a window longer than the history is None",
      FX.fx_rows({"EWJ": [1.0, 1.1], "JPYUSD=X": [1.0, 1.0]}, [{"t": "EWJ"}], _r, None,
                 dt.date(2026, 12, 4), windows=(21,))["EWJ"]["loc"]["21"], None)
check("no exchange-rate series -> no figure, and it says why",
      FX.fx_rows({"EWJ": [1.0] * 30}, [{"t": "EWJ"}], _r, None, dt.date(2026, 12, 4))["EWJ"],
      {"method": None, "why": "no price history yet for the JPY exchange rate"})

print("\nmulti-currency basket")
W = {"funds": {"EFA": {"period": "2026-07-31", "weights": {"EUR": 0.5, "JPY": 0.3, "USD": 0.1, "XYZ": 0.1}}}}
bser = {"EFA": [100.0] * 63 + [104.0],
        "EURUSD=X": [1.00] * 63 + [1.02], "JPYUSD=X": [0.0060] * 63 + [0.0057]}
b = FX.fx_rows(bser, [{"t": "EFA"}], _r, W, dt.date(2026, 12, 4), windows=(63,))["EFA"]
# XYZ has no series: dropped, the other 0.9 re-weighted (EUR 5/9, JPY 3/9, USD 1/9).
want_fx = 5 / 9 * 0.02 + 3 / 9 * (0.0057 / 0.0060 - 1)
check("basket method", b["method"], "basket")
check("covered share = 90% (the uncovered currency is 10%)", b["covered"], 0.9, 1e-9)
check("basket currency move = weighted sum over the covered currencies", b["fx"]["63"], want_fx, 1e-6)
check("basket local return", b["loc"]["63"], 1.04 / (1 + want_fx) - 1, 1e-6)
check("the dollar line moves nothing", FX.basket_return({"USD": 1.0}, {}, 5), 0.0)
W2 = {"funds": {"EFA": {"period": "2026-07-31", "weights": {"EUR": 0.5, "XYZ": 0.5}}}}
check("under 90% covered -> no figure",
      FX.fx_rows(bser, [{"t": "EFA"}], _r, W2, dt.date(2026, 12, 4))["EFA"]["method"], None)
check("weights past their age limit -> no figure",
      FX.fx_rows(bser, [{"t": "EFA"}], _r, W, dt.date(2026, 7, 31) + dt.timedelta(days=FX.WEIGHTS_MAX_AGE + 1))["EFA"]["method"],
      None)
check("weights on their last good day still count",
      FX.fx_rows(bser, [{"t": "EFA"}], _r, W, dt.date(2026, 7, 31) + dt.timedelta(days=FX.WEIGHTS_MAX_AGE))["EFA"]["method"],
      "basket")
check("no weights file -> no figure, says why",
      FX.fx_rows(bser, [{"t": "EFA"}], _r, None, dt.date(2026, 12, 4))["EFA"]["why"],
      "no currency weights on file for this fund")

print("\nN-PORT currency weights")
doc = {"lines": [{"isin": "JP1", "ccy": "JPY", "w": 0.4}, {"isin": "US1", "ccy": "USD", "w": 0.2},
                 {"isin": "BR1", "ccy": "USD", "w": 0.3}, {"isin": "X", "ccy": None, "w": 0.1}]}
cw = FX.ccy_weights(doc, {"BR1": "BR", "US1": "US"})
check("a dollar receipt of a Brazilian issuer counts in reals", cw.get("BRL"), round(0.3 / 0.9, 6))
check("a US issuer stays in dollars", cw.get("USD"), round(0.2 / 0.9, 6))
check("a line with no currency is out of the denominator", sum(cw.values()), 1.0, 1e-5)

print("\ndate alignment: fund and currency on the SAME sessions (build_panel)")
# SPY/the fund trade Mon-Fri except a US holiday (Thu 2026-11-26); the currency prints on
# that holiday AND on a Sunday. On the panel the currency is taken as of its last close on
# or before each US session, so the holiday and the Sunday bar never enter a window.
# A temp price database through pricedb (the way test_event_view builds its fixture), so
# nothing here opens sqlite directly (test_pricedb.py --scan).
_tmp = tempfile.mkdtemp(prefix="intl_fx_")
conn = pricedb.connect(os.path.join(_tmp, "prices.db"))
pricedb.init_db(conn)
days = [dt.date(2026, 11, 23) + dt.timedelta(days=i) for i in range(14)]
us = [d.isoformat() for d in days if d.weekday() < 5 and d != dt.date(2026, 11, 26)]
bars = []
for i, d in enumerate(us):
    for tk, px in (("SPY", 100 + i), ("EWJ", 50.0 + i)):
        bars.append((tk, d, px, px, px, px, px, 1, "test", "2026-12-04T22:00:00Z"))
fxp = {}
for i, d in enumerate(days):
    if d.weekday() == 5:
        continue                              # no Saturday bar
    fxp[d.isoformat()] = 0.0060 + 0.0001 * i  # a bar on the holiday and on Sunday
for d, px in fxp.items():
    bars.append(("JPYUSD=X", d, px, px, px, px, px, 0, "test", "2026-12-04T22:00:00Z"))
pricedb.upsert_daily(conn, bars)
conn.commit()
dates, series = RG.build_panel(conn)
conn.close()
check("the panel axis is the US sessions only", dates, us)
check("the currency on the Friday after the holiday is Friday's own close",
      series["JPYUSD=X"][dates.index("2026-11-27")], fxp["2026-11-27"])
check("the currency on Monday 11/30 is Monday's close, not Sunday's",
      series["JPYUSD=X"][dates.index("2026-11-30")], fxp["2026-11-30"])
row = FX.fx_rows(series, [{"t": "EWJ"}], _r, None, dt.date(2026, 12, 4), windows=(5,))["EWJ"]
i1, i0 = len(dates) - 1, len(dates) - 6
want = (series["EWJ"][i1] / series["EWJ"][i0]) / (fxp[dates[i1]] / fxp[dates[i0]]) - 1
check("a 5-session local return spans the same two sessions in both legs", row["loc"]["5"], want, 1e-6)

print("\nwhich currency a line counts in (review 1a / 2a)")
check("a Hong Kong-dollar line of a company in China counts in renminbi",
      FX.line_ccy("HKD", "CN", "BYD CO LTD-H"), "CNY")
check("a dollar line of a company in China counts in renminbi", FX.line_ccy("USD", "CN", "X"), "CNY")
check("a Hong Kong company's Hong Kong-dollar line stays HKD", FX.line_ccy("HKD", "HK", "AIA GROUP LTD"), "HKD")
check("a line in its own non-dollar currency keeps it", FX.line_ccy("JPY", "KY", "ANY"), "JPY")
check("Nu Holdings (Cayman, dollar line) counts in reals", FX.line_ccy("USD", "KY", "Nu Holdings Ltd."), "BRL")
check("Credicorp (Bermuda) counts in Peruvian soles", FX.line_ccy("USD", "BM", "CREDICORP LTD."), "PEN")
check("Ternium (Luxembourg) counts in Mexican pesos", FX.line_ccy("USD", "LU", "Ternium S.A."), "MXN")
check("Millicom (Luxembourg) is left in dollars, by the list",
      FX.line_ccy("USD", "LU", "MILLICOM INTERNATIONAL CELLULAR S.A."), "USD")
check("Tencent (Cayman, Hong Kong listing) counts in renminbi",
      FX.line_ccy("HKD", "KY", "Tencent Holdings Limited"), "CNY")
check("CK Hutchison (Cayman, a Hong Kong business) stays HKD",
      FX.line_ccy("HKD", "KY", "CK HUTCHISON HOLDINGS LIMITED"), "HKD")
check("an offshore issuer not on the list keeps the line's currency, never the shell's",
      FX.line_ccy("USD", "KY", "UNLISTED SHELL CO"), "USD")
check("Luxembourg no longer maps a dollar line to the euro", FX.line_ccy("USD", "LU", "SOMETHING SA"), "USD")
check("Southern Copper (US-incorporated) stays in dollars",
      FX.line_ccy("USD", "US", "SOUTHERN COPPER CORPORATION"), "USD")
check("MCHI: every Hong Kong-dollar or dollar line counts in renminbi",
      [FX.line_ccy(c, k, "Z", "MCHI") for c, k in (("HKD", "HK"), ("USD", "US"), ("HKD", "KY"), ("CNY", "CN"))],
      ["CNY"] * 4)
check("the eight euro members the first version lacked are mapped",
      sorted(k for k in ("CY", "EE", "HR", "LT", "LV", "MT", "SI", "SK") if FX.COUNTRY_CCY.get(k) != "EUR"), [])
doc2 = {"lines": [{"isin": "A", "ccy": "HKD", "w": 0.5, "name": "MAINLAND H"},
                  {"isin": "B", "ccy": "HKD", "w": 0.3, "name": "HK CO"},
                  {"isin": "C", "ccy": "USD", "w": 0.2, "name": "Nu Holdings Ltd."}]}
check("ccy_weights applies the rule per line",
      FX.ccy_weights(doc2, {"A": "CN", "B": "HK", "C": "KY"}), {"CNY": 0.5, "HKD": 0.3, "BRL": 0.2})
wd0 = FX.load_weights() or {}
check("the committed MCHI weights are all renminbi",
      ((wd0.get("funds") or {}).get("MCHI") or {}).get("weights"), {"CNY": 1.0})
ilf = ((wd0.get("funds") or {}).get("ILF") or {}).get("weights") or {}
check("the committed ILF weights: no euro line, dollars only Southern Copper and Millicom (under 5%)",
      ("EUR" not in ilf, ilf.get("USD", 0) < 0.05), (True, True))

print("\nexchange-rate cleaning (review 2b)")
# The rand's bad ticks as they sit on the panel (ZARUSD=X, 2025-01-14..01-22 sessions):
# 01-15 and 01-17 are 15% and 22% spikes that the next session takes back.
zar_d = ["2025-01-14", "2025-01-15", "2025-01-16", "2025-01-17", "2025-01-21", "2025-01-22"]
zar = [0.0526718, 0.0606101, 0.0533134, 0.0648080, 0.0540667, 0.0541137]
# N3 (third review): large moves are never replaced by a rule; only the hand-kept dated
# list of bad prints is, and an unlisted large move is reported.
check("clean_fx no longer replaces a large move by itself", FX.clean_fx(zar)[1], [])
check("a genuine crisis close that half-rebounds is KEPT (-10% then -1.5%; the old rule erased it)",
      FX.clean_fx([1.0, 0.90, 0.985, 0.985])[0], [1.0, 0.90, 0.985, 0.985])
check("...and reported for review", [i for i, _ in FX.jumps([1.0, 0.90, 0.985, 0.985])], [1, 2])
check("the rand's two bad prints are on the hand-kept list, by bar date",
      sorted(d for s, d in FX.KNOWN_BAD_FX if s == "ZARUSD=X"), ["2025-01-15", "2025-01-17"])
zbars = [(d, v, v, "2026-12-07T18:00:00Z") for d, v in zip(zar_d, zar)]
zal, zn = FX.align_fx("ZARUSD=X", zbars, ["2025-01-13"] + zar_d[:-1])
check("listed bad prints take the previous good bar's value (sessions 01-14 and 01-16 use bars 01-15/01-17)",
      zal, [zar[0], zar[0], zar[2], zar[2], zar[4], zar[5]])
check("...and the note names the sessions", zn["known_bad"], ["2025-01-14", "2025-01-16"])
# N8: a zero or negative price never crashes the build; it is skipped and counted.
zb2 = [("2026-01-05", 1.0, 1.0, "2026-02-01T00:00:00Z"), ("2026-01-06", 0.0, 0.0, "2026-02-01T00:00:00Z"),
       ("2026-01-07", 1.0, -1.0, "2026-02-01T00:00:00Z"), ("2026-01-08", 1.1, 1.1, "2026-02-01T00:00:00Z")]
z2, n2 = FX.align_fx("XXXUSD=X", zb2, ["2026-01-02", "2026-01-05", "2026-01-06", "2026-01-07"])
check("zero/negative bars are skipped and counted (N8)", (z2, n2["nonpositive"]), ([1.0, 1.1, 1.1, 1.1], 2))
check("clean_fx replaces a non-positive close too", FX.clean_fx([1.0, 0.0, -1.0, 1.0]), ([1.0, 1.0, 1.0, 1.0], [1, 2]))
pz0, rz0 = FX.fx_panel({"XXXUSD=X": [1.0, 0.0, 1.0], "SPY": [1, 2, 3]}, ["a", "b", "c"])
check("fx_panel survives a zero close", pz0["XXXUSD=X"], [1.0, 1.0, 1.0])
hk = FX.PEG_BANDS["HKD"]
check("the HKD band is 7.75-7.85 per dollar", (round(1 / hk[1], 4), round(1 / hk[0], 4)), (7.75, 7.85))
check("an HKD close outside the band is replaced",
      FX.clean_fx([0.1280, 0.1300, 0.1281], hk), ([0.1280, 0.1280, 0.1281], [1]))
# The riyal: Yahoo sat 3% off the peg from June 2026 with spikes on 7/08 and 8/06; the
# fixed rate replaces the series on every session.
sd = ["2026-07-07", "2026-07-08", "2026-07-09", "2026-08-05", "2026-08-06", "2026-08-07"]
sar = {"SARUSD=X": [0.274427, 0.263717, 0.267275, 0.275271, 0.264272, 0.274612], "EEM": [1.0] * 6}
ps, rep = FX.fx_panel(sar, sd)
check("the riyal is held at 1/3.75 on every session, the 7/08 and 8/06 spikes included",
      ps["SARUSD=X"], [1 / 3.75] * 6)
check("a pegged currency with no Yahoo series (the Qatari riyal) is covered at its peg",
      ps["QARUSD=X"], [1 / 3.64] * 6)
check("the fund series are untouched", ps["EEM"], sar["EEM"])
pz, rz = FX.fx_panel({"ZARUSD=X": zar}, zar_d)
check("an unlisted large move is reported, not replaced", (rz["rejected"], sorted(rz["unlisted_jumps"])),
      ({}, ["ZARUSD=X"]))
check("the input series is not modified in place", zar[1], 0.0606101)

print("\nN2: Yahoo's exchange-rate bar dated D is the rate at ~00:00 UTC on D (the previous US close)")
# A constructed shock: the fund falls 20% on US session Mon 10/26; the currency's
# matching fall shows on Yahoo's bar dated Tue 10/27 (its 00:00 UTC rate). Final bars
# (fetched later) use the close.
sess = ["2026-10-22", "2026-10-23", "2026-10-26", "2026-10-27", "2026-10-28"]
fbars = [("2026-10-22", 1.0, 1.0, "2026-11-01T22:00:00Z"), ("2026-10-23", 1.0, 1.0, "2026-11-01T22:00:00Z"),
         ("2026-10-26", 1.0, 1.0, "2026-11-01T22:00:00Z"), ("2026-10-27", 0.92, 0.92, "2026-11-01T22:00:00Z"),
         ("2026-10-28", 0.92, 0.92, "2026-11-01T22:00:00Z"), ("2026-10-29", 0.93, 0.93, "2026-11-01T22:00:00Z")]
al, an = FX.align_fx("BRLUSD=X", fbars, sess)
check("the currency's shock lands on the SAME session as the fund's", al, [1.0, 1.0, 0.92, 0.92, 0.93])
ser2 = {"EWZ": [10.0, 10.0, 8.0, 8.0, 8.0], "BRLUSD=X": [None] * 5}
ps2, rp2 = FX.fx_panel(ser2, sess, bars={"BRLUSD=X": fbars})
row2 = FX.fx_rows(ps2, [{"t": "EWZ"}], _r, None, dt.date(2026, 10, 28), windows=(1, 3), report=rp2)["EWZ"]
check("one-session local return on the shock day = 0.8/0.92 - 1 (both legs that day)",
      FX.local_return(ps2["EWZ"][2] / ps2["EWZ"][1] - 1, ps2["BRLUSD=X"][2] / ps2["BRLUSD=X"][1] - 1),
      0.8 / 0.92 - 1, 1e-12)
check("...and the 3-session window over the shock has the fund's and the currency's fall",
      (row2["fx"]["3"], row2["loc"]["3"]), (_r(0.93 / 1.0 - 1), _r(0.8 / 0.93 - 1)))
# The current day's partial bar: fetched on its own date, its close is the live rate and
# its open the 00:00 UTC rate; session D uses the OPEN.
pbars = [("2026-12-03", 1.0, 1.0, "2026-12-05T01:00:00Z"), ("2026-12-04", 1.01, 1.01, "2026-12-05T01:00:00Z"),
         ("2026-12-07", 1.02, 1.09, "2026-12-07T18:00:00Z")]
pa, pn = FX.align_fx("EURUSD=X", pbars, ["2026-12-03", "2026-12-04"])
check("a partial next bar is read at its open", (pa, pn["last"]["basis"]), ([1.01, 1.02], "next_bar_open"))
# The last session with no later bar: a same-day bar fetched after the New York close
# (21:00 UTC in December) is a quote after the close; before it, the previous value is
# carried and the note says so.
qb = [("2026-12-03", 1.0, 1.0, "2026-12-05T01:00:00Z"), ("2026-12-04", 1.0, 1.05, "2026-12-04T22:06:00Z")]
qa, qn = FX.align_fx("EURUSD=X", qb, ["2026-12-03", "2026-12-04"])
check("after the close: the live quote is used and marked", (qa, qn["last"]["basis"]),
      ([1.0, 1.05], "quote_after_close"))
qb2 = [("2026-12-03", 1.0, 1.0, "2026-12-05T01:00:00Z"), ("2026-12-04", 1.0, 1.05, "2026-12-04T15:00:00Z")]
qa2, qn2 = FX.align_fx("EURUSD=X", qb2, ["2026-12-03", "2026-12-04"])
check("before the close: the previous value is carried and marked", (qa2, qn2["last"]["basis"]),
      ([1.0, 1.0], "before_close"))
check("summer close is 20:00 UTC, winter 21:00",
      (FX._us_close_utc_hour(dt.date(2026, 7, 1)), FX._us_close_utc_hour(dt.date(2026, 12, 4))), (20, 21))
ps3, rp3 = FX.fx_panel({"EWJ": [1.0, 1.0], "JPYUSD=X": [None, None]}, ["2026-12-03", "2026-12-04"],
                       bars={"JPYUSD=X": [(d, o, c, u) for d, o, c, u in qb2]})
r3 = FX.fx_rows(ps3, [{"t": "EWJ"}], _r, None, dt.date(2026, 12, 4), windows=(1,), report=rp3)["EWJ"]
check("a row whose currency is carried says so (payload fx_last)", "JPY" in r3.get("fx_last", ""), True)
check("the report lists it", rp3["last_session"]["before_close"], ["JPYUSD=X"])

print("\nD2 + D15 (fourth review): align_fx's decision table, one constructed case per row")
# Bars are (date, open, close, fetched). Sessions Thu 12/03, Fri 12/04, Mon 12/07 (21:00 UTC close).
S3 = ["2026-12-03", "2026-12-04", "2026-12-07"]
# Row 1: b > D, fetched after D -> the OPEN, final or forming (D2: no restatement when it turns final).
r1 = [("2026-12-03", 1.0, 1.0, "2026-12-05T01:00:00Z"), ("2026-12-04", 1.01, 1.03, "2026-12-05T01:00:00Z"),
      ("2026-12-07", 1.02, 1.05, "2026-12-08T22:00:00Z"), ("2026-12-08", 1.04, 1.04, "2026-12-08T22:00:00Z")]
a1, n1 = FX.align_fx("EURUSD=X", r1, S3)
check("row 1: a FINAL next bar is read at its open (was its close)", (a1, n1["last"]["basis"]),
      ([1.01, 1.02, 1.04], "next_bar_open"))
r1f = [(d, o, c, "2026-12-07T15:00:00Z" if d == "2026-12-07" else u) for d, o, c, u in r1[:3]]
a1f, _ = FX.align_fx("EURUSD=X", r1f, S3[:2])
check("row 1: the same session from the bar while still forming: the same value (nothing restated)",
      a1f, a1[:2])
r1b = [("2026-12-03", 1.0, 1.0, "2026-12-05T01:00:00Z"), ("2026-12-04", None, 1.03, "2026-12-05T01:00:00Z")]
a1b, n1b = FX.align_fx("EURUSD=X", r1b, S3[:1])
check("row 1: no usable open -> the close, and the basis says so", (a1b, n1b["last"]["basis"]),
      ([1.03], "next_bar_close"))
a1c, _ = FX.align_fx("EURUSD=X", [("2026-12-04", 1.01, 1.03, "")], S3[:1])
check("row 1: an empty fetch time counts as fetched on the bar's own date (a next bar)", a1c, [1.01])
# Row 2: b > D but fetched on or before D (dated ahead) -> never a next bar.
r2 = [("2026-12-04", 1.01, 1.01, "2026-12-07T01:00:00Z"), ("2026-12-05", 1.01, 1.02, "2026-12-04T22:07:00Z"),
      ("2026-12-07", 1.03, 1.03, "2026-12-08T01:00:00Z"), ("2026-12-08", 1.05, 1.05, "2026-12-08T01:00:00Z")]
a2, n2_ = FX.align_fx("XXXUSD=X", r2, S3[1:])
check("row 2: a Friday-night bar dated Saturday is skipped; Friday takes Monday's open", a2, [1.03, 1.05])
a2b, _ = FX.align_fx("XXXUSD=X", r2[:2], ["2026-12-03", "2026-12-04", "2026-12-07"])
check("row 2: with no other later bar a non-last session is a hole (None), not the dated-ahead open",
      a2b[1:], [None, 1.01])
# Row 3: last session, a bar fetched on D after the close (dated D or dated ahead) -> its close.
r3 = [("2026-12-04", 1.0, 1.0, "2026-12-07T01:00:00Z"), ("2026-12-07", 1.01, 1.02, "2026-12-07T18:00:00Z"),
      ("2026-12-08", 1.01, 1.04, "2026-12-07T22:07:00Z")]
a3, n3 = FX.align_fx("MXNUSD=X", r3, S3[1:])
check("row 3: the dated-ahead bar fetched after the close gives the last session's rate (its close)",
      (a3, n3["last"]["basis"], n3["last"].get("dated_ahead")), ([1.01, 1.04], "quote_after_close", True))
check("row 3: the dated-ahead row is reported", n3["dated_ahead"], ["2026-12-08"])
r3b = [r3[0], ("2026-12-07", 1.01, 1.03, "2026-12-07T22:01:00Z"), ("2026-12-08", 1.01, 1.04, "2026-12-07T22:07:00Z")]
a3b, _ = FX.align_fx("MXNUSD=X", r3b, S3[1:])
check("row 3: of two after-close quotes the later-fetched one is used", a3b[-1], 1.04)
# Row 4: last session, only before-close fetches (dated ahead included) -> carried, said so.
r4 = [r3[0], r3[1], ("2026-12-08", 1.01, 1.04, "2026-12-07T19:00:00Z")]
a4, n4 = FX.align_fx("MXNUSD=X", r4, S3[1:])
check("row 4: a dated-ahead bar fetched BEFORE the close is not used; the value is carried and marked",
      (a4, n4["last"]["basis"]), ([1.01, 1.01], "before_close"))
# Row 5: a non-last session with no next bar within FX_NEXT_MAX_DAYS -> None.
a5, _ = FX.align_fx("XXXUSD=X", [("2026-12-20", 1.0, 1.0, "2026-12-21T01:00:00Z")], S3)
check("row 5: no bar within FX_NEXT_MAX_DAYS -> None", a5[:2], [None, None])

print("\nD15 regression: tonight's real MXN / ILS / CLP rows (2026-12-07 22:07 UTC run), as stored")
# Yahoo returned the live bar dated 12-08 (same open/high/low as the 18:00 UTC 12-07 row)
# and no 12-07 bar, so the 12-07 rows stayed the 18:00 UTC partial bars. The old rule took
# the 12-08 row's OPEN (the 00:00 UTC 12-07 rate, also session 12-04's value): a zero move.
REAL = {
    "MXNUSD=X": [("2026-12-04", 0.05074918642640114, 0.0507529191672802, "2026-12-07T22:07:37Z"),
                 ("2026-12-07", 0.05062521994113922, 0.050428133457899094, "2026-12-07T18:00:10Z"),
                 ("2026-12-08", 0.05062521994113922, 0.05045917630195618, "2026-12-07T22:07:37Z")],
    "ILSUSD=X": [("2026-12-04", 0.3041510581970215, 0.30698952078819275, "2026-12-07T22:07:26Z"),
                 ("2026-12-07", 0.30511990189552307, 0.3025169372558594, "2026-12-07T18:00:05Z"),
                 ("2026-12-08", 0.30511990189552307, 0.30249863862991333, "2026-12-07T22:07:26Z")],
    "CLPUSD=X": [("2026-12-04", 0.0009714490734040737, 0.0009714490734040737, "2026-12-07T22:07:38Z"),
                 ("2026-12-07", 0.0009705062839202583, 0.0009736150386743248, "2026-12-07T17:59:57Z"),
                 ("2026-12-08", 0.0009705062839202583, 0.0009727152646519244, "2026-12-07T22:07:38Z")]}
for sym, rb in REAL.items():
    ra, rn = FX.align_fx(sym, rb, ["2026-12-04", "2026-12-07"])
    check(sym + ": 12/04 = the 12-07 bar's open, 12/07 = the 22:07 quote (the 12-08 row's close)",
          (ra, rn["last"]["basis"]), ([rb[1][1], rb[2][2]], "quote_after_close"))
    check(sym + ": the move for 12/07 is not zero", ra[1] != ra[0], True)
psr, rpr = FX.fx_panel({"EWW": [10.0, 10.0], "MXNUSD=X": [None, None]}, ["2026-12-04", "2026-12-07"],
                       bars={"MXNUSD=X": REAL["MXNUSD=X"]})
rwr = FX.fx_rows(psr, [{"t": "EWW"}], _r, None, dt.date(2026, 12, 7), windows=(1,), report=rpr)["EWW"]
check("the EWW row says its last-session rate is provisional (fx_prov), and fx_last does not fire",
      ("MXN" in rwr.get("fx_prov", ""), "2026-12-07" in rwr.get("fx_prov", ""), "fx_last" in rwr), (True, True, False))
check("the report lists the dated-ahead row", rpr.get("dated_ahead"), {"MXNUSD=X": ["2026-12-08"]})

print("\nD13: an unlisted one-day move over the limit puts a note on the row, not a dash")
jd = ["2026-10-22", "2026-10-23", "2026-10-26", "2026-10-27"]
psj, rpj = FX.fx_panel({"EWZ": [10.0, 10.0, 8.0, 8.0], "BRLUSD=X": [1.0, 1.0, 0.90, 0.90],
                        "EWJ": [5.0, 5.0, 5.0, 5.0], "JPYUSD=X": [0.0066] * 4}, jd)
rwj = FX.fx_rows(psj, [{"t": "EWZ"}], _r, None, dt.date(2026, 10, 27), windows=(3,), report=rpj)["EWZ"]
check("the row keeps its figure", rwj["loc"]["3"] is not None, True)
check("...and names the currency, move and date", rwj.get("fx_note", ""),
      "unreviewed currency move over 8% in the figure: BRL -10.0% on 2026-10-26")
rwk = FX.fx_rows(psj, [{"t": "EWJ"}], _r, None, dt.date(2026, 10, 27), windows=(3,), report=rpj)
check("a row whose currencies did not jump carries no note", ("loc" in rwk["EWJ"], "fx_note" in rwk["EWJ"]),
      (True, False))

def _live():
    """The live price database, or None in a copy that ships without it (jr-dash test_all)."""
    try:
        return pricedb.connect(readonly=True)
    except pricedb.PriceDBError:
        return None


print("\nN2 regression on real data (EWZ / BRLUSD=X, October 2026 runoff)")
lv0 = _live()
if lv0 is None:
    print("  SKIP  no price database beside this copy: the real-data regression is not run here")
else:
    spyd = [r[0] for r in lv0.execute("SELECT date FROM daily_prices WHERE ticker='SPY' AND close IS NOT NULL "
                                      "AND date BETWEEN '2025-12-01' AND '2026-12-04' ORDER BY date")]
    ewz = dict(lv0.execute("SELECT date, COALESCE(adj_close, close) FROM daily_prices WHERE ticker='EWZ' "
                           "AND date BETWEEN '2025-12-01' AND '2026-12-04'").fetchall())
    brl_bars = FX.load_fx_bars(lv0).get("BRLUSD=X") or []
    lv0.close()
    brl, _ = FX.align_fx("BRLUSD=X", brl_bars, spyd)
    i26 = spyd.index("2026-10-26")
    check("EWZ fell about 20% on 10/26", ewz["2026-10-26"] / ewz["2026-10-23"] - 1 < -0.15, True)
    check("the aligned real falls on the same session (Yahoo's 10/27 bar, -7.5% open to open; -7.7% on closes)",
          round(brl[i26] / brl[i26 - 1] - 1, 3), -0.075)


    def _corr(a, b):
        n = len(a); ma = sum(a) / n; mb = sum(b) / n
        cv = sum((x - ma) * (y - mb) for x, y in zip(a, b))
        return cv / (sum((x - ma) ** 2 for x in a) * sum((y - mb) ** 2 for y in b)) ** 0.5


    pr = [(ewz[spyd[i]] / ewz[spyd[i - 1]] - 1, brl[i] / brl[i - 1] - 1) for i in range(1, len(spyd))
          if spyd[i] in ewz and spyd[i - 1] in ewz and brl[i] and brl[i - 1]]
    check("EWZ vs the aligned real: same-session correlation over a year is high (was -0.04)",
          _corr(*zip(*pr)) > 0.6, True)

print("\nreal quote levels: every pair is USD per unit and in a sane range (an inverted or")
print("mis-scaled series fails here)")
# Sanity bands, USD per unit, wide enough for years of normal moves, narrow enough that an
# inverted quote (units per dollar) or a factor-of-100 scale error lands outside.
LEVEL_BAND = {
    "JPY": (0.004, 0.012), "GBP": (1.0, 1.8), "AUD": (0.5, 0.9), "CHF": (0.9, 1.5), "SEK": (0.07, 0.14),
    "NOK": (0.07, 0.13), "NZD": (0.45, 0.8), "SGD": (0.65, 0.9), "HKD": (0.1270, 0.1292),
    "ILS": (0.22, 0.36), "CNY": (0.12, 0.17), "INR": (0.009, 0.015), "KRW": (0.0005, 0.001),
    "IDR": (0.00004, 0.00009), "MYR": (0.18, 0.30), "THB": (0.024, 0.036), "BRL": (0.13, 0.26),
    "MXN": (0.04, 0.07), "CLP": (0.0008, 0.0014), "COP": (0.0002, 0.00035), "ZAR": (0.04, 0.08),
    "SAR": (0.26, 0.28), "AED": (0.270, 0.275), "TRY": (0.01, 0.05), "PLN": (0.2, 0.32),
    "EUR": (0.95, 1.35), "TWD": (0.026, 0.038), "CAD": (0.65, 0.85), "DKK": (0.13, 0.18)}
check("every listed exchange rate has a band",
      sorted({s[:3] for s in FX.INPUT_FX | FX.EARLIER_FX} - set(LEVEL_BAND)), [])
lv = _live()
if lv is None:
    print("  SKIP  no price database beside this copy: the level bands are not checked here")
else:
    out_of_band = []
    for ccy, (lo, hi) in sorted(LEVEL_BAND.items()):
        row = lv.execute("SELECT date, close FROM daily_prices WHERE ticker=? AND close IS NOT NULL "
                         "ORDER BY date DESC LIMIT 1", (ccy + "USD=X",)).fetchone()
        if not row or not (lo <= row[1] <= hi):
            out_of_band.append((ccy, row))
    lv.close()
    check("the latest close of every pair sits in its band", out_of_band, [])

print("\nweights dated after the panel are not used (review: panel-date honesty)")
WF = {"funds": {"EFA": {"period": "2026-12-31", "weights": {"EUR": 1.0}}}}
fut = FX.fx_rows(bser, [{"t": "EFA"}], _r, WF, dt.date(2026, 12, 4), windows=(63,))["EFA"]
check("a filing period after the panel's last session gives no figure", fut["method"], None)
check("...and says why", "dated after this session" in fut["why"], True)

print("\nthe weights refresh: atomic, never overwrites good weights with a bad parse (review 3b)")
import rotation_members as RM


def _nport(lines, period="2026-10-31", series="S000099999"):
    secs = "".join(
        '<invstOrSec><name>%s</name><pctVal>%s</pctVal><assetCat>EC</assetCat><curCd>%s</curCd>'
        '<units>NS</units><balance>100</balance><valUSD>1000</valUSD><invCountry>%s</invCountry>'
        '<identifiers><isin value="%s"/></identifiers></invstOrSec>' % (n, w, c, k, i)
        for (n, w, c, k, i) in lines)
    return ('<edgarSubmission xmlns="http://www.sec.gov/edgar/nport"><formData><genInfo>'
            '<seriesId>%s</seriesId><seriesName>Test Fund</seriesName><repPdDate>%s</repPdDate>'
            '</genInfo><invstOrSecs>%s</invstOrSecs></formData></edgarSubmission>' % (series, period, secs)).encode()


good_lines = [("CO %d" % i, "4.0", "JPY", "JP", "JP%010d" % i) for i in range(25)]
bad_lines = [("CO 1", "50.0", "JPY", "JP", "JP0000000001")]
cover_lines = [("CO %d" % i, "4.0", "XYZ", "ZZ", "ZZ%010d" % i) for i in range(25)]
d0 = tempfile.mkdtemp(prefix="intl_fx_refresh_")
wpath = os.path.join(d0, "w.json")
old = {"funds": {"EFA": {"fund": "Test Fund", "series": "S000099999", "acc": "0000000000-26-000001",
                         "period": "2026-07-31", "checked": "2026-11-01", "n_sec": 25,
                         "method": FX.WEIGHTS_METHOD, "weights": {"JPY": 1.0},
                         "error_last": "URLError: old"}}}
with open(wpath, "w", encoding="utf-8") as fh:
    json.dump(old, fh)
orig_latest = RM.nport_latest


def fake_get(blob):
    return lambda url: blob if "primary_doc" in url else b"<feed/>"


RM.nport_latest = lambda _b: {"acc": "0000000000-26-000002", "cik": "1", "filed": "2026-12-01"}
try:
    for label, lines in (("a filing that parses to one line", bad_lines),
                         ("a filing whose currencies fail the coverage rule", cover_lines)):
        FX.refresh(wpath, ["EFA"], dt.date(2026, 12, 7), get=fake_get(_nport(lines)), log=lambda *a: None)
        e = json.load(open(wpath, encoding="utf-8"))["funds"]["EFA"]
        check(label + ": the good weights are kept", (e["weights"], e["acc"], e["period"]),
              ({"JPY": 1.0}, "0000000000-26-000001", "2026-07-31"))
        check(label + ": the error is recorded", e["error_last"].startswith("Refused"), True)
        check(label + ": the check date is NOT stamped", e["checked"], "2026-11-01")
        check(label + ": the refusal is recorded for the board (N5)",
              (e.get("refused") or {}).get("acc"), "0000000000-26-000002")
    rrow = FX.fx_rows(bser, [{"t": "EFA"}], _r, {"funds": {"EFA": dict(e, period="2026-07-31")}},
                      dt.date(2026, 12, 4), windows=(63,))["EFA"]
    check("the board row carries the refusal (weights_note)",
          rrow.get("weights_note", "").startswith("weights from the 2026-07-31 filing; the newer filing (period "
                                                  "2026-10-31) was not accepted"), True)
    # --accept: a fund that really shrank (11 lines vs 25 before) is refused, then accepted.
    small = [("CO %d" % i, "9.0", "JPY", "JP", "JP%010d" % i) for i in range(11)]
    FX.refresh(wpath, ["EFA"], dt.date(2026, 12, 7), get=fake_get(_nport(small)), log=lambda *a: None)
    check("a filing under half the previous line count is refused",
          json.load(open(wpath, encoding="utf-8"))["funds"]["EFA"]["acc"], "0000000000-26-000001")
    FX.refresh(wpath, ["EFA"], dt.date(2026, 12, 7), get=fake_get(_nport(small)), log=lambda *a: None,
               accept=["EFA"])
    e = json.load(open(wpath, encoding="utf-8"))["funds"]["EFA"]
    check("--accept EFA takes it, and the refusal clears", (e["acc"], e["n_sec"], "refused" in e),
          ("0000000000-26-000002", 11, False))
    RM.nport_latest = lambda _b: {"acc": "0000000000-26-000003", "cik": "1", "filed": "2026-12-02"}
    FX.refresh(wpath, ["EFA"], dt.date(2026, 12, 7), get=fake_get(_nport(bad_lines)), log=lambda *a: None,
               accept=["EFA"])
    e = json.load(open(wpath, encoding="utf-8"))["funds"]["EFA"]
    check("--accept still refuses a filing under the absolute floor (MIN_LINES)",
          (e["acc"], e["refused"]["acc"]), ("0000000000-26-000002", "0000000000-26-000003"))
    RM.nport_latest = lambda _b: {"acc": "0000000000-26-000002", "cik": "1", "filed": "2026-12-01"}
    check("the CLI takes --accept", FX.main.__code__.co_consts.__contains__("--accept"), True)
    # restore the starting state for the tests below
    with open(wpath, "w", encoding="utf-8") as fh:
        json.dump(old, fh)
    check("a temp file under data/ is gitignored (N6)",
          (os.system('git check-ignore -q "data/intl_fx_weights.json.tmp"') == 0) if os.path.exists(".git")
          # a copy with no .git (jr-dash test_all) cannot ask git: read the rule itself
          else ("data/*.tmp" in open(".gitignore", encoding="utf-8").read().split()), True)
    # A good filing: new weights, the old error cleared.
    FX.refresh(wpath, ["EFA"], dt.date(2026, 12, 8), get=fake_get(_nport(good_lines)), log=lambda *a: None)
    e = json.load(open(wpath, encoding="utf-8"))["funds"]["EFA"]
    check("a good filing replaces the weights", (e["weights"], e["period"], e["checked"]),
          ({"JPY": 1.0}, "2026-10-31", "2026-12-08"))
    check("...and clears the stored error", ("error_last" in e, "error_at" in e), (False, False))
    # The same filing again after an error: the error clears on that path too.
    e["error_last"], e["checked"] = "URLError: x", "2026-11-01"
    json.dump({"funds": {"EFA": e}}, open(wpath, "w", encoding="utf-8"))
    FX.refresh(wpath, ["EFA"], dt.date(2026, 12, 9), get=fake_get(_nport(good_lines)), log=lambda *a: None)
    e = json.load(open(wpath, encoding="utf-8"))["funds"]["EFA"]
    check("an unchanged filing also clears the stored error", ("error_last" in e, e["checked"]),
          (False, "2026-12-09"))
    check("no temp file is left behind", sorted(os.listdir(d0)), ["w.json"])
    # The write is atomic: a failure while writing leaves the old file whole.
    before = open(wpath, encoding="utf-8").read()
    orig_dump = json.dump
    try:
        def boom(*a, **k):
            raise OSError("disk full")
        json.dump = boom
        try:
            FX.write_atomic(wpath, {"x": 1})
        except OSError:
            pass
    finally:
        json.dump = orig_dump
    check("a write that dies part-way leaves the old file intact", open(wpath, encoding="utf-8").read(), before)
finally:
    RM.nport_latest = orig_latest
    shutil.rmtree(d0, ignore_errors=True)

print("\nwiring")
check("every added exchange rate is listed in tickers.txt",
      sorted(FX.INPUT_FX - set(T.load_groups())), [])
check("and every one is an input only (no technicals row, no rank)", FX.INPUT_FX <= T.INPUT_ONLY, True)
check("every currency a single-country fund uses has a series listed",
      sorted({FX.fx_symbol(c) for c in FX.SINGLE_CCY.values()} - set(T.load_groups())), [])
check("every international ladder row has a method",
      sorted(e["t"] for e in RG.REG_INTL + RG.REG_COUNTRY
             if e["t"] not in FX.SINGLE_CCY and e["t"] not in FX.BASKET_FUNDS), [])
wd = FX.load_weights()
check("the committed weights file covers every basket fund",
      sorted(t for t in FX.BASKET_FUNDS if not ((wd or {}).get("funds", {}).get(t) or {}).get("weights")), [])

shutil.rmtree(_tmp, ignore_errors=True)
print("\n" + ("all tests passed" if not fails else f"{fails} FAILED"))
sys.exit(1 if fails else 0)
