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
cz, bad = FX.clean_fx(zar)
check("the rand's two bad ticks are rejected", [zar_d[i] for i in bad], ["2025-01-15", "2025-01-17"])
check("...and replaced by the previous good close", cz, [zar[0], zar[0], zar[2], zar[2], zar[4], zar[5]])
check("a genuine big move that does not come back passes (Taiwan dollar, 5/2025, +4.6% then +5.3%)",
      FX.clean_fx([0.0311414, 0.0325687, 0.0342936, 0.0333582, 0.0329048])[1], [])
check("a devaluation that holds passes (-20%, stays there)", FX.clean_fx([1.0, 0.8, 0.79, 0.8])[1], [])
check("a spike on the last session cannot be confirmed and is kept", FX.clean_fx([1.0, 1.0, 1.2])[1], [])
check("missing sessions stay missing; the reversal is looked for past them",
      FX.clean_fx([None, 1.0, 1.2, None, 1.005]), ([None, 1.0, 1.0, None, 1.005], [2]))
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
check("the report lists what was replaced", (rz["rejected"], rz["n_rejected"], rz["limit"]),
      ({"ZARUSD=X": ["2025-01-15", "2025-01-17"]}, 2, 0.08))
check("the input series is not modified in place", zar[1], 0.0606101)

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
lv = pricedb.connect(readonly=True)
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
        check(label + ": the error is recorded", e["error_last"].startswith("ValueError"), True)
        check(label + ": the check date is NOT stamped", e["checked"], "2026-11-01")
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
