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
             weighted sum of the currency returns. A line priced in dollars or
             Hong Kong dollars is assigned to the currency of the economy the
             company sits in (`line_ccy` below: China -> renminbi, an ADR of a
             Brazilian bank -> real, an offshore holding company by a dated
             hand-kept list); a US company stays in dollars. Currencies with no
             price series here are dropped and the rest re-weighted (they move
             with the covered basket); a row whose covered weight is under
             MIN_COVER gets no figure at all.

The exchange rates are aligned and cleaned before use (`fx_panel`): US session D takes
Yahoo's first bar dated after D, because Yahoo's bar dated D is the rate at about
00:00 UTC on D, the previous US session's close (`align_fx`, third review N2);
currencies held at a fixed rate by their central bank use that rate, the Hong Kong
dollar is kept inside its official band, and bad prints on a hand-kept dated list are
replaced by the previous good bar (an unlisted large move is kept and reported, N3).
What was done is in the payload (`intl_fx_filter`), never silent.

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
WEIGHTS_METHOD = "curCd; USD/HKD lines by issuer country, offshore issuers by ISSUER_HOME (2026-12-07)"
                                 # a change re-reads every filing
MIN_LINES = 10                   # a filing with fewer stock lines than this, or under half the
                                 # previous filing's count, is a parse failure, never new weights


# The exchange rates added to tickers.txt for this module (12/7/26). technicals.INPUT_ONLY
# takes them: price inputs only, no technicals row, never in the 12-1 rank pool. The four
# that were already listed (EUR, TWD, CAD, DKK) keep their rows as before.
INPUT_FX = frozenset(c + "USD=X" for c in (
    "JPY", "GBP", "AUD", "CHF", "SEK", "NOK", "NZD", "SGD", "HKD", "ILS", "CNY", "INR", "KRW",
    "IDR", "MYR", "THB", "BRL", "MXN", "CLP", "COP", "ZAR", "SAR", "AED", "TRY", "PLN"))
# Listed before this module and reused by it.
EARLIER_FX = frozenset(c + "USD=X" for c in ("EUR", "TWD", "CAD", "DKK"))

# ---------------------------------------------------------------------------
# cleaning the exchange rates (12/7/26 review, 2b)
# ---------------------------------------------------------------------------
# Currencies fixed to the dollar by their central bank: the stated rate is used on every
# session instead of Yahoo's series (SARUSD=X sat at 0.2745-0.2758 from mid-June 2026,
# 3% off the peg, with one-day spikes of about 4% on 2026-07-08 and 2026-08-06; a fixed
# rate cannot move, so any move in the series is bad data). USD per unit = 1 / (units
# per dollar). Sources: each central bank's published peg, checked 2026-12-07.
HARD_PEGS = {
    "SAR": 1 / 3.75,     # Saudi Central Bank (SAMA): 3.75 riyals per dollar since 1986
    "AED": 1 / 3.6725,   # Central Bank of the UAE: 3.6725 dirhams per dollar since 1997
    "QAR": 1 / 3.64,     # Qatar Central Bank: 3.64 riyals per dollar since 2001
    "BHD": 1 / 0.376,    # Central Bank of Bahrain: 0.376 dinars per dollar since 2001
    "OMR": 1 / 0.3845,   # Central Bank of Oman: 0.3845 rials per dollar since 1986
}
# Currencies the central bank keeps inside a stated band: the series is used, but a close
# outside the band is bad data, replaced by the previous close.
# Hong Kong Monetary Authority, Linked Exchange Rate System: 7.75-7.85 HK dollars per
# US dollar since 2005 (convertibility undertakings on both sides).
PEG_BANDS = {"HKD": (1 / 7.85, 1 / 7.75)}
# Bad prints, by hand, by Yahoo BAR date (the stored row's date, not the session it is
# used for): each takes the previous good bar's value. A hand-kept, dated list and not
# an automatic rule (12/7/26 third review, N3): a rule that replaces a large move which
# half-reverses can erase a real crisis day (the real fell a genuine 7.7% on its
# 2026-10-27 bar, the Brazilian runoff), and nothing in the price data alone tells a
# real move from a bad print reliably. A move beyond FX_JUMP_LIMIT that is NOT listed is
# kept and reported (`fx_panel` report "unlisted_jumps"; health.py warns on it), so a
# person decides: list it here with the evidence, or leave it.
KNOWN_BAD_FX = frozenset({
    # the rand: 15% and 22% spikes, each back the next bar
    ("ZARUSD=X", "2025-01-15"),
    ("ZARUSD=X", "2025-01-17"),
})
FX_JUMP_LIMIT = 0.08             # an unlisted one-session move this large is reported for review
JUMP_SESSIONS = 252              # ...when inside the longest window (older ones change no figure)
# Yahoo's daily exchange-rate bars are dated one session late against a US session
# (12/7/26 third review, N2; correlation evidence for all 29 pairs in the commit): the
# FINAL close of the bar dated D is the rate at about 00:00 UTC on D, i.e. the previous
# US session's close plus a few hours. The current day's partial bar (fetched during D)
# has the live rate as its close and the 00:00 UTC rate as its open. So US session D
# pairs with the first bar dated AFTER D (`align_fx`), read at its OPEN whether the bar
# is final or still forming (12/7/26 fourth review, D2: the open is the same 00:00 UTC
# rate either way, so nothing is restated when the bar turns final, and the final
# CLOSES of COP, IDR, ILS, MYR and CLP carry bad prints the opens do not). Rows are
# STORED as Yahoo dates them; the shift happens here, at the point of use.
FX_NEXT_MAX_DAYS = 6             # the next bar must be within this many calendar days of the
                                 # session (a long weekend is 4); a longer gap is a hole in the
                                 # series, left missing rather than bridged


