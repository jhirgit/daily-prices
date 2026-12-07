"""intl_fx.py -- the currency move inside each international ladder row (12/7/26).

Jake, 12/7/26: "Is there a way we can add a currency adjusted return as well?" Every
row of regime.REG_INTL / REG_COUNTRY is a US-listed fund priced in dollars, so its
return is the local market's return AND the move of its currencies against the
dollar. This module splits the two:

    local return = (1 + dollar return) / (1 + currency return) - 1

where `currency return` is the dollar value of one unit of the currency (Yahoo
`XXXUSD=X`, quoted as USD per unit, the "Macro FX rates, USD per unit" block of
tickers.txt) over the same window. A rising currency means a dollar holder earned
MORE than the local market, so the local return is the smaller number.

Two methods, recorded per row:

  single  -- a fund whose holdings are in one currency (Japan, Germany, euro area,
             UK, Canada, Australia, India, Korea, Taiwan, Brazil, Mexico): that
             currency, SINGLE_CCY below.
  basket  -- a fund spread over several currencies: a weighted basket, the weights
             being the share of the fund's stock holdings denominated in each
             currency in its latest SEC N-PORT filing (the `curCd` of every
             security line; rotation_members.parse_nport reads it). Approximate:
             the weights are a quarter-end snapshot and the basket return is the
             weighted sum of the currency returns. A depositary receipt or other
             dollar line counts as dollars (no currency move). Currencies with no
             price series here are dropped and the rest re-weighted (they move
             with the covered basket); a row whose covered weight is under
             MIN_COVER gets no figure at all.

The weights live in data/intl_fx_weights.json (committed with the job's data/),
refreshed by `python intl_fx.py --refresh` (EDGAR listed at most once a week per
fund, a document downloaded only when a newer filing exists). They EXPIRE: a
filing whose period ended more than WEIGHTS_MAX_AGE days ago gives no figure (a
dash on the board, with the reason), never a stale number.

DISPLAY ONLY. Nothing here is in any ranking, third, streak or tell: the ladders
rank on the dollar return, which is what a US holder earns.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
WEIGHTS_PATH = os.path.join(HERE, "data", "intl_fx_weights.json")

# Single-currency funds -> ISO currency. EWY's N-PORT is 100% KRW, INDA's INR, and so on;
# these are country funds by mandate.
SINGLE_CCY = {
    "EWJ": "JPY", "EWG": "EUR", "EZU": "EUR", "EWU": "GBP", "EWC": "CAD", "EWA": "AUD",
    "INDA": "INR", "EWY": "KRW", "EWT": "TWD", "EWZ": "BRL", "EWW": "MXN",
}
# Multi-currency funds -> weights from their own N-PORT. MCHI is here on purpose: MSCI
# China is mostly Hong Kong listings (HKD, pegged to the dollar), some mainland A shares
# (CNY) and some US-listed receipts (USD), so its own book decides the mix.
BASKET_FUNDS = ["ACWX", "EFA", "EEM", "EMXC", "EFG", "EFV", "SCZ", "EEMS",
                "VGK", "EPP", "AAXJ", "ILF", "MCHI"]

WINDOWS = (21, 63, 126, 252)     # the ladder's 21d / 63d / 126d / 252d columns
MIN_COVER = 0.90                 # covered share of the stock book a basket needs
WEIGHTS_MAX_AGE = 200            # days from the filing's period end: a quarter, N-PORT's
                                 # ~60-day publication lag, and a month of slack
STALE_DAYS = 7                   # EDGAR is listed again for a fund after this many days
WEIGHTS_METHOD = "curCd; dollar lines by issuer country"   # a change re-reads every filing


# The exchange rates added to tickers.txt for this module (12/7/26). technicals.INPUT_ONLY
# takes them: price inputs only, no technicals row, never in the 12-1 rank pool. The four
# that were already listed (EUR, TWD, CAD, DKK) keep their rows as before.
INPUT_FX = frozenset(c + "USD=X" for c in (
    "JPY", "GBP", "AUD", "CHF", "SEK", "NOK", "NZD", "SGD", "HKD", "ILS", "CNY", "INR", "KRW",
    "IDR", "MYR", "THB", "BRL", "MXN", "CLP", "COP", "ZAR", "SAR", "AED", "TRY", "PLN"))


def fx_symbol(ccy):
    """Yahoo's USD-per-unit quote for a currency; None for the dollar itself."""
    return None if ccy == "USD" else ccy + "USD=X"


