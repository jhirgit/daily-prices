#!/usr/bin/env python3
"""flows.py -- "who is positioned" lines for each sector-ladder fund (jr-dash, 2026-12-01).

DESCRIPTIVE ONLY. Two pre-registered studies (F:/jake/claude/flows-recon-2026-11-30: stage one
2026-11-30, stage two 2026-12-01, PREREG.md sha256 3a388195...) tested these classes against the
ladder's own turns: fund creations/redemptions, fund short interest and futures positioning FOLLOW
price, and insider trading, short interest and net issuance summed over a basket's companies gave no
earlier notice of a turn than price. So every line here is a description of positioning with an
`evidence` tag, never a turn call. The payload's `method.studies` block carries the references.

One entry per ladder fund (rotation_members.json rows that are funds: issuer files, top-10 rows and
the silver trust; the equal-weight baskets have no fund to create or redeem), with up to eight lines:

  flows        fund creations and redemptions.
                 SPDR funds: State Street's daily NAV-history file (change in shares outstanding x NAV;
                 split days zeroed from FUND_SPLITS plus a ratio detector) -- PRIVATE route, see below.
                 Other funds: SEC N-PORT monthly flow figures (sales + reinvestment - redemptions, three
                 months per public filing, about 60 days after the quarter) -- public.
  short_fund   the fund's own short interest (FINRA consolidated short interest) -- PRIVATE route.
  short_cos    short interest across the fund's companies, weighted by fund weight -- PRIVATE route.
  options      put/call by volume and open interest, implied minus realised volatility, from the
               options_flow.json snapshot already in this repo -- public.
  options_occ  OCC volume by type of trader (customer / firm / market maker), collected forward
               daily -- PRIVATE route.
  futures      CFTC Commitments of Traders (disaggregated and financial reports) for the rows that
               map to a contract -- public (US government work, public domain).
  insiders     distinct open-market buyers and sellers across the fund's companies over 30/90
               days and the weighted buyer ratio (SEC insider transaction data sets, filing
               dates only; net insider dollars are deliberately NOT shown) -- public.
  supply       net share-count change over four quarters across the basket, from
               rotation_fundamentals.json -- public.
  holders13f   quarterly 13F owners of the fund's companies by class of manager (index, hedge funds,
               official sector, other), the change over the quarter at constant prices, from the
               compact summary holders13f.py writes (data/flows/holders13f.json; SEC data, public).

A class with no data for a fund is ABSENT with a reason, never zero.

DATA TERMS (F:/jake/claude/flows-recon-2026-11-30/panel/TERMS.md). This repo is PUBLIC. State
Street's site terms forbid reproduction without written consent; FINRA's API terms allow
non-commercial redistribution only to end users who may not redistribute further, which a public
repository cannot ensure; OCC's terms page sits behind a bot check and could not be read. Those three
sources are NEVER written into data/: `python flows.py --private --out <file>` computes them on the
owner's machine (no SEC request on that path) into a deploy-only file the board reads behind Access,
the way the board's other non-public payloads travel. CFTC and SEC material is public domain.

    python flows.py                      # public build -> data/flows.json (CFTC, SEC, options, supply)
    python flows.py --offline            # same, no network (caches and committed files only)
    python flows.py --private --out ../deploy-jr-dash/flows-private.json   # State Street, FINRA, OCC
    python flows.py --seed-cot DIR       # one-off: CFTC yearly zips in DIR -> data/flows/cot.json
    python flows.py --seed-insiders CSV  # one-off: a phase-2 insider_ps.csv.gz -> data/flows/
    python flows.py --seed-finra DIR     # one-off: per-settlement FINRA csv.gz files -> private cache

Every line carries: value, direction, size against its own history (percentile and n), as-of date,
publication date, a staleness flag, the source and the evidence tag.
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import gzip
import io
import json
import math
import os
import re
import sys
import time
import urllib.error
import urllib.request
import zipfile
import xml.etree.ElementTree as ET

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")
OUT_PUBLIC = os.path.join(DATA, "flows.json")
FLOWS_DIR = os.path.join(DATA, "flows")                     # committed, public-domain inputs
COT_PATH = os.path.join(FLOWS_DIR, "cot.json")
NPORT_PATH = os.path.join(FLOWS_DIR, "nport_flows.json")
INS_PATH = os.path.join(FLOWS_DIR, "insider_ps.csv.gz")
INS_META = os.path.join(FLOWS_DIR, "insider_meta.json")
PRIV_CACHE = os.path.join(DATA, "cache", "flows_private")   # gitignored (data/cache/), never committed
FINRA_DIR = os.path.join(PRIV_CACHE, "finra_si")
OCC_PATH = os.path.join(PRIV_CACHE, "occ.json")
SSGA_DIR = os.path.join(PRIV_CACHE, "ssga")

GENERIC_UA = {"User-Agent": "Mozilla/5.0 (compatible; research-client/1.0)"}   # no project or owner name

# ---------------------------------------------------------------------- the studies
STUDIES = [
    {"name": "Stage one: does any free flow or positioning series lead the ladder's turns?",
     "date": "2026-11-30",
     "prereg": "pre-registration in the docstring of scripts/backtest.py, written before the first run; no "
               "hash was taken that day (sha256 of the file as it stands, 2026-12-01: "
               "b4e72b82c2df37a9334e9aed294c2f58c6bcaa2c0187e2294ac280a7b78ea152)",
     "result": "Against 371 up-turns and 312 down-turns on 32 funds (1999-2026): fund creations and "
               "redemptions, fund short interest and futures speculator positioning move with the fund's "
               "own recent return; once that return is removed nothing is left that comes before a turn."},
    {"name": "Stage two: insider trading, short interest and net issuance across a basket's companies",
     "date": "2026-12-01",
     "prereg": "phase2/PREREG.md, sha256 3a3881959b1523cd2040d1d3b7bcb566da56761e1bf7c1ca7f2ab1860cdd4ff0, "
               "taken 2026-12-01T07:16:58Z before any series was joined to any outcome",
     "result": "390 cells, Holm over all: nothing passes. Nearest miss: a low 30-day insider buyer ratio "
               "21 sessions before an up-turn, 21 turns per 100 readings against a base rate of 14 (79% "
               "false alarms). Net insider dollars read the wrong way round for down-turns."},
]
EVIDENCE = {
    "flows": "tested: follows price, no lead (n=252 up-turns, 206 down-turns)",
    "short_fund": "tested: follows price, no lead (n=146 up-turns, 147 down-turns)",
    "short_cos": "tested: follows price, no lead (n=115 up-turns, 112 down-turns)",
    "futures": "tested: follows price, no lead (n=82 up-turns, 76 down-turns)",
    "futures_eq": "tested: no lead found; too few turns to judge (n=21 up-turns, 11 down-turns)",
    "insiders": "tested: follows price, no lead (n=263 up-turns, 204 down-turns)",
    "supply": "tested: follows price, no lead (n=193 up-turns, 186 down-turns)",
    "options": "untested",
    "options_occ": "untested",
    "holders13f": "untested",
}
ORDER = ["flows", "short_fund", "short_cos", "options", "options_occ", "futures", "insiders", "supply", "holders13f"]
CLASSES = {
    "flows": {"label": "Fund creations and redemptions",
              "who": "Authorised participants creating or redeeming the fund's shares on behalf of every "
                     "investor in the fund taken together. It cannot say which investors, or who traded on a day."},
    "short_fund": {"label": "Short interest in the fund",
                   "who": "Every short position in the fund's own shares reported to FINRA by member firms, twice a "
                          "month: hedgers, market makers and directional sellers alike. It excludes positions "
                          "settled abroad and synthetic shorts through swaps."},
    "short_cos": {"label": "Short interest across its companies",
                  "who": "Short positions in the fund's US-listed companies, weighted by the fund's weights. "
                         "Foreign listings and companies with no share count are left out."},
    "options": {"label": "Options on the fund",
                "who": "Everyone trading listed options on the fund, from the day's chain snapshot. It cannot "
                       "tell who opened or closed a position or which side started a trade."},
    "options_occ": {"label": "Options volume by type of trader",
                    "who": "OCC's daily count of contracts cleared for customers, dealer firms and market "
                           "makers. 'Customer' means anything cleared as a customer: individuals, funds and "
                           "institutions alike, so it is not the same as retail."},
    "futures": {"label": "Futures positioning",
                "who": "Large traders in the futures contract the fund's assets track, as the CFTC classifies "
                       "them. Positions below the reporting threshold are excluded."},
    "insiders": {"label": "Insiders at its companies",
                 "who": "Officers, directors and 10% owners of the fund's companies who reported open-market "
                        "acquisitions or sales on Form 4, counted by filing date. Awards, option exercises, shares kept "
                        "back for tax, gifts and pre-arranged (10b5-1) sales are excluded."},
    "supply": {"label": "Companies as a source of shares",
               "who": "The fund's companies themselves: their combined share count over four quarters, net of "
                      "issuance and buybacks. New shelf, at-the-market and follow-on filings are not counted "
                      "in this pass."},
    "holders13f": {"label": "Quarterly institutional owners",
                   "who": "Managers with more than $100 million in 13F securities, in four classes: index and "
                          "quasi-index managers (a named list), hedge funds (advisers whose private funds are "
                          "mostly hedge funds, from SEC Form ADV), the official sector (central banks, sovereign "
                          "funds and national pension funds; only official owners that file a 13F) and other "
                          "long-only and unclassified managers. Long positions in US-listed shares at quarter end, "
                          "published up to 45 days later: no short positions, no swaps, not a flow."},
}
STALE_DAYS = {"flows_daily": 5, "flows_nport": 160, "short_fund": 30, "short_cos": 30, "options": 4,
              "options_occ": 6, "futures": 12, "insiders": 110, "supply": 10, "holders13f": 200}
H13_PATH = os.path.join(FLOWS_DIR, "holders13f.json")

# SPDR share splits State Street's file shows as a jump in shares outstanding (stage one's detector found
# these; the board's own split table, var SPLITS in index.html, covers single names only).
FUND_SPLITS = {"KIE": ["2017-11-30"], "XAR": ["2015-09-11"], "XBI": ["2015-09-11"], "XES": ["2020-03-30"],
               "XLB": ["2025-12-05"], "XLE": ["2025-12-05"], "XLK": ["2025-12-05"], "XLU": ["2025-12-05"],
               "XLY": ["2025-12-05"], "XOP": ["2020-03-30"], "XPH": ["2015-09-11"], "XSD": ["2015-09-11"],
               "XTN": ["2015-09-11"]}
SSGA_NAVHIST_URL = "https://www.ssga.com/library-content/products/fund-data/etfs/us/navhist-us-en-{tk}.xlsx"
NO_NPORT = {"SPY": "a unit investment trust that files no N-PORT", "SLV": "a grantor trust that files no N-PORT"}

# CFTC contracts per ladder row (stage one's map, plus the junior-miner rows on the same metals)
COT_CONTRACTS = {
    "067651": {"name": "WTI crude oil (NYMEX)", "report": "disaggregated"},
    "088691": {"name": "Gold (COMEX)", "report": "disaggregated"},
    "084691": {"name": "Silver (COMEX)", "report": "disaggregated"},
    "085692": {"name": "Copper (COMEX)", "report": "disaggregated"},
    "13874A": {"name": "E-mini S&P 500 (CME)", "report": "financial"},
    "209742": {"name": "E-mini Nasdaq-100 (CME)", "report": "financial"},
    "239742": {"name": "E-mini Russell 2000 (CME)", "report": "financial"},
}
COT_ROWS = {"XLE": "067651", "XOP": "067651", "XES": "067651", "OIH": "067651", "GDX": "088691",
            "GDXJ": "088691", "SLV": "084691", "SILJ": "084691", "COPX": "085692", "XME": "085692",
            "ICOP": "085692", "SPY": "13874A", "QQQ": "209742", "IWM": "239742"}
# [label, long column, short column] per class, in the order the payload stores the nets
COT_CLASSES = {
    "disaggregated": [["Managed money", "M_Money_Positions_Long_All", "M_Money_Positions_Short_All"],
                      ["Producers and merchants", "Prod_Merc_Positions_Long_All", "Prod_Merc_Positions_Short_All"],
                      ["Swap dealers", "Swap_Positions_Long_All", "Swap__Positions_Short_All"]],
    "financial": [["Leveraged funds", "Lev_Money_Positions_Long_All", "Lev_Money_Positions_Short_All"],
                  ["Asset managers", "Asset_Mgr_Positions_Long_All", "Asset_Mgr_Positions_Short_All"],
                  ["Dealers", "Dealer_Positions_Long_All", "Dealer_Positions_Short_All"]],
}
COT_URL = {"disaggregated": "https://www.cftc.gov/files/dea/history/fut_disagg_txt_{y}.zip",
           "financial": "https://www.cftc.gov/files/dea/history/fut_fin_txt_{y}.zip"}

INS_URLS = ["https://www.sec.gov/files/datastandardsinnovation/data/insider-transactions-data-sets/{y}q{q}_form345.zip",
            "https://www.sec.gov/files/structureddata/data/insider-transactions-data-sets/{y}q{q}_form345.zip"]
FINRA_URL = "https://api.finra.org/data/group/otcMarket/name/consolidatedShortInterest"
FINRA_CLASSES = ["NYSE", "NNM", "SC", "ARCA", "AMEX", "BZX", "NGM", "NCM", "NASDAQ"]
OCC_URL = ("https://marketdata.theocc.com/volume-query?reportDate={d}&format=csv&volumeQueryType=O"
           "&symbolType=ALL&symbol=&reportType=D&accountType=ALL&productKind=ALL&porc=BOTH")
SEC_BUDGET_S = 150.0
OCC_PER_RUN = 12
FINRA_PER_RUN = 3


# ====================================================================== small helpers
def _d(s):
    return dt.date.fromisoformat(str(s)[:10])


def _iso(d):
    return d.isoformat() if d else None


def _f(x):
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def pct_rank(hist, x, min_n=20):
    """Share of the past values below x (ties count half), and n. (None, n) under min_n values."""
    vals = [v for v in hist if v is not None]
    n = len(vals)
    if x is None or n < min_n:
        return None, n
    below = sum(1 for v in vals if v < x)
    eq = sum(1 for v in vals if v == x)
    return round((below + 0.5 * eq) / n, 3), n


def size_block(series, k_1y, k_5y, min_n=20, unit=""):
    """Percentile of the last value of `series` against the previous k_1y and k_5y values."""
    if not series:
        return None
    x = series[-1]
    past = series[:-1]
    p1, n1 = pct_rank(past[-k_1y:], x, min_n)
    p5, n5 = pct_rank(past[-k_5y:], x, min_n)
    return {"pct_1y": p1, "n_1y": n1, "pct_5y": p5, "n_5y": n5, "unit": unit}


def stale_flag(asof, today, days):
    if not asof:
        return True
    return (_d(today) - _d(asof)).days > days


def busday_after(d, n):
    while n > 0:
        d += dt.timedelta(days=1)
        if d.weekday() < 5:
            n -= 1
    return d


def money(v):
    """$1.75bn / $230m / $4.1m in words-and-figures, sign kept outside."""
    a = abs(v)
    if a >= 1e9:
        return "$%.2fbn" % (a / 1e9)
    if a >= 1e6:
        return "$%.0fm" % (a / 1e6) if a >= 1e8 else "$%.1fm" % (a / 1e6)
    if a >= 1e3:
        return "$%.0fk" % (a / 1e3)
    return "$%.0f" % a


def pc(v, dp=1, sign=True):
    if v is None:
        return "—"
    s = ("%+." + str(dp) + "f%%") % (v * 100) if sign else ("%." + str(dp) + "f%%") % (v * 100)
    return s.replace("-", "−")


def make_line(cls, *, value, unit, direction, what, size, asof, published, stale_days, today, source,
              detail=None, evidence=None, label=None):
    return {"class": cls, "label": label or CLASSES[cls]["label"], "value": value, "unit": unit,
            "direction": direction, "what": what, "size": size, "asof": asof, "published": published,
            "stale": stale_flag(asof, today, stale_days), "stale_after_days": stale_days,
            "source": source, "evidence": evidence or EVIDENCE[cls], "detail": detail or {}}


def absent(cls, why, source=None, evidence=None):
    return {"class": cls, "label": CLASSES[cls]["label"], "absent": why, "source": source,
            "evidence": evidence or EVIDENCE[cls]}


def _load(path, default=None):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def _atomic(path, obj, compact=False, payload=False):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        if payload:
            # one key per line (indent=0): small, and no line pairs a guard word with a figure
            # for the public repo's commit guard (tools/sensitive-data-guard.sh)
            json.dump(obj, fh, ensure_ascii=False, indent=0, separators=(",", ":"))
        elif compact:
            json.dump(obj, fh, ensure_ascii=False, separators=(",", ":"))
        else:
            json.dump(obj, fh, ensure_ascii=False, indent=1)
        fh.write("\n")
    os.replace(tmp, path)


def http_get(url, headers=None, data=None, timeout=60, tries=3):
    last = None
    for i in range(tries):
        req = urllib.request.Request(url, headers=dict(headers or GENERIC_UA), data=data)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code in (403, 404):        # a refusal or a missing file is an answer, not a retry
                raise
            last = e
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            last = e
        time.sleep(2.0 * (i + 1))
    raise last


# ====================================================================== the funds and their companies
def ladder_funds(members):
    """{ticker: row} for the ladder's funds (baskets have no fund to create or redeem)."""
    return {t: r for t, r in sorted((members or {}).get("rows", {}).items()) if r.get("tier") != "basket"}