def _us_close_utc_hour(day):
    """The UTC hour of the 16:00 New York close on `day` (20 in daylight time, else 21).
    US daylight time: second Sunday of March to first Sunday of November."""
    y = day.year
    mar = dt.date(y, 3, 8 + (6 - dt.date(y, 3, 8).weekday()) % 7)
    nov = dt.date(y, 11, 1 + (6 - dt.date(y, 11, 1).weekday()) % 7)
    return 20 if mar <= day < nov else 21


def load_fx_bars(conn):
    """The stored exchange-rate bars through a pricedb connection: {symbol: [(date, open,
    close, updated_at)]} ascending, for every XXXUSD=X row with a close."""
    out = {}
    for t, d, o, c, u in conn.execute(
            "SELECT ticker, date, open, COALESCE(adj_close, close), updated_at FROM daily_prices "
            "WHERE ticker LIKE '%USD=X' AND close IS NOT NULL ORDER BY ticker, date"):
        out.setdefault(t, []).append((d, o, c, u))
    return out


def align_fx(sym, bars, dates):
    """One symbol's stored bars -> (values on the session axis `dates`, note).

    A bar is (b = its date as Yahoo dates it, open, close, u = when it was fetched, UTC);
    f = u's date (b when u is empty: an old row of unknown fetch time counts as fetched
    on its own date). D = the US session's date. "After the close" = fetched on D at or
    after _us_close_utc_hour(D). Decision table (12/7/26 fourth review, D2 + D15):

      bar date  fetched       session         value used for D                    basis
      --------  ------------  --------------  ----------------------------------  -----------------
      b > D     f > D         any             OPEN of the earliest such bar        next_bar_open
                                              within FX_NEXT_MAX_DAYS (its close   (next_bar_close)
                                              when the open is missing or <= 0)
      b > D     f <= D        any             never a next bar: Yahoo dated the    -
                (dated ahead)                 live bar of day f a day early, so
                                              its open is the rate BEFORE D's
                                              close (tonight's MXN/ILS/CLP 12-08)
      b >= D    f = D, after  last, no next   CLOSE of the latest-fetched such     quote_after_close
                the close     bar             bar (a live rate after the close;    (+ dated_ahead)
                                              provisional: replaced next day)
      none of the above       last            the previous session's value (a      before_close
                                              zero move, and the note says so)
      none of the above       not last        None (a hole, never bridged)         -

    A bar priced at zero or below is skipped and counted (N8); a bar on KNOWN_BAD_FX takes
    the previous good bar's value.
    note = {"last": {"basis", "bar", "fetched"[, "dated_ahead"]}, "nonpositive": n,
    "known_bad": [sessions], "dated_ahead": [bar dates after the last session that were
    fetched before their own date]}."""
    import bisect
    good = []
    nonpos = 0
    prev_val = None
    for d, o, c, u in bars:
        if c is None or c <= 0:
            nonpos += 1
            continue
        if o is not None and o <= 0:
            o = None
        f = (u or "")[:10] or d
        if (sym, d) in KNOWN_BAD_FX:
            if prev_val is not None:
                good.append((d, None, prev_val, u, True, f))
            continue
        good.append((d, o, c, u, False, f))
        prev_val = c
    ds = [g[0] for g in good]
    out = [None] * len(dates)
    last_note = None
    bad_sessions = []
    n = len(dates)
    for i, day in enumerate(dates):
        j = bisect.bisect_right(ds, day)
        while j < len(good) and good[j][5] <= day:      # dated ahead: not a next bar
            j += 1
        D = dt.date.fromisoformat(day)
        if j < len(good) and (dt.date.fromisoformat(good[j][0]) - D).days <= FX_NEXT_MAX_DAYS:
            d, o, c, u, kb, _ = good[j]
            out[i] = o if o is not None else c
            if kb:
                bad_sessions.append(day)
            if i == n - 1:
                last_note = {"basis": "next_bar_open" if o is not None else "next_bar_close",
                             "bar": d, "fetched": u}
            continue
        if i != n - 1:
            continue
        hr = _us_close_utc_hour(D)
        q = [g for g in good if g[0] >= day and g[5] == day and not g[4] and (g[3] or "")[11:13].isdigit()
             and int(g[3][11:13]) >= hr]
        if q:
            d, o, c, u, kb, _ = max(q, key=lambda g: (g[3], g[0]))
            out[i] = c
            last_note = {"basis": "quote_after_close", "bar": d, "fetched": u}
            if d != day:
                last_note["dated_ahead"] = True
            continue
        k = bisect.bisect_right(ds, day) - 1
        out[i] = next((v for v in reversed(out[:i]) if v is not None), None)
        last_note = {"basis": "before_close", "bar": good[k][0] if k >= 0 else None,
                     "fetched": good[k][3] if k >= 0 else None}
    last_day = dates[-1] if dates else ""
    ahead = [g[0] for g in good if g[5] < g[0] and g[0] > last_day]
    return out, {"last": last_note, "nonpositive": nonpos, "known_bad": bad_sessions, "dated_ahead": ahead}