def _ret(c, lag):
    """Simple return over `lag` sessions at the last bar (regime.ret's rule)."""
    if not c or len(c) <= lag:
        return None
    a, b = c[-1 - lag], c[-1]
    if a is None or b is None or a <= 0:
        return None
    return b / a - 1.0


def local_return(r_usd, r_fx):
    """(1 + dollar return) / (1 + currency return) - 1. None when either is missing."""
    if r_usd is None or r_fx is None or r_fx <= -1.0:
        return None
    return (1.0 + r_usd) / (1.0 + r_fx) - 1.0


def basket_weights(ccy_w, series, min_cover=MIN_COVER):
    """{ccy: share of the stock book} -> ({ccy: weight renormalised over the covered
    currencies}, covered share). The dollar is always covered (its move is zero); any
    other currency is covered when its USD-per-unit series is in `series`."""
    tot = sum(w for w in ccy_w.values() if w and w > 0)
    if tot <= 0:
        return None, 0.0
    cov = {c: w for c, w in ccy_w.items()
           if w and w > 0 and (c == "USD" or series.get(fx_symbol(c)))}
    share = sum(cov.values()) / tot
    if share < min_cover:
        return None, share
    s = sum(cov.values())
    return {c: w / s for c, w in cov.items()}, share


def basket_return(weights, series, lag):
    """The weighted sum of each currency's return over `lag` sessions (dollar = 0)."""
    tot = 0.0
    for c, w in weights.items():
        if c == "USD":
            continue
        r = _ret(series.get(fx_symbol(c)), lag)
        if r is None:
            return None
        tot += w * r
    return tot


def _age_days(period, today):
    try:
        return (today - dt.date.fromisoformat(period)).days
    except (TypeError, ValueError):
        return None


def load_weights(path=WEIGHTS_PATH):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def fx_rows(series, entries, rnd, weights_doc=None, today=None, windows=WINDOWS):
    """The per-row currency split for one ladder, as {ticker: {...}}.

    A row with a figure: {"method": "single"|"basket", "ccy": {ccy: weight} (top
    currencies, the rest folded into "other"), "covered": share, "asof": filing period
    (basket only), "fx": {"21": r, ...}, "loc": {"21": r, ...}}. A row without one:
    {"method": None, "why": "<plain reason>"}. `series` is regime's panel (fund AND
    currency closes on the same SPY-session axis, each as of its own last close on or
    before the session -- build_panel's alignment), so the two legs of every window
    start and end on the same sessions."""
    today = today or dt.date.today()
    funds = ((weights_doc or {}).get("funds") or {})
    out = {}
    for e in entries:
        t = e["t"]
        c = series.get(t)
        if not c:
            continue
        rec = {}
        if t in SINGLE_CCY:
            ccy = SINGLE_CCY[t]
            if not series.get(fx_symbol(ccy)):
                out[t] = {"method": None, "why": "no price history yet for the " + ccy + " exchange rate"}
                continue
            w, rec = {ccy: 1.0}, {"method": "single", "ccy": {ccy: 1.0}, "covered": 1.0}
        elif t in BASKET_FUNDS:
            f = funds.get(t) or {}
            cw = f.get("weights")
            if not cw:
                out[t] = {"method": None, "why": "no currency weights on file for this fund"}
                continue
            age = _age_days(f.get("period"), today)
            if age is None or age > WEIGHTS_MAX_AGE:
                out[t] = {"method": None, "why": "the currency weights are out of date (filing period "
                          + str(f.get("period")) + ")"}
                continue
            w, share = basket_weights(cw, series)
            if w is None:
                out[t] = {"method": None, "why": "price history covers only %d%% of the fund's currencies"
                          % round(share * 100)}
                continue
            top = sorted(w.items(), key=lambda kv: -kv[1])
            shown = dict((k, rnd(v, 4)) for k, v in top[:6])
            if len(top) > 6:
                shown["other"] = rnd(sum(v for _, v in top[6:]), 4)
            rec = {"method": "basket", "ccy": shown, "covered": rnd(share, 4), "asof": f.get("period")}
        else:
            out[t] = {"method": None, "why": "no currency method for this fund"}
            continue
        fx, loc = {}, {}
        for L in windows:
            rf = basket_return(w, series, L)
            fx[str(L)] = rnd(rf)
            loc[str(L)] = rnd(local_return(_ret(c, L), rf))
        rec["fx"], rec["loc"] = fx, loc
        out[t] = rec
    return out