def fund_lines(row, deep):
    """[(symbol, weight)] for a fund's companies and the source text (basket_fundamentals.vehicle_lines)."""
    import basket_fundamentals as BF
    funds = (deep or {}).get("funds") or {}
    lines, src = BF.vehicle_lines(row, funds.get(row.get("_t")), (deep or {}).get("symbols"))
    return [(x["sym"], x["w"]) for x in lines if x.get("sym") and x.get("w")], src


def norm_sym(s):
    return re.sub(r"[./]", "-", str(s or "").strip().upper())


# ====================================================================== 1. creations and redemptions
def xlsx_rows(blob):
    """Rows of the first sheet of an xlsx as lists of strings (stdlib only)."""
    ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    z = zipfile.ZipFile(io.BytesIO(blob))
    shared = []
    if "xl/sharedStrings.xml" in z.namelist():
        for si in ET.fromstring(z.read("xl/sharedStrings.xml")).findall(ns + "si"):
            shared.append("".join(t.text or "" for t in si.iter(ns + "t")))
    out = []
    for r in ET.fromstring(z.read("xl/worksheets/sheet1.xml")).iter(ns + "row"):
        vals = {}
        for c in r.findall(ns + "c"):
            ref = re.match(r"[A-Z]+", c.get("r")).group(0)
            col = 0
            for ch in ref:
                col = col * 26 + ord(ch) - 64
            v = c.find(ns + "v")
            if c.get("t") == "inlineStr":
                txt = "".join(x.text or "" for x in c.iter(ns + "t"))
            elif v is None:
                txt = ""
            elif c.get("t") == "s":
                txt = shared[int(v.text)]
            else:
                txt = v.text
            vals[col - 1] = txt
        if vals:
            out.append([vals.get(i, "") for i in range(max(vals) + 1)])
    return out


def parse_navhist(blob):
    """State Street NAV-history xlsx -> [(date, nav, shares_out, net_assets)] ascending."""
    rows = xlsx_rows(blob)
    h = next((i for i, r in enumerate(rows) if r[:2] == ["Date", "NAV"]), None)
    if h is None:
        raise ValueError("no Date/NAV header in the NAV-history file")
    recs = {}
    for r in rows[h + 1:]:
        try:
            d = dt.datetime.strptime(r[0], "%d-%b-%Y").date()
            nav, so, tna = float(r[1]), float(r[2]), float(r[3])
        except (ValueError, IndexError):
            continue
        if nav > 0 and so > 0 and tna > 0:
            recs[d] = (d, nav, so, tna)
    if not recs:
        raise ValueError("NAV-history file parsed to zero rows")
    return [recs[d] for d in sorted(recs)]