def fx_symbol(ccy):
    """Yahoo's USD-per-unit quote for a currency; None for the dollar itself."""
    return None if ccy == "USD" else ccy + "USD=X"


# Every currency that has a usable series (listed, or held at a fixed rate): the
# refresh's coverage rule counts against this.
COVERED_CCY = frozenset({"USD"} | {s[:3] for s in INPUT_FX | EARLIER_FX} | set(HARD_PEGS))


def clean_fx(arr, band=None):
    """One USD-per-unit series on the session axis -> (cleaned copy, [rejected indexes]).
    A close outside `band` (lo, hi), or at zero or below, is replaced by the last good
    close (None when there is none yet). None entries stay None. Large moves are NOT
    replaced here (N3): see KNOWN_BAD_FX and `jumps`."""
    out, bad = list(arr), []
    good = None
    for i, v in enumerate(arr):
        if v is None:
            continue
        if v <= 0 or (band is not None and not (band[0] <= v <= band[1])):
            out[i] = good
            bad.append(i)
        else:
            good = v
    return out, bad


def jumps(arr, limit=FX_JUMP_LIMIT):
    """[(index, move)] for every one-session move beyond `limit` between consecutive
    non-missing values: reported for a person to review, never replaced."""
    out, prev = [], None
    for i, v in enumerate(arr):
        if v is None:
            continue
        if prev is not None and prev > 0 and abs(v / prev - 1.0) > limit:
            out.append((i, v / prev - 1.0))
        prev = v
    return out