# ---------------------------------------------------------------------------
# weights refresh (EDGAR N-PORT), reusing rotation_members' parser and URLs
# ---------------------------------------------------------------------------
# Issuer country (N-PORT invCountry, ISO 3166) -> its currency, for DOLLAR-denominated
# lines only: a depositary receipt of a Brazilian bank is priced in dollars but moves
# with the real, so it is counted in the real. A US issuer, or a country not listed
# here, stays in dollars. ILF is the fund this matters for (about half its book is
# US-listed receipts of Latin American companies).
COUNTRY_CCY = {
    "BR": "BRL", "MX": "MXN", "CL": "CLP", "CO": "COP", "PE": "PEN", "AR": "ARS",
    "CN": "CNY", "HK": "HKD", "TW": "TWD", "KR": "KRW", "IN": "INR", "ID": "IDR", "TH": "THB",
    "MY": "MYR", "PH": "PHP", "SG": "SGD", "ZA": "ZAR", "SA": "SAR", "AE": "AED", "QA": "QAR",
    "KW": "KWD", "TR": "TRY", "PL": "PLN", "HU": "HUF", "CZ": "CZK", "EG": "EGP", "IL": "ILS",
    "JP": "JPY", "GB": "GBP", "CH": "CHF", "AU": "AUD", "NZ": "NZD", "CA": "CAD", "SE": "SEK",
    "DK": "DKK", "NO": "NOK",
    "DE": "EUR", "FR": "EUR", "NL": "EUR", "IT": "EUR", "ES": "EUR", "BE": "EUR", "FI": "EUR",
    "IE": "EUR", "AT": "EUR", "PT": "EUR", "LU": "EUR", "GR": "EUR",
}


def line_countries(blob):
    """NPORT-P primary_doc.xml -> {isin: issuer country code} for every line with both."""
    import xml.etree.ElementTree as ET
    ns = "{http://www.sec.gov/edgar/nport}"
    out = {}
    for s in ET.fromstring(blob).iter(ns + "invstOrSec"):
        cty = (s.findtext(ns + "invCountry") or "").strip().upper()
        idf = s.find(ns + "identifiers")
        e = idf.find(ns + "isin") if idf is not None else None
        isin = ((e.get("value") if e is not None else "") or "").strip().upper()
        if cty and isin:
            out[isin] = cty
    return out


def ccy_weights(doc, countries=None):
    """A parsed N-PORT (rotation_members.parse_nport, keep=None) -> {ccy: share of the
    stock lines}. A dollar line takes its issuer country's currency (COUNTRY_CCY) when
    `countries` ({isin: country}) knows it. A line with no currency code is left out of
    the denominator."""
    agg = {}
    countries = countries or {}
    for x in doc.get("lines") or []:
        c = (x.get("ccy") or "").upper()
        if c == "USD":
            c = COUNTRY_CCY.get(countries.get(x.get("isin") or ""), "USD")
        if c and x.get("w"):
            agg[c] = agg.get(c, 0.0) + x["w"]
    tot = sum(agg.values())
    return {c: round(w / tot, 6) for c, w in sorted(agg.items(), key=lambda kv: -kv[1])} if tot > 0 else {}