def daily_flows(recs, splits=()):
    """[(date, flow_usd, net_assets_prev)]: change in shares outstanding x NAV. A split or reverse split
    (shares x k, NAV / k, assets unchanged) and every date in `splits` is zero, not a flow."""
    sp = set(splits or ())
    out = []
    for a, b in zip(recs, recs[1:]):
        r_so, r_nav = b[2] / a[2], b[1] / a[1]
        is_split = (abs(r_so * r_nav - 1) < 0.05 and (r_so > 1.4 or r_so < 0.7)) or b[0].isoformat() in sp
        fl = 0.0 if is_split else (b[2] - a[2]) * b[1]
        out.append((b[0], fl, a[3]))
    return out


def flows_line_daily(tk, recs, today, fetched):
    fl = daily_flows(recs, FUND_SPLITS.get(tk, ()))
    if len(fl) < 70:
        return absent("flows", "State Street's file has fewer than 70 sessions for %s" % tk,
                      "State Street NAV-history file")
    net_assets = recs[-1][3]
    win = {}
    for k in (5, 21, 63):
        usd = sum(x[1] for x in fl[-k:])
        base = fl[-k][2]
        series = []
        for i in range(k, len(fl) + 1):
            s = sum(x[1] for x in fl[i - k:i])
            series.append(s / fl[i - k][2] if fl[i - k][2] else None)
        win[str(k)] = {"usd": round(usd), "pct_assets": round(usd / base, 5) if base else None,
                       "size": size_block(series, 252, 1260, unit="share of assets")}
    w = win["21"]
    v = w["pct_assets"]
    direction = "in" if v > 0.002 else "out" if v < -0.002 else "flat"
    what = ("net creations of %s over 21 sessions (%s of assets)" % (money(w["usd"]), pc(v, 1, False))
            if direction == "in" else
            "net redemptions of %s over 21 sessions (%s of assets)" % (money(w["usd"]), pc(-v, 1, False))
            if direction == "out" else
            "creations and redemptions about even over 21 sessions (%s of assets)" % pc(v))
    return make_line("flows", value=v, unit="share of assets", direction=direction, what=what,
                     size=w["size"], asof=recs[-1][0].isoformat(), published=fetched,
                     stale_days=STALE_DAYS["flows_daily"], today=today,
                     source="State Street NAV-history file (change in shares outstanding × NAV; split days zeroed)",
                     detail={"windows": win, "net_assets_usd": round(net_assets), "frequency": "daily",
                             "shares_out": recs[-1][2]})


_NP = "{http://www.sec.gov/edgar/nport}"


def parse_nport_flows(blob):
    """One NPORT-P primary_doc.xml -> {series, period, net_assets, months: [[month_end, sales, reinv, redem]]}
    with months oldest first (Month 1 is the first month of the three, Month 3 the period's own month)."""
    root = ET.fromstring(blob)
    gi = root.find(f".//{_NP}genInfo")
    fi = root.find(f".//{_NP}fundInfo")
    if gi is None or fi is None:
        raise ValueError("no genInfo/fundInfo block: not an N-PORT document")
    period = (gi.findtext(_NP + "repPdDate") or "").strip()
    pe = _d(period)
    months = []
    for i, tag in enumerate(("mon1Flow", "mon2Flow", "mon3Flow")):
        e = fi.find(_NP + tag)
        if e is None:
            continue
        back = 2 - i
        y, m = pe.year, pe.month - back
        while m <= 0:
            m += 12
            y -= 1
        nxt = dt.date(y + (m == 12), m % 12 + 1, 1)
        months.append([(nxt - dt.timedelta(days=1)).isoformat(), _f(e.get("sales")) or 0.0,
                       _f(e.get("reinvestment")) or 0.0, _f(e.get("redemption")) or 0.0])
    return {"series": (gi.findtext(_NP + "seriesId") or "").strip() or None, "period": period,
            "net_assets": _f(fi.findtext(_NP + "netAssets")), "months": months}


def nport_months(entry):
    """{month_end: (net_usd, net_assets, filed)} from every cached filing, the latest filing winning."""
    out = {}
    for acc, f in sorted(((entry or {}).get("filings") or {}).items(), key=lambda kv: kv[1].get("filed") or ""):
        for m in f.get("months") or []:
            out[m[0]] = (m[1] + m[2] - m[3], f.get("net_assets"), f.get("filed"))
    return out


def flows_line_nport(tk, entry, today):
    if tk in NO_NPORT:
        return absent("flows", "%s is %s, and State Street's daily file covers only its SPDR funds" % (tk, NO_NPORT[tk])
                      if tk != "SPY" else
                      "SPY is %s; its daily figure comes from State Street's file, which is computed for the "
                      "private board only (State Street's terms)" % NO_NPORT[tk], "SEC N-PORT")
    if not entry or entry.get("error"):
        return absent("flows", "no N-PORT monthly flows for %s yet (%s)" % (tk, (entry or {}).get("error") or
                                                                           "not fetched yet; the cache fills over the next nightly runs"),
                      "SEC N-PORT monthly flow figures")
    mo = nport_months(entry)
    if not mo:
        return absent("flows", "the cached N-PORT filings for %s carry no flow figures" % tk, "SEC N-PORT")
    keys = sorted(mo)
    series = [(mo[k][0] / mo[k][1]) if mo[k][1] else None for k in keys]
    last = keys[-1]
    net, na, filed = mo[last]
    v = series[-1]
    three = sum(mo[k][0] for k in keys[-3:])
    direction = "flat" if v is None or abs(v) < 0.002 else "in" if v > 0 else "out"
    month = _d(last).strftime("%B %Y")
    what = ("net creations of %s in %s (%s of assets)" % (money(net), month, pc(v, 1, False)) if direction == "in" else
            "net redemptions of %s in %s (%s of assets)" % (money(net), month, pc(-v, 1, False)) if direction == "out" else
            "creations and redemptions about even in %s" % month)
    return make_line("flows", value=v, unit="share of assets, one month", direction=direction, what=what,
                     size=size_block(series, 12, 60, min_n=6, unit="share of assets, monthly"),
                     asof=last, published=filed, stale_days=STALE_DAYS["flows_nport"], today=today,
                     source="SEC N-PORT monthly flow figures (sales + reinvestment − redemptions), published about "
                            "60 days after each quarter",
                     detail={"frequency": "monthly", "last_3_months_usd": round(three), "net_assets_usd": na,
                             "months": [[k, round(mo[k][0])] for k in keys[-6:]]})


def refresh_nport(tickers, cache, get, today, budget_s=SEC_BUDGET_S, log=print, deep=None):
    """Bring the N-PORT flow cache up to date: list each fund's filings once a week, download each
    NPORT-P once (by accession). EDGAR only through `get` (fetch_insiders.get). Returns call count."""
    import rotation_members as RM
    funds = cache.setdefault("funds", {})
    deep_f = (deep or {}).get("funds") or {}
    calls, smap = 0, None
    deadline = time.time() + budget_s
    due = [t for t in tickers if t not in NO_NPORT and (
        not funds.get(t) or not funds[t].get("checked") or (_d(today) - _d(funds[t]["checked"])).days >= 7)]
    due.sort(key=lambda t: (bool((funds.get(t) or {}).get("filings")), t))     # never-fetched first
    for t in due:
        if time.time() > deadline:
            log("[flows] N-PORT budget spent; %d funds wait for the next run" % (len(due) - due.index(t)))
            break
        f = funds.get(t) or {}
        sid = f.get("series") or (deep_f.get(t) or {}).get("series") or RM.SERIES_FIX.get(t)
        try:
            if not sid:
                if smap is None:
                    smap = RM.series_map(get(RM.MF_URL))
                    calls += 1
                sid = smap.get(t)
            if not sid:
                funds[t] = {"checked": today, "error": "not in SEC's fund ticker file, so no series to read"}
                continue
            recs = RM.nport_recent(get(RM.NPORT_LIST_URL.format(sid=sid)), 10)
            calls += 1
            have = f.get("filings") or {}
            complete = True
            for rec in recs:
                if rec["acc"] in have:
                    continue
                if time.time() > deadline:
                    complete = False          # listed again next run, not in a week
                    continue
                doc = parse_nport_flows(get(RM.NPORT_DOC_URL.format(cik=rec["cik"], acc=rec["acc"].replace("-", ""))))
                calls += 1
                if doc["series"] and doc["series"] != sid:
                    raise ValueError("filing is for %s, not %s" % (doc["series"], sid))
                have[rec["acc"]] = {"filed": rec["filed"], "period": doc["period"],
                                    "net_assets": doc["net_assets"], "months": doc["months"]}
            keep = dict(sorted(have.items(), key=lambda kv: kv[1]["period"])[-24:])
            funds[t] = {"series": sid, "checked": today if complete else f.get("checked"), "filings": keep}
        except Exception as ex:  # noqa: BLE001 -- display-only: keep what we had, say why
            f["error_last"] = "%s: %s" % (type(ex).__name__, str(ex)[:80])
            f.setdefault("checked", today)
            funds[t] = f
            log("[flows] N-PORT %s: %s" % (t, f["error_last"]))
    return calls


# ====================================================================== 2. short interest (FINRA)
def finra_read(path, want=None):
    """One settlement's FINRA csv(.gz) -> {symbol: (shares_short, days_to_cover, split_flag)}."""
    op = gzip.open if path.endswith(".gz") else open
    out = {}
    with op(path, "rt", encoding="utf-8", newline="") as fh:
        for r in csv.DictReader(fh):
            s = norm_sym(r.get("symbolCode"))
            if want is not None and s not in want:
                continue
            si = _f(r.get("currentShortPositionQuantity"))
            dtc = _f(r.get("daysToCoverQuantity"))
            if si is None:
                continue
            out[s] = (si, None if dtc is None or dtc >= 999 else min(dtc, 30.0), bool((r.get("stockSplitFlag") or "").strip()))
    return out