def fx_panel(series, dates, bars=None):
    """regime's panel -> (a copy of `series` with every exchange rate aligned and
    cleaned, report). The fund series are untouched.

    `bars` ({symbol: stored bars}, load_fx_bars) re-aligns every exchange rate to the US
    session it reflects (align_fx, N2). Without it (unit tests on constructed series) the
    panel's values are taken as already aligned. Fixed-rate currencies then get their
    stated rate on every session (also when Yahoo has no series for them); the rest go
    through clean_fx (band, non-positive). The report says what was done:
    {"alignment", "limit", "fixed", "band", "rejected": {symbol: [sessions]}, "n_rejected",
    "known_bad": {symbol: [sessions]}, "unlisted_jumps": {symbol: [[session, move]]},
    "nonpositive": {symbol: n}, "last_session": {"date", "before_close": [symbols],
    "basis": {symbol: {...}}}, "dated_ahead": {symbol: [bar dates]} (only when any)}."""
    out = dict(series)
    rej, known, unl, nonpos, last, ahead = {}, {}, {}, {}, {}, {}
    syms = set(s for s in series if s.endswith("USD=X"))
    if bars is not None:
        syms |= set(bars)
    for sym in sorted(syms):
        ccy = sym[:3]
        if ccy in HARD_PEGS:
            continue
        arr = series.get(sym)
        if bars is not None and sym in bars:
            arr, note = align_fx(sym, bars[sym], dates)
            if note["known_bad"]:
                known[sym] = note["known_bad"]
            if note["nonpositive"]:
                nonpos[sym] = note["nonpositive"]
            if note["last"]:
                last[sym] = note["last"]
            if note["dated_ahead"]:
                ahead[sym] = note["dated_ahead"]
        if arr is None:
            continue
        clean, bad = clean_fx(arr, PEG_BANDS.get(ccy))
        out[sym] = clean
        if bad:
            rej[sym] = [dates[i] for i in bad]
        lo = max(0, len(dates) - JUMP_SESSIONS - 1)
        jj = [(lo + i, m) for i, m in jumps(clean[lo:])]
        if jj:
            unl[sym] = [[dates[i], round(m, 6)] for i, m in jj]
    for ccy, rate in HARD_PEGS.items():
        out[fx_symbol(ccy)] = [rate] * len(dates)
    report = {"alignment": ("US session D uses the open of the first exchange-rate bar dated after D and "
                            "fetched after D (Yahoo's bar D opens at the rate at about 00:00 UTC on D)")
              if bars is not None else "as given",
              "limit": FX_JUMP_LIMIT,
              "fixed": {c: round(r, 8) for c, r in sorted(HARD_PEGS.items())},
              "band": {c: [round(lo, 8), round(hi, 8)] for c, (lo, hi) in sorted(PEG_BANDS.items())},
              "rejected": rej, "n_rejected": sum(len(v) for v in rej.values()),
              "known_bad": known, "unlisted_jumps": unl, "nonpositive": nonpos}
    if ahead:
        report["dated_ahead"] = ahead      # D15: rows Yahoo dated after the day they were fetched

    if dates and last:
        report["last_session"] = {"date": dates[-1],
                                  "before_close": sorted(s for s, v in last.items() if v["basis"] == "before_close"),
                                  "basis": last}
    return out, report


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


def fx_rows(series, entries, rnd, weights_doc=None, today=None, windows=WINDOWS, report=None):
    """The per-row currency split for one ladder, as {ticker: {...}}.

    A row with a figure: {"method": "single"|"basket", "ccy": {ccy: weight} (top
    currencies, the rest folded into "other"), "covered": share, "asof": filing period
    (basket only), "fx": {"21": r, ...}, "loc": {"21": r, ...}}. A row without one:
    {"method": None, "why": "<plain reason>"}. Optional notes on a row with a figure:
    "fx_last" (a currency carried from the previous session), "fx_prov" (the last
    session's rate is a quote taken after the US close, replaced by the next day's rate),
    "fx_note" (an unreviewed currency move over FX_JUMP_LIMIT inside the window).
    `series` is fx_panel's output on the SPY-session axis: the fund closes as of each
    session (build_panel's alignment), the exchange rates aligned by align_fx to the
    session they reflect, so the two legs of every window start and end on the same
    sessions."""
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
            if age is not None and age < 0:
                # A filing that ends after the panel's last session did not exist then:
                # never use it for that panel (a rebuild of an old panel gets no figure).
                out[t] = {"method": None, "why": "the currency weights on file are dated after this "
                          "session (filing period " + str(f.get("period")) + ")"}
                continue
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
        # N2: the last session's exchange rate when no bar after its close exists yet.
        ls = (report or {}).get("last_session") or {}
        late = [cc for cc in sorted(w) if cc != "USD" and fx_symbol(cc) in (ls.get("before_close") or [])]
        if late:
            rec["fx_last"] = ("the %s rate for %s is the previous session's (no rate taken after that "
                              "session's close yet)" % ("/".join(late), ls.get("date")))
        # D12/D15: a rate quoted after the close is provisional; tomorrow's bar replaces it.
        prov = [cc for cc in sorted(w) if cc != "USD" and ((ls.get("basis") or {}).get(fx_symbol(cc)) or {})
                .get("basis") == "quote_after_close"]
        if prov:
            rec["fx_prov"] = ("%s for %s is a quote taken after the US close; it is replaced by the next "
                              "day's rate, so the figure can move slightly"
                              % ("the " + "/".join(prov) + " rate" if len(prov) <= 3 else "each currency rate",
                                 ls.get("date")))
        # D13: an unlisted move over the limit stays in the figure; the row names it.
        uj = (report or {}).get("unlisted_jumps") or {}
        jn = ["%s %+.1f%% on %s" % (cc, 100 * m, sd) for cc in sorted(w) if cc != "USD"
              for sd, m in uj.get(fx_symbol(cc)) or []]
        if jn:
            rec["fx_note"] = ("unreviewed currency move over %d%% in the figure: %s"
                              % (round(FX_JUMP_LIMIT * 100), "; ".join(jn)))
        # N5: a newer filing the refresh refused: the row says so (the board shows it).
        if t in BASKET_FUNDS:
            rf_ = (funds.get(t) or {}).get("refused")
            if rf_:
                rec["weights_note"] = ("weights from the %s filing; the newer filing (period %s) was not "
                                       "accepted: %s" % (rec.get("asof"), rf_.get("period"), rf_.get("why")))
        out[t] = rec
    return out


