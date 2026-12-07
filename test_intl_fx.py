"""Tests for intl_fx.py -- the international ladders' currency-adjusted (local) returns.

    python test_intl_fx.py
"""
import datetime as dt
import math
import sqlite3
import sys

import intl_fx as FX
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
conn = sqlite3.connect(":memory:")
conn.execute("CREATE TABLE daily_prices (ticker TEXT, date TEXT, open REAL, high REAL, low REAL, "
             "close REAL, volume REAL, adj_close REAL)")
days = [dt.date(2026, 11, 23) + dt.timedelta(days=i) for i in range(14)]
us = [d.isoformat() for d in days if d.weekday() < 5 and d != dt.date(2026, 11, 26)]
for i, d in enumerate(us):
    for tk, px in (("SPY", 100 + i), ("EWJ", 50.0 + i)):
        conn.execute("INSERT INTO daily_prices VALUES (?,?,?,?,?,?,?,?)", (tk, d, px, px, px, px, 1, px))
fxp = {}
for i, d in enumerate(days):
    if d.weekday() == 5:
        continue                              # no Saturday bar
    fxp[d.isoformat()] = 0.0060 + 0.0001 * i  # a bar on the holiday and on Sunday
for d, px in fxp.items():
    conn.execute("INSERT INTO daily_prices VALUES (?,?,?,?,?,?,?,?)", ("JPYUSD=X", d, px, px, px, px, 0, px))
dates, series = RG.build_panel(conn)
check("the panel axis is the US sessions only", dates, us)
check("the currency on the Friday after the holiday is Friday's own close",
      series["JPYUSD=X"][dates.index("2026-11-27")], fxp["2026-11-27"])
check("the currency on Monday 11/30 is Monday's close, not Sunday's",
      series["JPYUSD=X"][dates.index("2026-11-30")], fxp["2026-11-30"])
row = FX.fx_rows(series, [{"t": "EWJ"}], _r, None, dt.date(2026, 12, 4), windows=(5,))["EWJ"]
i1, i0 = len(dates) - 1, len(dates) - 6
want = (series["EWJ"][i1] / series["EWJ"][i0]) / (fxp[dates[i1]] / fxp[dates[i0]]) - 1
check("a 5-session local return spans the same two sessions in both legs", row["loc"]["5"], want, 1e-6)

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

print("\n" + ("all tests passed" if not fails else f"{fails} FAILED"))
sys.exit(1 if fails else 0)