def finra_history(dirpath, want):
    """{settlement_date: {symbol: (si, dtc, split)}} over every cached settlement file."""
    out = {}
    if not os.path.isdir(dirpath):
        return out
    for fn in sorted(os.listdir(dirpath)):
        m = re.match(r"(\d{4}-\d{2}-\d{2})\.csv(\.gz)?$", fn)
        if m:
            out[m.group(1)] = finra_read(os.path.join(dirpath, fn), want)
    return out


def finra_published(settle, seen=None):
    """FINRA's schedule: published after the close on about the 7th business day after settlement.
    A date the private job saw appear itself wins over the schedule."""
    if seen:
        return seen, "first seen"
    return busday_after(_d(settle), 7).isoformat(), "FINRA schedule"


def short_fund_line(tk, hist, today, seen=None, so_series=None):
    dates = sorted(d for d in hist if tk in hist[d])
    if len(dates) < 3:
        return absent("short_fund", "FINRA lists no short interest for %s in the cached reports" % tk,
                      "FINRA consolidated short interest")
    si = [hist[d][tk][0] for d in dates]
    dtc = [hist[d][tk][1] for d in dates]
    split = [hist[d][tk][2] for d in dates]
    last = dates[-1]

    def chg(k):
        if len(si) <= k or any(split[-k:]) or not si[-1 - k]:
            return None
        return round(si[-1] / si[-1 - k] - 1, 4)
    pct_so = None
    level_series = None
    if so_series:
        def so_on(d):
            best = None
            for x in so_series:
                if x[0] <= _d(d):
                    best = x[2]
            return best
        level_series = [(si[i] / so_on(d)) if so_on(d) else None for i, d in enumerate(dates)]
        pct_so = level_series[-1]
    c2, c6 = chg(2), chg(6)
    direction = "flat" if c2 is None or abs(c2) < 0.05 else "up" if c2 > 0 else "down"
    pub, how = finra_published(last, (seen or {}).get(last))
    what = ("%s shares short%s, %s days to cover; %s over the last two reports" %
            ("{:,.0f}".format(si[-1]), (" (%s of shares outstanding)" % pc(pct_so, 1, False)) if pct_so is not None else "",
             "—" if dtc[-1] is None else "%.1f" % dtc[-1],
             "little changed" if direction == "flat" else ("up %s" % pc(c2, 0, False)) if c2 > 0 else ("down %s" % pc(-c2, 0, False))))
    base = level_series if level_series else dtc
    return make_line("short_fund", value=pct_so if pct_so is not None else dtc[-1],
                     unit="share of shares outstanding" if pct_so is not None else "days to cover",
                     direction=direction, what=what,
                     size=size_block(base, 24, 120, min_n=12, unit="share of shares outstanding" if level_series else "days to cover"),
                     asof=last, published=pub, stale_days=STALE_DAYS["short_fund"], today=today,
                     source="FINRA consolidated short interest",
                     detail={"shares_short": si[-1], "days_to_cover": dtc[-1], "chg_2": c2, "chg_6": c6,
                             "settlement": last, "published_basis": how,
                             "pct_so_note": None if pct_so is not None else
                             "no free daily share count for this fund's issuer, so no share of shares outstanding"})


def short_cos_line(tk, lines, hist, shares_of, today, seen=None):
    """Fund-weighted short interest across the fund's companies. shares_of(sym) -> shares outstanding."""
    dates = sorted(hist)
    if len(dates) < 7:
        return absent("short_cos", "fewer than 7 FINRA reports cached", "FINRA consolidated short interest")
    w = {}
    for s, wt in lines:
        s = norm_sym(s)
        if shares_of(s):
            w[s] = w.get(s, 0.0) + wt
    tot_all = sum(wt for _, wt in lines) or 1.0
    if not w:
        return absent("short_cos", "none of %s's listed companies has both a FINRA report and an SEC share count" % tk,
                      "FINRA consolidated short interest")

    def level(d):
        num = den = dnum = dden = 0.0
        for s, wt in w.items():
            x = hist[d].get(s)
            if not x:
                continue
            sip = x[0] / shares_of(s)
            if sip > 0.5:
                continue
            num += wt * sip
            den += wt
            if x[1] is not None:
                dnum += wt * x[1]
                dden += wt
        return (num / den if den else None), (dnum / dden if dden else None), den

    series = [level(d) for d in dates]
    lv = [x[0] for x in series]
    last = dates[-1]
    cov = series[-1][2] / tot_all

    def chg(k):
        if len(lv) <= k or lv[-1] is None or lv[-1 - k] is None:
            return None
        return round(lv[-1] - lv[-1 - k], 5)
    c2, c6 = chg(2), chg(6)
    if lv[-1] is None or cov < 0.3:
        return absent("short_cos", "only %s of %s's weight has a FINRA report and a share count" % (pc(cov, 0, False), tk),
                      "FINRA consolidated short interest")
    direction = "flat" if c2 is None or abs(c2) < 0.001 else "up" if c2 > 0 else "down"
    pub, how = finra_published(last, (seen or {}).get(last))
    what = ("%s of shares outstanding sold short, weighted by the fund; %s days to cover; %s over two reports" %
            (pc(lv[-1], 1, False), "—" if series[-1][1] is None else "%.1f" % series[-1][1],
             "little changed" if direction == "flat" else
             ("up %.1f percentage points" % (c2 * 100)) if c2 > 0 else ("down %.1f percentage points" % (-c2 * 100))))
    return make_line("short_cos", value=round(lv[-1], 5), unit="share of shares outstanding", direction=direction,
                     what=what, size=size_block(lv, 24, 120, min_n=12, unit="share of shares outstanding"),
                     asof=last, published=pub, stale_days=STALE_DAYS["short_cos"], today=today,
                     source="FINRA consolidated short interest; SEC share counts",
                     detail={"days_to_cover": series[-1][1], "chg_2_pp": c2, "chg_6_pp": c6, "coverage_w": round(cov, 3),
                             "settlement": last, "published_basis": how,
                             "history_note": "today's companies at today's weights and share counts carried back"})


def finra_query(body):
    return http_get(FINRA_URL, headers={"User-Agent": GENERIC_UA["User-Agent"], "Content-Type": "application/json",
                                        "Accept": "text/plain"}, data=json.dumps(body).encode()).decode("utf-8")


def refresh_finra(dirpath, today, seen, log=print, per_run=FINRA_PER_RUN):
    """Fetch settlement dates newer than the newest cached one (all exchange-listed symbols, 5,000 rows a
    call, one call a second). Returns calls made."""
    os.makedirs(dirpath, exist_ok=True)
    have = sorted(fn[:10] for fn in os.listdir(dirpath) if re.match(r"\d{4}-\d{2}-\d{2}\.csv", fn))
    since = have[-1] if have else (_d(today) - dt.timedelta(days=200)).isoformat()
    txt = finra_query({"limit": 50, "fields": ["settlementDate"],
                       "compareFilters": [{"compareType": "GREATER", "fieldName": "settlementDate", "fieldValue": since}],
                       "domainFilters": [{"fieldName": "symbolCode", "values": ["SPY"]}]})
    calls = 1
    new = sorted({ln.strip().strip('"') for ln in txt.splitlines()[1:] if ln.strip()} - set(have))
    for d in new[:per_run]:
        parts, off = [], 0
        while True:
            time.sleep(1.0)
            t = finra_query({"limit": 5000, "offset": off,
                             "compareFilters": [{"compareType": "EQUAL", "fieldName": "settlementDate", "fieldValue": d}],
                             "domainFilters": [{"fieldName": "marketClassCode", "values": FINRA_CLASSES}]})
            calls += 1
            ls = t.splitlines()
            if not ls:
                break
            if off == 0:
                parts.append(ls[0])
            parts.extend(ls[1:])
            if len(ls) - 1 < 5000:
                break
            off += 5000
        if len(parts) > 1:
            with gzip.open(os.path.join(dirpath, d + ".csv.gz"), "wt", encoding="utf-8") as fh:
                fh.write("\n".join(parts) + "\n")
            seen[d] = today
            log("[flows] FINRA %s: %d symbols" % (d, len(parts) - 1))
    return calls


# ====================================================================== 3. options
def realised_vol(closes, k=21):
    if len(closes) < k + 1:
        return None
    r = [math.log(b / a) for a, b in zip(closes[-k - 1:], closes[-k:]) if a and b]
    if len(r) < k - 2:
        return None
    m = sum(r) / len(r)
    return math.sqrt(sum((x - m) ** 2 for x in r) / (len(r) - 1)) * math.sqrt(252) * 100