# ---------------------------------------------------------------------------
# weights refresh (EDGAR N-PORT), reusing rotation_members' parser and URLs
# ---------------------------------------------------------------------------
# Which currency a stock line counts in (`line_ccy`, 12/7/26 review 1a/2a), in order:
#   1. its own currency code, unless that is USD, or HKD of a company in China;
#   2. a fund whose index holds only one economy's companies (FUND_HOME): that currency
#      for every USD or HKD line;
#   3. an issuer incorporated in an offshore jurisdiction (OFFSHORE): the hand-kept
#      ISSUER_HOME list by issuer name, else the line's own currency;
#   4. the issuer country (N-PORT invCountry, ISO 3166) through COUNTRY_CCY: a receipt of
#      a Brazilian bank is priced in dollars but moves with the real. China (CN) maps to
#      the renminbi for HKD lines too: the Hong Kong dollar is held to the US dollar, so
#      counting a mainland company's Hong Kong shares in it would take out almost
#      nothing. The renminbi series is the onshore rate (CNYUSD=X).
#   5. otherwise the line's own currency (a US company held by a foreign fund stays in
#      dollars: Southern Copper, incorporated in the US with its mines in Peru and Mexico,
#      reports and sells in dollars, so it stays USD; a Hong Kong company stays HKD).
# Country of incorporation is all N-PORT gives (it has no country-of-risk field), which
# is why offshore holding companies need the list.
COUNTRY_CCY = {
    "BR": "BRL", "MX": "MXN", "CL": "CLP", "CO": "COP", "PE": "PEN", "AR": "ARS",
    "CN": "CNY", "HK": "HKD", "TW": "TWD", "KR": "KRW", "IN": "INR", "ID": "IDR", "TH": "THB",
    "MY": "MYR", "PH": "PHP", "SG": "SGD", "ZA": "ZAR", "SA": "SAR", "AE": "AED", "QA": "QAR",
    "KW": "KWD", "TR": "TRY", "PL": "PLN", "HU": "HUF", "CZ": "CZK", "EG": "EGP", "IL": "ILS",
    "JP": "JPY", "GB": "GBP", "CH": "CHF", "AU": "AUD", "NZ": "NZD", "CA": "CAD", "SE": "SEK",
    "DK": "DKK", "NO": "NOK",
    # the 20 euro-area members (Luxembourg is under OFFSHORE: its dollar lines are holding
    # companies of businesses elsewhere)
    "DE": "EUR", "FR": "EUR", "NL": "EUR", "IT": "EUR", "ES": "EUR", "BE": "EUR", "FI": "EUR",
    "IE": "EUR", "AT": "EUR", "PT": "EUR", "GR": "EUR", "CY": "EUR", "EE": "EUR", "HR": "EUR",
    "LT": "EUR", "LV": "EUR", "MT": "EUR", "SI": "EUR", "SK": "EUR",
}
# Jurisdictions where holding companies incorporate for reasons unrelated to where the
# business is: the country code says nothing about the currency.
OFFSHORE = frozenset(["KY", "BM", "VG", "LU", "JE", "GG", "IM", "BS", "PA", "MH", "CW", "MU", "GI", "LR"])
# Funds whose index holds only one economy's companies.
FUND_HOME = {"MCHI": "CNY"}   # MSCI China: every holding is a company MSCI classes as Chinese
# Offshore-incorporated issuers -> the currency of the economy they operate in, by the
# start of the issuer name in the filing (upper case). Built 2026-12-07 from the 13
# funds' latest N-PORT filings (SEC EDGAR): every offshore line priced in USD or HKD at
# a 1% weight or more in any of them, plus Ternium (named in the review; in none of the
# 12/7 filings).
# Where each operates: the company's own annual report (20-F / annual report segments).
# A currency with no series here (PEN) is spread over the rest like any uncovered one.
ISSUER_HOME = (
    ("NU HOLDINGS", "BRL"),        # Cayman; digital bank, most customers in Brazil
    ("CREDICORP", "PEN"),          # Bermuda; Peru's largest bank holding company
    ("TERNIUM", "MXN"),            # Luxembourg; steel, Mexico its largest market
    ("MILLICOM", "USD"),           # Luxembourg; mobile operator in Central and South America with
                                   # no single home currency, its largest market Guatemala keeps
                                   # the quetzal close to the dollar: left in dollars
    ("SEA LIMITED", "SGD"),        # Cayman; Singapore headquarters, Southeast Asia
    ("SEA LTD", "SGD"),
    ("CK HUTCHISON", "HKD"),       # Cayman; a Hong Kong conglomerate: stays HKD
    ("TENCENT", "CNY"),            # Cayman; mainland China businesses, Hong Kong listings
    ("ALIBABA", "CNY"),            #   (China-fund lines at a 1% weight or more)
    ("MEITUAN", "CNY"),
    ("XIAOMI", "CNY"),
    ("JD.COM", "CNY"),
    ("NETEASE", "CNY"),
    ("TRIP.COM", "CNY"),
    ("PDD HOLDINGS", "CNY"),
)