def refresh(path=WEIGHTS_PATH, tickers=BASKET_FUNDS, today=None, get=None, log=print, force=False):
    import rotation_members as RM          # lazy: rotation_members imports regime, which imports this
    import fetch_insiders
    get = get or fetch_insiders.get
    today = today or dt.date.today()
    doc = load_weights(path) or {}
    funds = doc.get("funds") or {}
    smap = None
    for t in tickers:
        f = funds.get(t) or {}
        if not force and f.get("checked") and (today - dt.date.fromisoformat(f["checked"])).days <= STALE_DAYS:
            continue
        try:
            sid = RM.SERIES_FIX.get(t) or f.get("series")
            if not sid:
                if smap is None:
                    smap = RM.series_map(get(RM.MF_URL))
                sid = smap.get(t)
            if not sid:
                raise ValueError("not in SEC company_tickers_mf.json")
            lst = RM.nport_latest(get(RM.NPORT_LIST_URL.format(sid=sid)))
            if not lst:
                raise ValueError("EDGAR lists no NPORT-P for series " + sid)
            if lst["acc"] == f.get("acc") and f.get("weights") and f.get("method") == WEIGHTS_METHOD:
                f["checked"] = today.isoformat()
                funds[t] = f
                continue
            blob = get(RM.NPORT_DOC_URL.format(cik=lst["cik"], acc=lst["acc"].replace("-", "")))
            nd = RM.parse_nport(blob, keep=None)
            if nd["series"] and nd["series"] != sid:
                raise ValueError("filing is for %s, not %s" % (nd["series"], sid))
            funds[t] = {"fund": nd["fund"], "series": sid, "acc": lst["acc"], "filed": lst["filed"],
                        "period": nd["period"], "checked": today.isoformat(), "n_sec": nd["n_sec"],
                        "method": WEIGHTS_METHOD, "weights": ccy_weights(nd, line_countries(blob))}
            log("  %s: %s, period %s, %d securities, %s" % (t, nd["fund"], nd["period"], nd["n_sec"],
                ", ".join("%s %.1f%%" % (c, w * 100) for c, w in list(funds[t]["weights"].items())[:6])))
        except Exception as ex:          # keep the last good weights; their expiry still applies
            f["error_last"] = "%s: %s" % (type(ex).__name__, str(ex)[:100])
            f["checked"] = today.isoformat()
            funds[t] = f
            log("[warn] %s: %s" % (t, f["error_last"]))
    out = {"what": "Currency weights of the multi-country funds on the Technicals international ladders: "
                   "the share of each fund's stock holdings denominated in each currency, from the fund's "
                   "latest SEC N-PORT filing (security lines' currency code; a dollar line of a foreign "
                   "issuer counts in its home currency). Used by intl_fx.py for the "
                   "currency-adjusted (local) returns; a filing whose period ended more than "
                   + str(WEIGHTS_MAX_AGE) + " days ago is not used.",
           "source": "SEC EDGAR NPORT-P primary_doc.xml, latest filing per fund series",
           "generated_at": today.isoformat(), "funds": {t: funds[t] for t in sorted(funds)}}
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(out, fh, indent=1, sort_keys=False)
        fh.write("\n")
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--refresh", action="store_true", help="bring data/intl_fx_weights.json up to date from EDGAR")
    ap.add_argument("--force", action="store_true", help="list every fund's filings now, not weekly")
    ap.add_argument("--out", default=WEIGHTS_PATH)
    a = ap.parse_args(argv)
    if a.refresh:
        refresh(a.out, force=a.force)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