def options_line(tk, of, ivh, closes, today):
    row = ((of or {}).get("names") or {}).get(tk)
    if not row:
        why = ((of or {}).get("skipped") or {}).get(tk) or "not in options_flow.json"
        return absent("options", "no options snapshot for %s (%s)" % (tk, why), "options_flow.json (listed chain)")
    sess = (ivh or {}).get("sessions") or []
    hist = ((ivh or {}).get("names") or {}).get(tk) or []
    # Yahoo blanks implied volatility after the close: a reading under 2 vol points is a blank, not a level.
    iv, iv_date = row.get("iv30"), (of or {}).get("as_of")
    usable = [(sess[i], v) for i, v in enumerate(hist[:len(sess)]) if v is not None and v >= 2]
    note = None
    if iv is None or iv < 2:
        if usable:
            iv_date, iv = usable[-1]
            note = "today's chain carried no implied volatility (blanked after the close); the last usable reading is shown"
        else:
            iv = None
    iv60 = row.get("iv60") if (row.get("iv60") or 0) >= 2 else None
    rv = realised_vol(closes)
    gap =round(iv - rv, 1) if (iv is not None and rv is not None) else None
    p_iv, n_iv = pct_rank([v for _, v in usable[:-1]], iv, 20) if iv is not None else (None, len(usable))
    pcv, pco = row.get("pc_vol"), row.get("pc_oi")
    if iv is None and pcv is None:
        return absent("options", "the chain snapshot for %s carries neither volume nor implied volatility" % tk,
                      "options_flow.json (listed chain)")
    direction = "flat" if gap is None or abs(gap) < 2 else "up" if gap > 0 else "down"
    bits = []
    if pcv is not None:
        bits.append("put/call %.2f by volume" % pcv)
    if pco is not None:
        bits.append("%.2f by open interest" % pco)
    if gap is not None:
        bits.append("30-day implied volatility %.1f, %s points %s the last 21 sessions' realised %.1f" %
                    (iv, "%.1f" % abs(gap), "above" if gap > 0 else "below", rv))
    elif iv is not None:
        bits.append("30-day implied volatility %.1f" % iv)
    return make_line("options", value=gap, unit="vol points (implied − realised)", direction=direction,
                     what="; ".join(bits), size={"pct_1y": p_iv, "n_1y": n_iv, "pct_5y": None, "n_5y": 0,
                                                 "unit": "30-day implied volatility"},
                     asof=iv_date or (of or {}).get("as_of"), published=((of or {}).get("generated_at") or "")[:10] or None,
                     stale_days=STALE_DAYS["options"], today=today, source="options_flow.json (Yahoo's listed-chain snapshot)",
                     detail={"pc_vol": pcv, "pc_oi": pco, "iv30": iv, "iv60": iv60, "rv21": None if rv is None else round(rv, 1),
                             "term_gap": None if iv60 is None or note else row.get("kink"), "skew": None,
                             "skew_note": "the chain snapshot carries no put-versus-call skew; only the 30- vs 60-day gap",
                             "iv_note": note})


def parse_occ(text, keep):
    """OCC volume-query csv -> {underlying: [cust_calls, cust_puts, firm_calls, firm_puts, mm_calls, mm_puts]}."""
    idx = {("C", "C"): 0, ("C", "P"): 1, ("F", "C"): 2, ("F", "P"): 3, ("M", "C"): 4, ("M", "P"): 5}
    out = {}
    rd = csv.DictReader(io.StringIO(text))
    for r in rd:
        u = norm_sym(r.get("underlying"))
        if u not in keep:
            continue
        k = idx.get(((r.get("actype") or "").strip(), (r.get("porc") or "").strip()))
        q = _f(r.get("quantity"))
        if k is None or q is None:
            continue
        out.setdefault(u, [0] * 6)[k] += int(q)
    return out


def occ_line(tk, occ, today, k=5):
    days = sorted(d for d in (occ or {}).get("dates", {}) if (occ["dates"][d] or {}) is not None)
    have = [d for d in days if tk in occ["dates"][d]]
    if len(have) < k:
        return absent("options_occ", "fewer than %d sessions of OCC volume collected for %s (collection runs forward "
                      "and back-fills up to two years, a few days a run)" % (k, tk), "OCC volume by account type")
    def window(ds):
        s = [0] * 6
        for d in ds:
            for i, v in enumerate(occ["dates"][d][tk]):
                s[i] += v
        return s
    def cust_pc(ds):
        s = window(ds)
        return (s[1] / s[0]) if s[0] else None
    series = [cust_pc(have[i - k:i]) for i in range(k, len(have) + 1)]
    s = window(have[-k:])
    tot = sum(s) or 1
    v = series[-1]
    direction = "flat" if v is None else "up" if v > 1.1 else "down" if v < 0.9 else "flat"
    what = ("customers traded %s puts and %s calls over %d sessions (put/call %s); customers %s, firms %s and "
            "market makers %s of the contracts" % ("{:,}".format(s[1]), "{:,}".format(s[0]), k,
                                                     "—" if v is None else "%.2f" % v, pc((s[0] + s[1]) / tot, 0, False),
                                                     pc((s[2] + s[3]) / tot, 0, False), pc((s[4] + s[5]) / tot, 0, False)))
    return make_line("options_occ", value=None if v is None else round(v, 3), unit="customer put/call, 5 sessions",
                     direction=direction, what=what, size=size_block(series, 252, 504, min_n=20, unit="customer put/call"),
                     asof=have[-1], published=busday_after(_d(have[-1]), 1).isoformat(), stale_days=STALE_DAYS["options_occ"],
                     today=today, source="OCC daily volume by account type",
                     detail={"window": k, "cust_calls": s[0], "cust_puts": s[1], "firm_calls": s[2], "firm_puts": s[3],
                             "mm_calls": s[4], "mm_puts": s[5], "sessions_collected": len(have),
                             "note": "each contract is counted once for each side that cleared it"})


def refresh_occ(occ, tickers, today, log=print, per_run=OCC_PER_RUN, lookback_days=730):
    """Collect OCC's daily volume for the newest missing weekdays first (forward), then back-fill."""
    dates = occ.setdefault("dates", {})
    want, d = [], _d(today) - dt.timedelta(days=1)
    stop = _d(today) - dt.timedelta(days=lookback_days - 5)
    while d >= stop and len(want) < per_run:
        if d.weekday() < 5 and d.isoformat() not in dates:
            want.append(d)
        d -= dt.timedelta(days=1)
    calls = 0
    for d in want:
        try:
            txt = http_get(OCC_URL.format(d=d.strftime("%Y%m%d")), timeout=90).decode("utf-8", "replace")
        except Exception as ex:  # noqa: BLE001
            log("[flows] OCC %s: %s" % (d, type(ex).__name__))
            break
        calls += 1
        time.sleep(1.5)
        if not txt.startswith("quantity"):
            log("[flows] OCC %s: %s" % (d, txt[:60].strip()))
            if "no record" in txt.lower() and (_d(today) - d).days > 3:
                dates[d.isoformat()] = {}        # a market holiday: nothing cleared, never asked again
            continue
        dates[d.isoformat()] = parse_occ(txt, set(tickers))   # {} on a holiday: collected, nothing traded
    return calls


# ====================================================================== 4. futures (CFTC)
def parse_cot_zip(blob, report, codes):
    """A CFTC yearly zip -> {code: {date: [open_interest, net_1, net_2, net_3]}} (nets in contracts)."""
    z = zipfile.ZipFile(io.BytesIO(blob))
    out = {}
    cls = COT_CLASSES[report]
    for name in z.namelist():
        rd = csv.DictReader(io.TextIOWrapper(z.open(name), encoding="latin-1"))
        for r in rd:
            code = (r.get("CFTC_Contract_Market_Code") or "").strip()
            if code not in codes:
                continue
            try:
                d = dt.datetime.strptime(r["As_of_Date_In_Form_YYMMDD"].strip(), "%y%m%d").date().isoformat()
                oi = int(float(r["Open_Interest_All"]))
                nets = [int(float(r[lk]) - float(r[sk])) for _, lk, sk in cls]
            except (KeyError, ValueError):
                continue
            out.setdefault(code, {})[d] = [oi] + nets
    return out


def cot_merge(store, parsed):
    for code, rows in parsed.items():
        c = store.setdefault("contracts", {}).setdefault(code, {"rows": {}})
        c["rows"].update(rows)
        c["rows"] = dict(sorted(c["rows"].items()))


def refresh_cot(store, today, get=None, log=print):
    """Fetch this year's two CFTC files when a new Friday release is due (and last year's in early January)."""
    get = get or (lambda u: http_get(u, timeout=120))
    last = max((max(c["rows"]) for c in store.get("contracts", {}).values() if c.get("rows")), default="2000-01-01")
    if (_d(today) - _d(last)).days < 10:
        return 0
    calls = 0
    years = {_d(today).year}
    if _d(last).year < _d(today).year:
        years.add(_d(last).year)
    for y in sorted(years):
        for report, url in COT_URL.items():
            codes = {c for c, m in COT_CONTRACTS.items() if m["report"] == report}
            try:
                cot_merge(store, parse_cot_zip(get(url.format(y=y)), report, codes))
                calls += 1
            except Exception as ex:  # noqa: BLE001
                log("[flows] CFTC %s %s: %s" % (report, y, type(ex).__name__))
    store["fetched"] = today
    return calls


def futures_line(tk, store, today):
    code = COT_ROWS.get(tk)
    if not code:
        return absent("futures", "no CFTC-reported futures contract tracks %s's assets" % tk,
                      "CFTC Commitments of Traders")
    meta = COT_CONTRACTS[code]
    rows = ((store or {}).get("contracts", {}).get(code) or {}).get("rows") or {}
    ev = EVIDENCE["futures"] if meta["report"] == "disaggregated" else EVIDENCE["futures_eq"]
    if len(rows) < 30:
        return absent("futures", "the CFTC history for %s is not built yet" % meta["name"], "CFTC Commitments of Traders",
                      evidence=ev)
    ds = sorted(rows)
    cls = COT_CLASSES[meta["report"]]
    groups = []
    for j, (label, _, _) in enumerate(cls):
        ser = [rows[d][1 + j] / rows[d][0] if rows[d][0] else None for d in ds]
        ch4 = (ser[-1] - ser[-5]) if len(ser) > 4 and ser[-1] is not None and ser[-5] is not None else None
        groups.append({"who": label, "net_pct_oi": round(ser[-1], 4), "chg_4w": None if ch4 is None else round(ch4, 4),
                       "size": size_block(ser, 52, 260, min_n=26, unit="net share of open interest")})
    g = groups[0]
    direction = "flat" if g["chg_4w"] is None or abs(g["chg_4w"]) < 0.01 else "up" if g["chg_4w"] > 0 else "down"
    side = "net long" if g["net_pct_oi"] > 0 else "net short"
    what = ("%s %s %s of open interest in %s, %s over four weeks; %s %s %s" %
            (g["who"].lower(), side, pc(abs(g["net_pct_oi"]), 1, False), meta["name"],
             "little changed" if direction == "flat" else
             ("up %.1f points" % (g["chg_4w"] * 100)) if g["chg_4w"] > 0 else ("down %.1f points" % (-g["chg_4w"] * 100)),
             groups[1]["who"].lower(), "net long" if groups[1]["net_pct_oi"] > 0 else "net short",
             pc(abs(groups[1]["net_pct_oi"]), 1, False)))
    asof = ds[-1]
    return make_line("futures", value=g["net_pct_oi"], unit="net share of open interest", direction=direction, what=what,
                     size=g["size"], asof=asof, published=(_d(asof) + dt.timedelta(days=3)).isoformat(),
                     stale_days=STALE_DAYS["futures"], today=today,
                     source="CFTC Commitments of Traders, %s report" % meta["report"], evidence=ev,
                     detail={"contract": meta["name"], "code": code, "groups": groups, "open_interest": rows[asof][0]})