def issuer_home(name):
    """ISSUER_HOME's currency for an issuer name, or None."""
    n = (name or "").strip().upper()
    for prefix, ccy in ISSUER_HOME:
        if n.startswith(prefix):
            return ccy
    return None


def line_ccy(ccy, country, name, fund=None):
    """The currency one stock line counts in (the rule above)."""
    c = (ccy or "").upper()
    k = (country or "").upper()
    if c not in ("USD", "HKD"):
        return c or None
    if fund in FUND_HOME:
        return FUND_HOME[fund]
    if k in OFFSHORE:
        return issuer_home(name) or c
    if c == "HKD":
        return "CNY" if k == "CN" else c
    return COUNTRY_CCY.get(k, "USD")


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


def ccy_weights(doc, countries=None, fund=None):
    """A parsed N-PORT (rotation_members.parse_nport, keep=None) -> {ccy: share of the
    stock lines}. Each line counts in `line_ccy`'s currency, its issuer country taken from
    `countries` ({isin: country}). A line with no currency code is left out of the
    denominator."""
    agg = {}
    countries = countries or {}
    for x in doc.get("lines") or []:
        c = line_ccy(x.get("ccy"), countries.get(x.get("isin") or ""), x.get("name"), fund)
        if c and x.get("w"):
            agg[c] = agg.get(c, 0.0) + x["w"]
    tot = sum(agg.values())
    return {c: round(w / tot, 6) for c, w in sorted(agg.items(), key=lambda kv: -kv[1])} if tot > 0 else {}


def refresh(path=WEIGHTS_PATH, tickers=BASKET_FUNDS, today=None, get=None, log=print, force=False,
            accept=()):
    """Bring the weights file up to date. A newer filing that fails a check keeps the old
    weights and records `refused` {"acc", "period", "why", "since"} on the fund, which the
    board shows beside the Local figures (fx_rows weights_note) until it clears. `accept`
    (tickers; `--accept TICKER`) is the operator's way through for a fund that really
    changed: for those, the newer filing is listed now (not weekly) and the line-count
    check against the previous filing (under half) is skipped; the absolute floor
    (MIN_LINES) and the coverage rule still apply."""
    accept = set(accept or ())
    import rotation_members as RM          # lazy: rotation_members imports regime, which imports this
    import fetch_insiders
    get = get or fetch_insiders.get
    today = today or dt.date.today()
    doc = load_weights(path) or {}
    funds = doc.get("funds") or {}
    smap = None
    for t in tickers:
        f = funds.get(t) or {}
        if (not force and t not in accept and f.get("checked")
                and (today - dt.date.fromisoformat(f["checked"])).days <= STALE_DAYS):
            continue
        lst = nd = None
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
                f.pop("error_last", None)
                f.pop("error_at", None)
                funds[t] = f
                continue
            blob = get(RM.NPORT_DOC_URL.format(cik=lst["cik"], acc=lst["acc"].replace("-", "")))
            nd = RM.parse_nport(blob, keep=None)
            if nd["series"] and nd["series"] != sid:
                raise Refused("filing is for %s, not %s" % (nd["series"], sid))
            n_lines = len(nd.get("lines") or [])
            floor = MIN_LINES if t in accept else max(MIN_LINES, (f.get("n_sec") or 0) // 2)
            if n_lines < floor:
                raise Refused("filing parsed to %d stock lines (previous filing %s); weights kept"
                                 % (n_lines, f.get("n_sec")))
            cw = ccy_weights(nd, line_countries(blob), fund=t)
            cover = sum(w for c, w in cw.items() if c in COVERED_CCY)
            if not cw or cover < MIN_COVER:
                raise Refused("currencies with a price series cover %.0f%% of the filing, under %d%%; "
                                 "weights kept" % (cover * 100, MIN_COVER * 100))
            funds[t] = {"fund": nd["fund"], "series": sid, "acc": lst["acc"], "filed": lst["filed"],
                        "period": nd["period"], "checked": today.isoformat(), "n_sec": nd["n_sec"],
                        "method": WEIGHTS_METHOD, "weights": cw}
            log("  %s: %s, period %s, %d securities, %s" % (t, nd["fund"], nd["period"], nd["n_sec"],
                ", ".join("%s %.1f%%" % (c, w * 100) for c, w in list(funds[t]["weights"].items())[:6])))
        except Exception as ex:
            # Keep the last good entry untouched (its expiry still applies) and record the
            # error; `checked` is NOT stamped, so the next run tries again.
            f = dict(f)
            f["error_last"] = "%s: %s" % (type(ex).__name__, str(ex)[:160])
            f["error_at"] = today.isoformat()
            if isinstance(ex, Refused) and lst:
                old_r = f.get("refused") or {}
                f["refused"] = {"acc": lst["acc"], "period": (nd or {}).get("period"), "why": str(ex)[:160],
                                "since": old_r.get("since") if old_r.get("acc") == lst["acc"] else today.isoformat()}
            funds[t] = f
            log("[warn] %s: %s" % (t, f["error_last"]))
    out = {"what": "Currency weights of the multi-country funds on the Technicals international ladders: "
                   "the share of each fund's stock holdings denominated in each currency, from the fund's "
                   "latest SEC N-PORT filing (security lines' currency code; a line priced in US or "
                   "Hong Kong dollars counts in the currency of the economy the company sits in, "
                   "intl_fx.line_ccy). Used by intl_fx.py for the "
                   "currency-adjusted (local) returns; a filing whose period ended more than "
                   + str(WEIGHTS_MAX_AGE) + " days ago is not used.",
           "source": "SEC EDGAR NPORT-P primary_doc.xml, latest filing per fund series",
           "generated_at": today.isoformat(), "funds": {t: funds[t] for t in sorted(funds)}}
    write_atomic(path, out)
    return out


class Refused(ValueError):
    """A newer filing that was read but failed a check: the old weights stand."""


def write_atomic(path, doc):
    """json -> a temp file beside `path`, then os.replace: a killed step leaves the old
    file or the new one, never half of one. The temp name ends in `.tmp`, which
    .gitignore ignores under data/ (N6: the workflow runs `git add -A data/`)."""
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=1, sort_keys=False)
        fh.write("\n")
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--refresh", action="store_true", help="bring data/intl_fx_weights.json up to date from EDGAR")
    ap.add_argument("--force", action="store_true", help="list every fund's filings now, not weekly")
    ap.add_argument("--accept", action="append", default=[], metavar="TICKER",
                    help="accept a fund whose newer filing was refused for its line count (the fund "
                         "really changed); repeatable; implies listing that fund now")
    ap.add_argument("--out", default=WEIGHTS_PATH)
    a = ap.parse_args(argv)
    if a.refresh:
        refresh(a.out, force=a.force, accept=[t.upper() for t in a.accept])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