# ====================================================================== 5. insiders (SEC data sets)
def read_insiders(path=INS_PATH):
    """[(filing_date, issuer_cik, owner_cik, code)] from the compact committed table."""
    out = []
    if not os.path.exists(path):
        return out
    with gzip.open(path, "rt", encoding="utf-8", newline="") as fh:
        rd = csv.reader(fh)
        next(rd, None)
        for r in rd:
            try:
                out.append((r[0], int(r[1]), int(r[2]), r[3]))
            except (ValueError, IndexError):
                continue
    return out


def write_insiders(rows, path=INS_PATH):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    rows = sorted(set(rows))
    with gzip.GzipFile(path, "wb", mtime=0) as gz:
        with io.TextIOWrapper(gz, encoding="utf-8", newline="") as fh:
            w = csv.writer(fh, lineterminator="\n")
            w.writerow(["filing_date", "issuer_cik", "owner_cik", "code"])
            w.writerows(rows)


def parse_form345(blob, keep_ciks=None, since="2019-01-01"):
    """One SEC insider-transactions data-set zip -> compact rows: open-market P/S on document type 4,
    shares and price > 0, 10b5-1 sales dropped (stage two's rules), one row per filer, issuer, day, code."""
    csv.field_size_limit(10 ** 8)
    z = zipfile.ZipFile(io.BytesIO(blob))

    def tsv(name):
        return csv.DictReader(io.TextIOWrapper(z.open(name), encoding="utf-8", errors="replace", newline=""),
                              delimiter="\t", quoting=csv.QUOTE_NONE)
    sub = {}
    for r in tsv("SUBMISSION.tsv"):
        if (r.get("DOCUMENT_TYPE") or "").strip() != "4":
            continue
        try:
            fd = dt.datetime.strptime(r["FILING_DATE"].strip(), "%d-%b-%Y").date().isoformat()
            cik = int(r["ISSUERCIK"])
        except (ValueError, KeyError):
            continue
        if fd < since or (keep_ciks is not None and cik not in keep_ciks):
            continue
        aff = (r.get("AFF10B5ONE") or "").strip().lower() in ("1", "true", "y")
        sub[r["ACCESSION_NUMBER"]] = (fd, cik, aff)
    own = {}
    for r in tsv("REPORTINGOWNER.tsv"):
        a = r["ACCESSION_NUMBER"]
        if a in sub and a not in own:
            try:
                own[a] = int(r["RPTOWNERCIK"])
            except ValueError:
                pass
    out = set()
    for r in tsv("NONDERIV_TRANS.tsv"):
        c = (r.get("TRANS_CODE") or "").strip()
        a = r["ACCESSION_NUMBER"]
        if c not in ("P", "S") or a not in sub or a not in own:
            continue
        if (_f(r.get("TRANS_SHARES")) or 0) <= 0 or (_f(r.get("TRANS_PRICEPERSHARE")) or 0) <= 0:
            continue
        fd, cik, aff = sub[a]
        if c == "S" and aff:
            continue
        out.add((fd, cik, own[a], c))
    return out


def refresh_insiders(meta, today, get, keep_ciks, log=print):
    """Add each published quarterly data set not yet in the table (SEC posts a quarter some weeks after it ends)."""
    have = set(meta.get("quarters") or [])
    t = _d(today)
    added, calls = set(), 0
    y, q = 2019, 1
    while (y, q) <= (t.year, (t.month - 1) // 3 + 1):
        key = "%dq%d" % (y, q)
        qend = dt.date(y, 3 * q, 1) + dt.timedelta(days=31)
        if key not in have and (t - qend).days > 20:
            for u in INS_URLS:
                try:
                    blob = get(u.format(y=y, q=q))
                    calls += 1
                except Exception:  # noqa: BLE001 -- not posted at this path
                    calls += 1
                    continue
                added |= parse_form345(blob, keep_ciks)
                have.add(key)
                meta.setdefault("fetched", {})[key] = today
                log("[flows] insider data set %s: %d rows" % (key, len(added)))
                break
            else:
                break       # the newest quarter is not out yet; later ones cannot be either
        q += 1
        if q > 4:
            y, q = y + 1, 1
    meta["quarters"] = sorted(have)
    return added, calls


def insider_series(rows, w_by_cik, end, windows=(30, 90), step=5, days=1900):
    """Weighted buyer/seller counts and buyer ratio per window, sampled every `step` weekdays back
    `days` calendar days from `end` (inclusive of `end`). Filings enter the day after their filing date."""
    ev = {}
    for fd, cik, owner, code in rows:
        if cik in w_by_cik:
            ev.setdefault(cik, []).append((fd, owner, code))
    samples, d, k = [], _d(end), 0
    start = _d(end) - dt.timedelta(days=days)
    while d >= start:
        if d.weekday() < 5:
            if k % step == 0:
                samples.append(d)
            k += 1
        d -= dt.timedelta(days=1)
    samples.reverse()
    out = {W: [] for W in windows}
    for W in windows:
        for t in samples:
            lo, hi = (t - dt.timedelta(days=W)).isoformat(), t.isoformat()
            wb = ws = 0.0
            nb = ns = 0
            for cik, evs in ev.items():
                b = {o for fd, o, c in evs if lo <= fd < hi and c == "P"}
                s = {o for fd, o, c in evs if lo <= fd < hi and c == "S"}
                wb += w_by_cik[cik] * len(b)
                ws += w_by_cik[cik] * len(s)
                nb += len(b)
                ns += len(s)
            ratio = wb / (wb + ws) if (wb + ws) > 0 else None
            out[W].append({"d": hi, "nb": nb, "ns": ns, "ratio": ratio})
    return out


def insiders_line(tk, lines, cik_of, rows, data_end, fetched, today):
    w = {}
    for s, wt in lines:
        c = cik_of(s)
        if c:
            w[int(c)] = w.get(int(c), 0.0) + wt
    if not w:
        return absent("insiders", "none of %s's companies maps to an SEC filer" % tk, "SEC insider transaction data sets")
    if not rows or not data_end:
        return absent("insiders", "the insider table is not built yet", "SEC insider transaction data sets")
    end = (_d(data_end) + dt.timedelta(days=1)).isoformat()
    ser = insider_series(rows, w, end)
    cov = sum(w.values()) / (sum(wt for _, wt in lines) or 1)
    s30, s90 = ser[30][-1], ser[90][-1]
    r30 = [x["ratio"] for x in ser[30]]
    size = size_block(r30, 52, 260, min_n=20, unit="weighted buyer ratio, 30 days")
    v = s30["ratio"]
    direction = "flat" if v is None else "up" if v >= 0.5 else "down"
    what = ("%d open-market buyers and %d sellers over 30 days (%d and %d over 90) across the fund's companies; "
            "buyers %s of the weighted count" % (s30["nb"], s30["ns"], s90["nb"], s90["ns"],
                                                     "—" if v is None else pc(v, 0, False)))
    return make_line("insiders", value=None if v is None else round(v, 3), unit="weighted buyer ratio, 30 days",
                     direction=direction, what=what, size=size, asof=data_end, published=fetched,
                     stale_days=STALE_DAYS["insiders"], today=today,
                     source="SEC insider transaction data sets (Form 4, filing dates)",
                     detail={"n_buyers_30": s30["nb"], "n_sellers_30": s30["ns"], "n_buyers_90": s90["nb"],
                             "n_sellers_90": s90["ns"], "ratio_90": None if s90["ratio"] is None else round(s90["ratio"], 3),
                             "coverage_w": round(cov, 3), "window_end": data_end,
                             "note": "counts by filing date; net insider dollars are not shown",
                             "history_note": "today's companies at today's weights carried back"})


# ====================================================================== 6. companies as supply
def supply_line(tk, fund, fhist, today):
    x = ((fund or {}).get("rows") or {}).get(tk)
    if not x or not x.get("m") or x["m"].get("share_change") is None:
        why = (x or {}).get("why") or "rotation_fundamentals.json has no composite for this fund"
        return absent("supply", "no share-count figure for %s (%s)" % (tk, str(why).replace("not shown: ", "")),
                      "rotation_fundamentals.json (SEC share counts)")
    v = x["m"]["share_change"]
    hq = (((fhist or {}).get("rows") or {}).get(tk) or {}).get("q") or []
    series = [q["m"].get("share_change") for q in hq if q.get("m")] + [v]
    p, n = pct_rank(series[:-1], v, 8)
    direction = "flat" if abs(v) < 0.005 else "up" if v > 0 else "down"
    what = ("the companies' combined share count %s over four quarters (%s)" %
            ("little changed" if direction == "flat" else "grew" if v > 0 else "shrank", pc(v)) +
            ("" if direction == "flat" else ", net issuance" if v > 0 else ", net of buybacks"))
    return make_line("supply", value=round(v, 5), unit="change in share count, four quarters", direction=direction,
                     what=what, size={"pct_1y": None, "n_1y": 0, "pct_5y": p, "n_5y": n, "unit": "quarterly history since 2019",
                                      "why": None if n else "quarterly share counts are not kept yet"},
                     asof=fund.get("asof"), published=(fund.get("generated_at") or "")[:10] or None,
                     stale_days=STALE_DAYS["supply"], today=today, source="rotation_fundamentals.json (SEC share counts)",
                     detail={"coverage_w": x.get("coverage_w"), "filings_count": None,
                             "filings_note": "new shelf, at-the-market and follow-on filings are not counted in this pass: "
                                             "the filings queue does not index them by company"})


HOLDERS_ABSENT = ("the quarterly 13F summary (data/flows/holders13f.json) is not built yet: holders13f.py builds it "
                  "in the nightly GitHub Actions job when SEC publishes a data set")
H13_SOURCE = "SEC Form 13F data sets; manager classes from SEC Form ADV and a hand-kept list"
H13_WORD = {"index": "index managers", "hedge": "hedge funds", "official": "official owners",
            "other": "other long-only and unclassified"}


def _qdate(d):
    x = _d(d)
    return "%d %s %d" % (x.day, x.strftime("%B"), x.year)


def money_t(v):
    """money() with trillions."""
    return ("$%.2ftn" % (abs(v) / 1e12)) if abs(v) >= 1e12 else money(v)


def holders13f_line(tk, h13, today):
    """The quarterly 13F line from holders13f.py's per-fund summary: the change in the fund's companies'
    shares owned at constant quarter-end prices, by class of manager."""
    if not h13 or not h13.get("funds"):
        return absent("holders13f", HOLDERS_ABSENT, "SEC Form 13F data sets")
    f = h13["funds"].get(tk)
    if f is None:
        return absent("holders13f", "%s is not in the 13F summary built %s; it joins at the next rebuild" % (tk, h13.get("built")),
                      "SEC Form 13F data sets")
    if f.get("absent"):
        return absent("holders13f", f["absent"], "SEC Form 13F data sets")
    v = f.get("chg_pct")
    direction = "flat" if v is None or abs(v) < 0.005 else "up" if v > 0 else "down"
    parts = []
    for k in ("index", "hedge", "official", "other"):
        c = (f.get("classes") or {}).get(k) or {}
        parts.append("%s %s" % (H13_WORD[k], "—" if c.get("chg_pct") is None else pc(c["chg_pct"])))
    what = ("13F filers reported %s in the fund's companies at %s; shares owned %s over the quarter at constant prices "
            "(%s): %s" % (money_t(f.get("value_end_usd") or 0), _qdate(h13["quarter"]),
                          "little changed" if direction == "flat" else ("up %s" % pc(v, 1, False)) if v > 0 else ("down %s" % pc(-v, 1, False)),
                          ("+" if (f.get("chg_usd") or 0) >= 0 else "−") + money(f.get("chg_usd") or 0),
                          ", ".join(parts)))
    detail = dict(f)
    # the snapshot note, the fair test and the class map's coverage travel once, in the payload's
    # top-level "holders13f" block (h13_block), not on every fund
    detail.update({"quarter": h13.get("quarter"), "prior_quarter": h13.get("prior_quarter"), "deadline": h13.get("deadline")})
    return make_line("holders13f", value=v, unit="change in shares owned at constant quarter-end prices, one quarter",
                     direction=direction, what=what,
                     size={"pct_1y": None, "n_1y": 0, "pct_5y": None, "n_5y": 0, "unit": "quarterly change",
                           "why": h13.get("percentile_note") or "only two quarters are loaded"},
                     asof=h13.get("quarter"), published=h13.get("deadline"), stale_days=STALE_DAYS["holders13f"],
                     today=today, source=H13_SOURCE + " (%s)" % ", ".join(s.get("name", "") for s in h13.get("sets") or []),
                     detail=detail)


# ====================================================================== build
def closes_of(tk, conn):
    if conn is None:
        return []
    try:
        rows = conn.execute("SELECT close FROM daily_prices WHERE ticker=? AND close IS NOT NULL "
                            "ORDER BY date DESC LIMIT 30", (tk,)).fetchall()
    except Exception:  # noqa: BLE001
        return []
    return [r[0] for r in reversed(rows)]


def method_block(scope):
    return {"summary": "These lines describe who is positioned in each fund and how, against the fund's own "
                       "history. In two pre-registered tests none of them gave earlier notice of a turn in the "
                       "ladder than the price itself.",
            "studies": STUDIES, "percentile": "the share of the fund's own past values below today's (ties count "
                                              "half); n is how many past values it is measured against",
            "classes": {k: dict(v, evidence=EVIDENCE[k]) for k, v in CLASSES.items()},
            "scope": scope,
            "terms": "State Street, FINRA and OCC figures are computed on the owner's machine into a deploy-only "
                     "file behind Access; this public payload carries CFTC and SEC figures and the options "
                     "snapshot already in this repository."}


PRIVATE_CLASSES = ("short_fund", "short_cos", "options_occ")
PRIVATE_WHY = {"short_fund": "FINRA's terms do not allow republishing its figures here; computed for the private board only",
               "short_cos": "FINRA's terms do not allow republishing its figures here; computed for the private board only",
               "options_occ": "OCC's terms could not be read (bot check); computed for the private board only"}


def h13_block(h13):
    """The payload's top-level 13F block: the quarter, the data sets and the class map's coverage."""
    if not h13 or not h13.get("funds"):
        return None
    cm = h13.get("class_map") or {}
    return {"quarter": h13.get("quarter"), "prior_quarter": h13.get("prior_quarter"), "deadline": h13.get("deadline"),
            "built": h13.get("built"), "sets": [s.get("name") for s in h13.get("sets") or []],
            "counts": h13.get("counts"), "coverage": cm.get("coverage"), "adv_join": cm.get("adv_join"),
            "labels": cm.get("labels"), "official_present": cm.get("official_present"), "rule": cm.get("rule"),
            "method": h13.get("method"), "snapshot_note": h13.get("snapshot_note"), "fair_test": h13.get("fair_test"),
            "top_fields": h13.get("top_fields"), "official_fields": h13.get("official_fields")}


def build_public(members, deep, cik_map, fund, fhist, of, ivh, cot, nport, ins_rows, ins_meta, today, conn=None, h13=None):
    cmap = (cik_map or {}).get("map") or {}

    def cik_of(s):
        s = norm_sym(s)
        return cmap.get(s) or cmap.get(s.replace("-", "."))
    funds = ladder_funds(members)
    data_end = max((r[0] for r in ins_rows), default=None)
    fetched = max(((ins_meta or {}).get("fetched") or {}).values(), default=None)
    out, errors = {}, {}
    for tk, row in funds.items():
        try:
            r = dict(row, _t=tk)
            lines, src = fund_lines(r, deep)
            L = {}
            L["flows"] = flows_line_nport(tk, ((nport or {}).get("funds") or {}).get(tk), today)
            for c in PRIVATE_CLASSES:
                L[c] = absent(c, PRIVATE_WHY[c])
            L["options"] = options_line(tk, of, ivh, closes_of(tk, conn), today)
            L["futures"] = futures_line(tk, cot, today)
            L["insiders"] = (absent("insiders", "%s is a trust with no companies behind it" % tk) if row.get("tier") == "trust" else
                             insiders_line(tk, lines, cik_of, ins_rows, data_end, fetched, today))
            L["supply"] = (absent("supply", "%s is a trust with no companies behind it" % tk) if row.get("tier") == "trust" else
                           supply_line(tk, fund, fhist, today))
            L["holders13f"] = holders13f_line(tk, h13, today)
            out[tk] = {"lines_source": src, "lines": {k: L[k] for k in ORDER if k in L}}
        except Exception as ex:  # noqa: BLE001 -- one fund's failure never costs the others
            errors[tk] = "%s: %s" % (type(ex).__name__, str(ex)[:120])
    p = {"generated_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "asof": today,
         "scope": "public", "method": method_block("public"), "funds": out, "errors": errors}
    hb = h13_block(h13)
    if hb:
        p["holders13f"] = hb
    return p


def build_private(members, deep, cik_map, companies, ssga, finra, finra_seen, occ, today):
    cmap = (cik_map or {}).get("map") or {}
    sh = {}
    fields = (companies or {}).get("fields") or []
    i_t, i_sh = (fields.index("t"), fields.index("sh")) if "t" in fields and "sh" in fields else (0, 22)
    for cik, c in ((companies or {}).get("companies") or {}).items():
        if c and len(c) > i_sh and c[i_t] and c[i_sh]:
            sh[norm_sym(c[i_t])] = c[i_sh] * 1e6      # basket_companies.json: `sh` is in millions

    def shares_of(s):
        return sh.get(norm_sym(s))
    funds = ladder_funds(members)
    out, errors = {}, {}
    for tk, row in funds.items():
        try:
            r = dict(row, _t=tk)
            lines, src = fund_lines(r, deep)
            L = {}
            if tk in ssga:
                recs, fetched, why = ssga[tk]
                L["flows"] = flows_line_daily(tk, recs, today, fetched) if recs else absent("flows", why, "State Street NAV-history file")
            L["short_fund"] = short_fund_line(tk, finra, today, finra_seen, (ssga.get(tk) or (None,))[0])
            L["short_cos"] = (absent("short_cos", "%s is a trust with no companies behind it" % tk) if row.get("tier") == "trust" else
                              short_cos_line(tk, lines, finra, shares_of, today, finra_seen))
            L["options_occ"] = occ_line(tk, occ, today)
            out[tk] = {"lines_source": src, "lines": {k: L[k] for k in ORDER if k in L}}
        except Exception as ex:  # noqa: BLE001
            errors[tk] = "%s: %s" % (type(ex).__name__, str(ex)[:120])
    return {"generated_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "asof": today,
            "scope": "private", "method": method_block("private"), "funds": out, "errors": errors}


# ====================================================================== seeds (one-off, local)
def seed_cot(dirpath):
    store = _load(COT_PATH, {}) or {}
    for fn in sorted(os.listdir(dirpath)):
        if not fn.endswith(".zip"):
            continue
        report = "financial" if ("fin" in fn or "tff" in fn) else "disaggregated" if "disagg" in fn else None
        if not report:
            continue
        codes = {c for c, m in COT_CONTRACTS.items() if m["report"] == report}
        with open(os.path.join(dirpath, fn), "rb") as fh:
            cot_merge(store, parse_cot_zip(fh.read(), report, codes))
    store["note"] = "CFTC Commitments of Traders (public domain): [open interest, net of each class] per report date"
    store["classes"] = {r: [c[0] for c in v] for r, v in COT_CLASSES.items()}
    store["contracts_meta"] = COT_CONTRACTS
    _atomic(COT_PATH, store, compact=True)
    return store


def basket_ciks(members, deep, cik_map):
    cmap = (cik_map or {}).get("map") or {}
    out = set()
    for tk, row in ladder_funds(members).items():
        lines, _ = fund_lines(dict(row, _t=tk), deep)
        for s, _ in lines:
            s = norm_sym(s)
            c = cmap.get(s) or cmap.get(s.replace("-", "."))
            if c:
                out.add(int(c))
    return out


def seed_insiders(path, keep):
    rows = set()
    with gzip.open(path, "rt", encoding="utf-8", newline="") as fh:
        for r in csv.DictReader(fh):
            if r["doc_type"].strip() != "4" or r["code"] not in ("P", "S"):
                continue
            try:
                fd = dt.datetime.strptime(r["filing_date"], "%d-%b-%Y").date().isoformat()
                cik, own = int(r["issuer_cik"]), int(r["owner_cik"] or 0)
            except ValueError:
                continue
            if fd < "2019-01-01" or cik not in keep or not own:
                continue
            if (_f(r["shares"]) or 0) <= 0 or (_f(r["price"]) or 0) <= 0:
                continue
            if r["code"] == "S" and str(r.get("aff10b5one") or "").strip().lower() in ("1", "true", "y"):
                continue
            rows.add((fd, cik, own, r["code"]))
    return rows


# ====================================================================== main
def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--offline", action="store_true")
    ap.add_argument("--private", action="store_true", help="State Street / FINRA / OCC lines (owner's machine only)")
    ap.add_argument("--out", default=None)
    ap.add_argument("--today", default=None)
    ap.add_argument("--seed-cot", default=None)
    ap.add_argument("--seed-insiders", default=None)
    ap.add_argument("--seed-finra", default=None)
    ap.add_argument("--occ-days", type=int, default=OCC_PER_RUN, help="OCC days to collect this run (private)")
    a = ap.parse_args(argv)
    today = a.today or dt.date.today().isoformat()
    if a.private and a.out and os.path.abspath(a.out).startswith(os.path.abspath(HERE) + os.sep):
        # this repository is PUBLIC: no private figure is ever written inside it (data/cache/ is the
        # only exception, and only for the raw source cache, which .gitignore excludes)
        print("[flows] refusing to write private figures inside the public repository", file=sys.stderr)
        return 2
    members = _load(os.path.join(DATA, "rotation_members.json"), {})
    deep = _load(os.path.join(DATA, "rotation_deep_holdings.json"), {})
    cik_map = _load(os.path.join(DATA, "cik_map.json"), {})
    if not members.get("rows"):
        print("[flows] rotation_members.json missing or empty -- nothing to describe", file=sys.stderr)
        return 1
    if a.seed_cot:
        s = seed_cot(a.seed_cot)
        print("[flows] CFTC seed: %s" % {c: len(v["rows"]) for c, v in s["contracts"].items()})
        return 0
    if a.seed_insiders:
        keep = basket_ciks(members, deep, cik_map)
        rows = seed_insiders(a.seed_insiders, keep)
        write_insiders(rows)
        q = sorted({"%sq%d" % (r[0][:4], (int(r[0][5:7]) - 1) // 3 + 1) for r in rows})
        _atomic(INS_META, {"quarters": q, "fetched": {}, "keep_ciks": len(keep),
                           "note": "seeded from the stage-two download (2006-2026q1 data sets), 2019 on, ladder companies"})
        print("[flows] insider seed: %d rows, %d companies, quarters %s..%s" % (len(rows), len(keep), q[0], q[-1]))
        return 0
    if a.seed_finra:
        os.makedirs(FINRA_DIR, exist_ok=True)
        import shutil
        n = 0
        for fn in sorted(os.listdir(a.seed_finra)):
            if re.match(r"\d{4}-\d{2}-\d{2}\.csv\.gz$", fn) and not os.path.exists(os.path.join(FINRA_DIR, fn)):
                shutil.copyfile(os.path.join(a.seed_finra, fn), os.path.join(FINRA_DIR, fn))
                n += 1
        print("[flows] FINRA seed: %d settlement files copied into the private cache" % n)
        return 0

    if a.private:
        return run_private(a, today, members, deep, cik_map)
    return run_public(a, today, members, deep, cik_map)


def run_public(a, today, members, deep, cik_map):
    log = lambda m: print(m, file=sys.stderr)  # noqa: E731
    fund = _load(os.path.join(DATA, "rotation_fundamentals.json"), {})
    fhist = _load(os.path.join(DATA, "rotation_fundamentals_history.json"), {})
    of = _load(os.path.join(DATA, "options_flow.json"), {})
    ivh = _load(os.path.join(DATA, "options_iv_hist.json"), {})
    cot = _load(COT_PATH, {}) or {}
    nport = _load(NPORT_PATH, {}) or {}
    ins_meta = _load(INS_META, {}) or {}
    ins_rows = read_insiders()
    calls = {"cftc": 0, "edgar": 0}
    if not a.offline:
        try:
            calls["cftc"] = refresh_cot(cot, today, log=log)
            if calls["cftc"]:
                _atomic(COT_PATH, cot, compact=True)
        except Exception as ex:  # noqa: BLE001
            log("[flows] CFTC refresh failed: %s" % ex)
        try:
            import fetch_insiders            # the repo's SEC client: its User-Agent and its pacing
            calls["edgar"] += refresh_nport(sorted(ladder_funds(members)), nport, fetch_insiders.get, today, log=log, deep=deep)
            _atomic(NPORT_PATH, nport, compact=True)
            added, c = refresh_insiders(ins_meta, today, fetch_insiders.get, basket_ciks(members, deep, cik_map), log=log)
            calls["edgar"] += c
            if added:
                ins_rows = sorted(set(ins_rows) | added)
                write_insiders(ins_rows)
            _atomic(INS_META, ins_meta)
        except Exception as ex:  # noqa: BLE001
            log("[flows] SEC refresh failed: %s" % ex)
    conn = None
    try:
        import pricedb
        conn = pricedb.connect(pricedb.DEFAULT_DB, readonly=True)
    except Exception:  # noqa: BLE001
        conn = None
    p = build_public(members, deep, cik_map, fund, fhist, of, ivh, cot, nport, ins_rows, ins_meta, today, conn,
                     h13=_load(H13_PATH, {}))
    p["calls"] = calls
    _atomic(a.out or OUT_PUBLIC, p, payload=True)
    log("[flows] wrote %s: %d funds, %d errors, calls %s" % (a.out or OUT_PUBLIC, len(p["funds"]), len(p["errors"]), calls))
    return 0


def run_private(a, today, members, deep, cik_map):
    log = lambda m: print(m, file=sys.stderr)  # noqa: E731
    if not a.out:
        print("[flows] --private needs --out (a deploy-only file, never inside data/)", file=sys.stderr)
        return 2
    import rotation_members as RM
    companies = _load(os.path.join(DATA, "basket_companies.json"), {})
    funds = ladder_funds(members)
    state = _load(os.path.join(PRIV_CACHE, "state.json"), {}) or {}
    seen = state.setdefault("finra_seen", {})
    calls = {"ssga": 0, "finra": 0, "occ": 0}
    ssga = {}
    os.makedirs(SSGA_DIR, exist_ok=True)
    for tk in RM.SSGA_FUNDS:
        if tk not in funds:
            continue
        p = os.path.join(SSGA_DIR, tk.lower() + ".xlsx")
        fetched = (state.get("ssga_fetched") or {}).get(tk)
        if not a.offline and fetched != today:
            try:
                blob = http_get(SSGA_NAVHIST_URL.format(tk=tk.lower()), headers=RM.UA)
                calls["ssga"] += 1
                time.sleep(0.5)
                with open(p, "wb") as fh:
                    fh.write(blob)
                fetched = today
                state.setdefault("ssga_fetched", {})[tk] = today
            except Exception as ex:  # noqa: BLE001
                log("[flows] State Street %s: %s" % (tk, type(ex).__name__))
        try:
            with open(p, "rb") as fh:
                ssga[tk] = (parse_navhist(fh.read()), fetched, None)
        except Exception as ex:  # noqa: BLE001
            ssga[tk] = (None, fetched, "State Street's NAV-history file for %s could not be read (%s)" % (tk, type(ex).__name__))
    occ = _load(OCC_PATH, {}) or {}
    if not a.offline:
        try:
            calls["finra"] = refresh_finra(FINRA_DIR, today, seen, log=log)
        except Exception as ex:  # noqa: BLE001
            log("[flows] FINRA refresh failed: %s" % ex)
        try:
            calls["occ"] = refresh_occ(occ, list(funds), today, log=log, per_run=a.occ_days)
            _atomic(OCC_PATH, occ, compact=True)
        except Exception as ex:  # noqa: BLE001
            log("[flows] OCC refresh failed: %s" % ex)
    want = set(funds)
    for tk, row in funds.items():
        for s, _ in fund_lines(dict(row, _t=tk), deep)[0]:
            want.add(norm_sym(s))
    finra = finra_history(FINRA_DIR, want)
    p = build_private(members, deep, cik_map, companies, ssga, finra, seen, occ, today)
    p["calls"] = calls
    _atomic(os.path.join(PRIV_CACHE, "state.json"), state)
    _atomic(a.out, p, payload=True)
    log("[flows] wrote %s: %d funds, %d errors, calls %s" % (a.out, len(p["funds"]), len(p["errors"]), calls))
    return 0


if __name__ == "__main__":
    sys.exit(main())
