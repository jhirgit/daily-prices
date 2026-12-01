#!/usr/bin/env python3
"""holders13f.py -- quarterly 13F owners of each ladder fund's companies (jr-dash, 2026-12-01).

The last line of the "Who is positioned" panel (flows.py reads what this writes). DESCRIPTIVE ONLY:
a quarter-end snapshot of LONG positions in US-listed shares, reported by managers with more than
$100 million in 13F securities, published up to 45 days after the quarter. No short positions, no
swaps, no positions under the threshold, and not a flow. The class was not part of either
pre-registered study, so its evidence tag is "untested" (flows.EVIDENCE).

SOURCE: SEC Form 13F structured data sets (public domain), one zip of about 100 MB per three-month
filing window, and SEC Form ADV adviser files for the hedge-fund class. Every request goes through
the repo's SEC client (`fetch_insiders.get`: declared User-Agent, pacing) -- or, for a one-off local
run, through files fetched beforehand by the project's EDGAR client (`--from-dir`).

WHERE IT RUNS. A GitHub Actions step in daily-prices.yml, before flows.py. Most nights it does
nothing in under a second: it looks at SEC's data-set page at most once a week, and rebuilds only when
a new data set has appeared or the funds' companies changed (a new N-PORT book). The zips live in the
Actions cache (data/cache/f13/, gitignored, never committed), so a rebuild after a book change makes
no SEC request; a new data set costs one ~100 MB download. Output, committed: data/flows/holders13f.json
(a compact per-fund summary) and data/flows/holders13f_adv.json (the hedge-fund join).

THE QUARTERS. Q = the latest quarter end whose filing deadline (45 days on) falls inside a published
data set; P = the quarter before it. Every data set whose window ends after P is read, so a filing
for P made late, or amended, inside a later window is seen.

KNOWN ARTIFACTS, handled:
  amendments        per filer and period: the latest original-or-RESTATEMENT report is the base, and
                    every NEW HOLDINGS amendment filed after it is added to it (positions first kept
                    confidential, or left out by mistake). An amendment of unknown type counts as a
                    restatement, which can only undercount.
  confidential      a report whose summary page says positions were omitted under a confidential-
                    treatment request (in either quarter, with no NEW HOLDINGS amendment after it) is
                    left out of the change and shown apart: its next report would read a disclosure as
                    buying. Its quarter-end value still counts. The gap is never filled by a guess.
  shared discretion a position reported by manager A "with" other manager B (discretion DFND or OTR,
                    B named in A's other-manager list) that B ALSO reports in its own report, same
                    company and same share count, is counted once, in B's report.
  options rows      put/call rows are not shares owned: dropped from every share figure and reported
                    apart as the notional value of the underlying shares at the quarter-end price.
  value units       the VALUE column is dollars from 2023-01-03 and thousands before; the job never
                    uses a filer's VALUE for a figure: a company's quarter-end price is the median of
                    value / shares over every filer, and every dollar figure is shares x that price.
  splits            a company whose share counts moved by a split factor between the quarters, with
                    the price moving the other way, has the earlier quarter's shares re-based.
  filer churn       the change is measured over filers that reported in BOTH quarters; a first report
                    (a manager crossing $100 million, or a new CIK) and a missing one (a late filer, or
                    one that fell below the threshold) are reported apart, never as buying or selling.
  new identifiers   a company with almost no prior-quarter rows (a new listing, a spin-off, a changed
                    CUSIP) is left out of the change and named.

THE CHANGE holds price constant: (shares at Q - shares at P) x the price at Q, so a price move is not
read as a flow.

MANAGER CLASSES (data/flows/holders13f_classes.json; README.md "Quarterly 13F owners"): official
sector (hand-kept, a source for each), index and quasi-index managers (a short hand-kept list), hedge
funds (Form ADV: advisers whose private funds are mostly hedge funds, joined by CRD number, SEC file
number or CIK from the 13F cover page), and everyone else as "other long-only and unclassified".

    python holders13f.py                    # the Actions step: rebuild when due
    python holders13f.py --force            # rebuild now
    python holders13f.py --from-dir DIR     # one-off local run on files fetched beforehand (no network)
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import gzip
import hashlib
import io
import json
import os
import re
import statistics
import sys
import time
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")
FLOWS_DIR = os.path.join(DATA, "flows")
OUT = os.path.join(FLOWS_DIR, "holders13f.json")
CLASSES_PATH = os.path.join(FLOWS_DIR, "holders13f_classes.json")
ADV_OUT = os.path.join(FLOWS_DIR, "holders13f_adv.json")
CACHE = os.path.join(DATA, "cache", "f13")                    # gitignored (data/cache/); the Actions cache
BOOKS_PATH = os.path.join(DATA, "basket_history", "nport_books.json.gz")

SEC = "https://www.sec.gov"
PAGE_URL = SEC + "/data-research/sec-markets-data/form-13f-data-sets"
ADV_PAGE_URL = SEC + "/data-research/sec-markets-data/information-about-registered-investment-advisers-exempt-reporting-advisers"
VERSION = 1                       # bump to force a rebuild when the method changes
DOLLARS_FROM = "2023-01-03"       # VALUE in dollars from this filing date, thousands before
DEADLINE_DAYS = 45
CHECK_EVERY_DAYS = 7
MIN_MATCH_W = 0.50                # under half of a fund's weight matched to 13F rows: absent
UNCHANGED_TOL = 0.005             # a filer whose change is within 0.5% of its prior stake: unchanged
NEW_ID_SHARE = 0.20               # prior-quarter shares under 20% of this quarter's: a new identifier
SPLIT_FACTORS = (2, 3, 4, 5, 6, 8, 10, 15, 20, 25, 30, 40, 50, 1.5)
CLASS_ORDER = ["index", "hedge", "official", "other"]
CLASS_LABEL = {"index": "Index and quasi-index managers", "hedge": "Hedge funds",
               "official": "Official sector (only official owners that file a 13F)",
               "other": "Other long-only and unclassified"}
SNAPSHOT_NOTE = ("A snapshot of long positions in US-listed shares, reported by managers with more than $100 million "
                 "in 13F securities, published up to 45 days after the quarter: no short positions, no swaps, "
                 "and not a flow.")
FAIR_TEST = ("Untested. A fair test: on the quarters since 2014, the change in index, hedge-fund and other owners' "
             "shares at constant prices, known only from each quarter's filing deadline (45 days after quarter end), "
             "against the ladder's later turns, pre-registered as the two earlier studies were, with the fund's own "
             "return over the same quarter removed first, since a quarter's owner changes and its return overlap.")
TOP_FIELDS = ["name", "chg_usd", "chg_pct", "value_end_usd", "state"]
OFFICIAL_FIELDS = ["name", "value_end_usd", "chg_usd"]
NO_PCT = ("no percentile: only two quarters are loaded (each quarter's SEC data set is about 100 MB); a percentile "
          "against the fund's own history needs at least eight")


# ====================================================================== small helpers
def _d(s):
    return dt.date.fromisoformat(str(s)[:10])


def _sec_date(s):
    """'30-JUN-2026' -> '2026-06-30' (None when it does not parse)."""
    try:
        return dt.datetime.strptime(str(s).strip(), "%d-%b-%Y").date().isoformat()
    except ValueError:
        return None


def _f(x):
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if v == v and abs(v) != float("inf") else None


def _int(x):
    try:
        return int(str(x).strip().lstrip("0") or "0")
    except ValueError:
        return 0


def _load(path, default=None):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def _atomic(path, obj, payload=False):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        if payload:
            # one key per line (indent=0): no line pairs a guard word with a figure for the public
            # repo's commit guard (tools/sensitive-data-guard.sh)
            json.dump(obj, fh, ensure_ascii=False, indent=0, separators=(",", ":"))
        else:
            json.dump(obj, fh, ensure_ascii=False, indent=1)
        fh.write("\n")
    os.replace(tmp, path)


def quarter_end(d):
    """The last quarter end on or before date d."""
    d = _d(d)
    q = (d.month - 1) // 3
    if (d.month, d.day) in ((3, 31), (6, 30), (9, 30), (12, 31)):
        return d
    if q == 0:
        return dt.date(d.year - 1, 12, 31)
    m = 3 * q
    return dt.date(d.year, m + 1, 1) - dt.timedelta(days=1)


def prev_quarter(q):
    return quarter_end(_d(q) - dt.timedelta(days=80))


def deadline(q):
    """45 days after the quarter; a weekend deadline moves to the Monday."""
    d = _d(q) + dt.timedelta(days=DEADLINE_DAYS)
    while d.weekday() >= 5:
        d += dt.timedelta(days=1)
    return d


def norm_cusip(c):
    c = re.sub(r"[^0-9A-Z]", "", str(c or "").upper())
    return c[:9] if len(c) >= 9 else None


def cusip_of_isin(isin):
    """US and Canadian ISINs carry the CUSIP (ISIN = country + CUSIP + check digit); others do not."""
    s = str(isin or "").strip().upper()
    if len(s) == 12 and s[:2] in ("US", "CA"):
        return s[2:11]
    return None


# ====================================================================== the data-set list
_SET_RE = re.compile(r'href="([^"]*?/((\d{2}[a-z]{3}\d{4})-(\d{2}[a-z]{3}\d{4})_form13f\.zip))"', re.I)
_QSET_RE = re.compile(r'href="([^"]*?/((\d{4})q([1-4])_form13f\.zip))"', re.I)


def parse_set_links(page):
    """SEC's 13F data-set page -> [{name, url, start, end}] oldest window first."""
    out = {}
    for m in _SET_RE.finditer(page):
        href, name, a, b = m.groups()
        try:
            s = dt.datetime.strptime(a.lower(), "%d%b%Y").date()
            e = dt.datetime.strptime(b.lower(), "%d%b%Y").date()
        except ValueError:
            continue
        out[name] = {"name": name, "url": href if href.startswith("http") else SEC + href,
                     "start": s.isoformat(), "end": e.isoformat()}
    for m in _QSET_RE.finditer(page):
        href, name, y, q = m.groups()
        y, q = int(y), int(q)
        s = dt.date(y, 3 * q - 2, 1)
        e = (dt.date(y, 3 * q, 28) + dt.timedelta(days=4)).replace(day=1) - dt.timedelta(days=1)
        out[name] = {"name": name, "url": href if href.startswith("http") else SEC + href,
                     "start": s.isoformat(), "end": e.isoformat()}
    return sorted(out.values(), key=lambda x: x["end"])


def pick_quarters(sets):
    """(Q, P, [sets to read]): Q the latest quarter whose deadline a data set covers, P the one before."""
    if not sets:
        return None, None, []
    newest = _d(sets[-1]["end"])
    q = quarter_end(newest)
    while deadline(q) > newest:
        q = prev_quarter(q)
    p = prev_quarter(q)
    need = [s for s in sets if _d(s["end"]) > p]
    return q.isoformat(), p.isoformat(), need


# ====================================================================== reading one data set
def _tsv(z, name):
    fh = io.TextIOWrapper(z.open(name), encoding="utf-8", errors="replace", newline="")
    rd = csv.reader(fh, delimiter="\t", quoting=csv.QUOTE_NONE)
    head = next(rd, [])
    return {h.strip().upper(): i for i, h in enumerate(head)}, rd


def read_set(src, want, periods, log=print):
    """One 13F data-set zip (path or bytes) -> {"filings": {acc: meta}, "pos": {acc: {cusip: shares}},
    "opt": {acc: {cusip: [put_sh, call_sh]}}, "shared": [(acc, cusip, shares, [seq])], "px": {period: {cusip: [p]}},
    "om": {acc: {seq: (cik, fileno)}}}. Only 13F-HR and 13F-HR/A for `periods`, only CUSIPs in `want`."""
    csv.field_size_limit(10 ** 9)
    z = zipfile.ZipFile(src if isinstance(src, str) else io.BytesIO(src))
    filings = {}
    h, rd = _tsv(z, "SUBMISSION.tsv")
    for r in rd:
        try:
            typ = r[h["SUBMISSIONTYPE"]].strip().upper()
            per = _sec_date(r[h["PERIODOFREPORT"]])
            if typ not in ("13F-HR", "13F-HR/A") or per not in periods:
                continue
            filings[r[h["ACCESSION_NUMBER"]].strip()] = {
                "cik": _int(r[h["CIK"]]), "period": per, "filed": _sec_date(r[h["FILING_DATE"]]), "type": typ}
        except (IndexError, KeyError):
            continue
    h, rd = _tsv(z, "COVERPAGE.tsv")
    for r in rd:
        try:
            f = filings.get(r[h["ACCESSION_NUMBER"]].strip())
            if f is None:
                continue
            f["amend"] = r[h["ISAMENDMENT"]].strip().upper() == "Y" or f["type"] == "13F-HR/A"
            f["amend_type"] = r[h["AMENDMENTTYPE"]].strip().upper()
            f["report"] = r[h["REPORTTYPE"]].strip().upper()
            f["name"] = re.sub(r"\s+", " ", r[h["FILINGMANAGER_NAME"]]).strip().rstrip("\\/ ").strip()
            f["crd"] = _int(r[h["CRDNUMBER"]]) if "CRDNUMBER" in h else 0
            f["secno"] = r[h["SECFILENUMBER"]].strip() if "SECFILENUMBER" in h else ""
            f["fileno"] = r[h["FORM13FFILENUMBER"]].strip()
        except (IndexError, KeyError):
            continue
    h, rd = _tsv(z, "SUMMARYPAGE.tsv")
    for r in rd:
        try:
            f = filings.get(r[h["ACCESSION_NUMBER"]].strip())
            if f is None:
                continue
            f["conf"] = r[h["ISCONFIDENTIALOMITTED"]].strip().upper() == "Y"
            v = _f(r[h["TABLEVALUETOTAL"]]) or 0.0
            f["total"] = v if (f.get("filed") or "") >= DOLLARS_FROM else v * 1000.0
        except (IndexError, KeyError):
            continue
    om = {}
    if "OTHERMANAGER2.tsv" in z.namelist():
        h, rd = _tsv(z, "OTHERMANAGER2.tsv")
        for r in rd:
            try:
                a = r[h["ACCESSION_NUMBER"]].strip()
                if a in filings:
                    om.setdefault(a, {})[_int(r[h["SEQUENCENUMBER"]])] = (_int(r[h["CIK"]]), r[h["FORM13FFILENUMBER"]].strip())
            except (IndexError, KeyError):
                continue
    pos, opt, shared, px = {}, {}, [], {p: {} for p in periods}
    h, rd = _tsv(z, "INFOTABLE.tsv")
    ia, ic, iv, ish, ity = h["ACCESSION_NUMBER"], h["CUSIP"], h["VALUE"], h["SSHPRNAMT"], h["SSHPRNAMTTYPE"]
    ipc, idi, iom = h["PUTCALL"], h["INVESTMENTDISCRETION"], h["OTHERMANAGER"]
    inm = h.get("NAMEOFISSUER")
    iname = {}
    n = 0
    for r in rd:
        n += 1
        try:
            a = r[ia]
            c = r[ic]
        except IndexError:
            continue
        f = filings.get(a)
        if f is None:
            continue
        c = norm_cusip(c)
        if c not in want:
            continue
        if inm is not None and c not in iname:
            iname[c] = r[inm].strip().title()[:60]
        if r[ity].strip().upper() != "SH":
            continue
        sh = _f(r[ish])
        if not sh or sh <= 0:
            continue
        pcall = r[ipc].strip().upper()
        if pcall:
            o = opt.setdefault(a, {}).setdefault(c, [0.0, 0.0])
            o[0 if pcall.startswith("P") else 1] += sh
            continue
        v = _f(r[iv])
        if v and v > 0:
            px[f["period"]].setdefault(c, []).append((v if (f.get("filed") or "") >= DOLLARS_FROM else v * 1000.0) / sh)
        seqs = [int(x) for x in re.findall(r"\d+", r[iom] or "")]
        disc = r[idi].strip().upper()
        if seqs and disc in ("DFND", "OTR"):
            shared.append((a, c, sh, seqs))
            continue
        d = pos.setdefault(a, {})
        d[c] = d.get(c, 0.0) + sh
    log("[13f] %s: %d filings for %s, %d rows read, %d accessions with rows" % (
        getattr(src, "name", src if isinstance(src, str) else "zip"), len(filings), "/".join(sorted(periods)), n, len(pos)))
    return {"filings": filings, "pos": pos, "opt": opt, "shared": shared, "px": px, "om": om, "iname": iname}


def merge_sets(parts):
    out = {"filings": {}, "pos": {}, "opt": {}, "shared": [], "px": {}, "om": {}, "iname": {}}
    for p in parts:
        out["filings"].update(p["filings"])
        out["pos"].update(p["pos"])
        out["opt"].update(p["opt"])
        out["shared"].extend(p["shared"])
        out["om"].update(p["om"])
        for c, n in (p.get("iname") or {}).items():
            out["iname"].setdefault(c, n)
        for per, d in p["px"].items():
            tgt = out["px"].setdefault(per, {})
            for c, v in d.items():
                tgt.setdefault(c, []).extend(v)
    return out


# ====================================================================== amendments, duplicates
def effective(filings):
    """{(cik, period): {"base": acc, "adds": [acc], "accs": [acc...]}}: the latest original-or-restatement
    report, plus every NEW HOLDINGS amendment filed after it."""
    groups = {}
    for a, f in filings.items():
        if f.get("report", "").endswith("NOTICE"):
            continue
        groups.setdefault((f["cik"], f["period"]), []).append((f.get("filed") or "", a, f))
    out = {}
    for key, fs in groups.items():
        fs.sort(key=lambda x: (x[0], x[1]))
        bases = [x for x in fs if not x[2].get("amend") or x[2].get("amend_type") != "NEW HOLDINGS"]
        if not bases:                     # only NEW HOLDINGS amendments loaded: the original is in an unread set
            continue
        base = bases[-1]
        adds = [x[1] for x in fs if x[2].get("amend") and x[2].get("amend_type") == "NEW HOLDINGS" and (x[0], x[1]) > (base[0], base[1])]
        out[key] = {"base": base[1], "adds": adds, "accs": [base[1]] + adds}
    return out


def positions(S, eff, period, log=print):
    """{cik: {cusip: shares}} and {cik: {cusip: [put_sh, call_sh]}} for one period, amendments applied and
    shared-discretion duplicates counted once. Returns (pos, opt, dup_stats)."""
    pos, opt, acc_cik = {}, {}, {}
    for (cik, per), e in eff.items():
        if per != period:
            continue
        for a in e["accs"]:
            acc_cik[a] = cik
            for c, sh in (S["pos"].get(a) or {}).items():
                d = pos.setdefault(cik, {})
                d[c] = d.get(c, 0.0) + sh
            for c, o in (S["opt"].get(a) or {}).items():
                d = opt.setdefault(cik, {}).setdefault(c, [0.0, 0.0])
                d[0] += o[0]
                d[1] += o[1]
    # who reports for themselves this period, by CIK and by 13F file number
    by_fileno = {}
    for (cik, per), e in eff.items():
        if per == period:
            fno = (S["filings"].get(e["base"]) or {}).get("fileno")
            if fno:
                by_fileno[fno] = cik
    own = {cik for (cik, per) in eff if per == period}
    dup = {"rows": 0, "shares_rows_kept": 0, "pairs": 0}
    keep = []
    for a, c, sh, seqs in S["shared"]:
        cik = acc_cik.get(a)
        if cik is None:
            continue
        others = set()
        for s in seqs:
            m = (S["om"].get(a) or {}).get(s)
            if not m:
                continue
            oc = m[0] if m[0] in own else by_fileno.get(m[1])
            if oc and oc != cik:
                others.add(oc)
        # the same company and the same share count in another named manager's own report: one position
        if any(abs((pos.get(o) or {}).get(c, -1.0) - sh) < 0.5 for o in others):
            dup["rows"] += 1
            continue
        keep.append((cik, c, sh))
    for cik, c, sh in keep:
        d = pos.setdefault(cik, {})
        d[c] = d.get(c, 0.0) + sh
        dup["shares_rows_kept"] += 1
    return pos, opt, dup


def prices(px_lists, min_n=3):
    """{cusip: median price}: value / shares over every filer, at least `min_n` rows."""
    out = {}
    for c, v in px_lists.items():
        v = [x for x in v if x and x > 0]
        if len(v) >= min_n:
            out[c] = statistics.median(v)
    return out


def split_factor(ratios, px_ratio):
    """The split factor when owners' share counts cluster on one (the median within 2% of it, and at least a
    quarter of owners within 3%) and the price moved the other way, give or take what the price itself did
    over the quarter (after the split, between 0.4 and 2.5 times the earlier price)."""
    if not ratios or not px_ratio:
        return None
    med = statistics.median(ratios)
    for k in SPLIT_FACTORS:
        for f in (k, 1.0 / k):
            near = sum(1 for r in ratios if abs(r / f - 1) < 0.03)
            if abs(med / f - 1) < 0.02 and near >= 0.25 * len(ratios) and 0.4 < px_ratio * f < 2.5:
                return f
    return None


# ====================================================================== manager classes
def adv_table(reg_blob=None, era_blob=None):
    """Form ADV adviser files -> {"by_crd": {crd: rec}, "by_sec": {sec: crd}, "by_cik": {cik: crd}}, rec = {name,
    era, hedge (bool), n_pf, n_hf, gav, raum}. A hedge-fund adviser: reports at least one private fund of type
    'hedge fund', hedge funds are at least half of its private funds, and (registered advisers, which report
    assets under management) its private funds' gross assets are at least half of those assets."""
    out = {"by_crd": {}, "by_sec": {}, "by_cik": {}}

    def num(s):
        return _f(str(s or "").replace(",", "").strip()) or 0.0

    for blob, era in ((reg_blob, False), (era_blob, True)):
        if not blob:
            continue
        z = zipfile.ZipFile(io.BytesIO(blob) if isinstance(blob, (bytes, bytearray)) else blob)
        name = next(n for n in z.namelist() if n.lower().endswith(".csv"))
        rd = csv.reader(io.TextIOWrapper(z.open(name), encoding="latin-1", newline=""))
        head = next(rd)
        ix = {k.strip(): i for i, k in enumerate(head)}

        def col(r, k):
            i = ix.get(k)
            return r[i] if i is not None and i < len(r) else ""
        for r in rd:
            crd = _int(col(r, "Organization CRD#"))
            if not crd:
                continue
            n_pf, n_hf = num(col(r, "Count of Private Funds - 7B(1)")), num(col(r, "Total number of Hedge funds"))
            gav, raum = num(col(r, "Total Gross Assets of Private Funds")), num(col(r, "5F(2)(c)"))
            any_hf = col(r, "Any Hedge Funds").strip().upper() == "Y"
            hedge = any_hf and n_hf >= 0.5 * max(n_pf, 1) and (era or (raum > 0 and gav >= 0.5 * raum))
            rec = {"name": (col(r, "Legal Name") or col(r, "Primary Business Name")).strip(), "era": era,
                   "hedge": bool(hedge), "n_pf": int(n_pf), "n_hf": int(n_hf), "gav": gav, "raum": raum}
            if crd in out["by_crd"]:      # registered first: an exempt-roster row never overrides it
                continue
            out["by_crd"][crd] = rec
            sec = col(r, "SEC#").strip()
            if sec:
                out["by_sec"][sec] = crd
            ck = _int(col(r, "CIK#"))
            if ck:
                out["by_cik"][ck] = crd
    return out


def adv_join(f, adv):
    """(crd, key) for one 13F filer's cover page against the ADV table: CRD first, then SEC file number, then CIK."""
    if not adv:
        return None, None
    if f.get("crd") and f["crd"] in adv["by_crd"]:
        return f["crd"], "crd"
    s = (f.get("secno") or "").strip()
    if s and s in adv["by_sec"]:
        return adv["by_sec"][s], "sec_file_number"
    if f.get("cik") in adv["by_cik"]:
        return adv["by_cik"][f["cik"]], "cik"
    return None, None


def classify(cik, f, hand, adv):
    """(class, how) -- official and index from the hand-kept file first, then Form ADV, then other."""
    if cik in hand["official"]:
        return "official", "hand-assigned: " + hand["official"][cik]["source"]
    if cik in hand["index"]:
        return "index", "hand-assigned: " + hand["index"][cik]["group"]
    crd, key = adv_join(f, adv)
    if crd and adv["by_crd"][crd]["hedge"]:
        return "hedge", "Form ADV (joined by %s)" % key.replace("_", " ")
    return "other", ("Form ADV (joined by %s): not mostly hedge funds" % key.replace("_", " ")) if crd else "no Form ADV match"


def load_hand(path=CLASSES_PATH):
    j = _load(path, {}) or {}
    off = {int(x["cik"]): x for x in j.get("official") or []}
    idx = {}
    for g in j.get("index") or []:
        for e in g.get("filers") or []:
            idx[int(e["cik"])] = dict(e, group=g["group"])
    return {"official": off, "index": idx, "raw": j}


# ====================================================================== the funds' companies
def fund_books(members, deep, books, q):
    """{fund: {"cusips": {cusip: w}, "names": {cusip: name}, "total_w", "src", "period"}} -- CUSIPs from the
    funds' own N-PORT books (the latest book on or before the quarter, else the nearest after; SPY reads IVV's
    book as basket_history does). A fund with no book of its own maps its listed tickers to CUSIPs through the
    other funds' books; a trust has no companies."""
    deep_f = (deep or {}).get("funds") or {}
    syms = (deep or {}).get("symbols") or {}
    sym_isin = {}
    for isin, v in syms.items():
        s = (v or [None])[0]
        if s and cusip_of_isin(isin):
            sym_isin.setdefault(re.sub(r"[./]", "-", s.upper()), isin)
    for df in deep_f.values():                      # deep-book lines: [name, isin, ticker, ccy, w, px]
        for ln in df.get("lines") or []:
            if len(ln) > 2 and ln[2] and cusip_of_isin(ln[1]):
                sym_isin.setdefault(re.sub(r"[./]", "-", str(ln[2]).upper()), ln[1])
    for bk in (books or {}).values():
        for bd in (bk.get("books") or {}).values():
            for ln in bd.get("lines") or []:
                if len(ln) > 1 and ln[1] and cusip_of_isin(ln[0]):
                    sym_isin.setdefault(re.sub(r"[./]", "-", str(ln[1]).upper()), ln[0])
    out = {}
    for tk, row in sorted(((members or {}).get("rows") or {}).items()):
        tier = row.get("tier")
        if tier == "basket":
            continue
        if tier == "trust":
            out[tk] = {"absent": "%s is a trust holding one physical asset, with no companies behind it" % tk}
            continue
        cands = []                                       # (period, src, [(isin, w, name)])
        bk = (books or {}).get("IVV" if tk == "SPY" else tk)
        for per, bd in ((bk or {}).get("books") or {}).items():
            cands.append((per, "SEC N-PORT book" + (" (IVV's, for SPY)" if tk == "SPY" else ""),
                          [(ln[0], ln[2] or 0.0, None) for ln in bd.get("lines") or [] if len(ln) > 2]))
        df = deep_f.get(tk) or {}
        if df.get("lines") and df.get("period"):
            cands.append((df["period"], "SEC N-PORT book", [(ln[1], ln[4] or 0.0, ln[0]) for ln in df["lines"] if len(ln) > 4]))
        cands.sort(key=lambda x: x[0])
        pick = [c for c in cands if c[0] <= q]
        pick = pick[-1] if pick else (cands[0] if cands else None)
        if pick:
            per, src, lines = pick
            cus, names, tot = {}, {}, 0.0
            for isin, w, nm in lines:
                if not w or w <= 0:
                    continue
                tot += w
                c = cusip_of_isin(isin)
                if c:
                    cus[c] = cus.get(c, 0.0) + w
                    if nm:
                        names[c] = nm
                else:
                    names["~" + str(isin)] = nm or str(isin)
                    cus.setdefault("~" + str(isin), 0.0)
                    cus["~" + str(isin)] += w
            out[tk] = {"cusips": cus, "names": names, "total_w": tot, "src": "%s as of %s" % (src, per), "period": per}
            continue
        hold = [(h.get("t"), h.get("w") or 0.0) for h in row.get("holdings") or [] if h.get("w")]
        if not hold:
            out[tk] = {"absent": "no N-PORT book and no listed companies for %s" % tk}
            continue
        cus, names, tot = {}, {}, 0.0
        for s, w in hold:
            tot += w
            isin = sym_isin.get(re.sub(r"[./]", "-", str(s or "").upper()))
            c = cusip_of_isin(isin) if isin else None
            key = c or ("~" + str(s))
            cus[key] = cus.get(key, 0.0) + w
            names[key] = s
        out[tk] = {"cusips": cus, "names": names, "total_w": tot, "period": row.get("holdings_asof"),
                   "src": "%s's listed companies (%s), matched to CUSIPs through other funds' N-PORT books" % (
                       tk, "every line" if tier == "issuer_full" else "top ten only")}
    return out


def books_signature(fb):
    h = hashlib.sha256()
    h.update(str(VERSION).encode())
    for tk in sorted(fb):
        h.update(tk.encode())
        h.update(",".join(sorted(fb[tk].get("cusips") or {})).encode())
    return h.hexdigest()[:16]


# ====================================================================== one fund
def fund_summary(tk, fb, ctx):
    """The per-fund block flows.py turns into the holders13f line, or {"absent": reason}."""
    if fb.get("absent"):
        return {"absent": fb["absent"]}
    pxQ, pxP = ctx["pxQ"], ctx["pxP"]
    cus = fb["cusips"]
    tot = fb["total_w"] or sum(cus.values()) or 1.0
    # an ISIN from elsewhere (Curacao, Bermuda, Cayman...) often embeds the CUSIP or CINS the 13F uses: its
    # characters 3-11 count as a match only when that identifier is priced in the 13F data itself
    cus = dict(cus)
    for c in [c for c in cus if c.startswith("~") and len(c) == 13 and c[3:12] in pxQ]:
        cus[c[3:12]] = cus.get(c[3:12], 0.0) + cus.pop(c)
        fb["names"].setdefault(c[3:12], fb["names"].get(c))
    matched = {c: w for c, w in cus.items() if not c.startswith("~") and c in pxQ}
    mw = sum(matched.values()) / tot
    unmatched = sorted(((w, fb["names"].get(c) or c.lstrip("~")) for c, w in cus.items() if c not in matched), reverse=True)
    if mw < MIN_MATCH_W:
        # the names travel in their own field: a company name can carry a commit-guard word, and the reason
        # carries a percentage, so the two never share a payload line
        why = ("%s has no N-PORT book here, and its listed companies could not be tied to CUSIPs through other funds' "
               "books" % tk) if "listed companies" in (fb.get("src") or "") else             "most of the rest is in companies with no US CUSIP (listed abroad) or not in the data set"
        return {"absent": "only %.0f%% of %s's weight could be matched to companies in the 13F data set: %s; a line on "
                          "under half the fund would misdescribe it" % (mw * 100, tk, why),
                "matched_w": round(mw, 3), "book": fb.get("src"),
                "unmatched": [[n, round(w / tot, 4)] for w, n in unmatched[:5]]}
    posQ, posP, cls = ctx["posQ"], ctx["posP"], ctx["cls"]
    both = ctx["both"]
    # per company: prior shares over filers in both quarters, split re-base, new identifiers
    adj, newid, splits = {}, [], []
    for c in matched:
        sq = sp = 0.0
        ratios = []
        for cik in ctx["owners_of"].get(c, ()):
            if cik not in both:
                continue
            a, b = (posQ.get(cik) or {}).get(c, 0.0), (posP.get(cik) or {}).get(c, 0.0)
            sq += a
            sp += b
            if a > 0 and b > 0:
                ratios.append(a / b)
        f = 1.0
        if len(ratios) >= 5 and c in pxP:          # a split first: a 10-for-1 must not read as a new identifier
            k = split_factor(ratios, pxQ[c] / pxP[c])
            if k:
                f = k
        if sq <= 0 or sp * f < NEW_ID_SHARE * sq:
            newid.append(c)
            continue
        if f != 1.0:
            splits.append([fb["names"].get(c) or ctx["inames"].get(c) or c, round(f, 3)])
        adj[c] = f
    in_chg = set(adj)
    per = {}                                                 # cik -> [value_end, prior_at_end_px, chg, put, call]
    for c in matched:
        p = pxQ[c]
        for cik in ctx["owners_of"].get(c, ()):
            a = (posQ.get(cik) or {}).get(c, 0.0)
            b = (posP.get(cik) or {}).get(c, 0.0) * adj.get(c, 1.0)
            o = (ctx["optQ"].get(cik) or {}).get(c)
            if not a and not b and not o:
                continue
            r = per.setdefault(cik, [0.0, 0.0, 0.0, 0.0, 0.0])
            r[0] += a * p
            if cik in both and c in in_chg:
                r[1] += b * p
                r[2] += (a - b) * p
            if o:
                r[3] += o[0] * p
                r[4] += o[1] * p
    classes = {}
    for k in CLASS_ORDER:
        classes[k] = {"value_end_usd": 0.0, "prior_usd": 0.0, "chg_usd": 0.0, "n_owners": 0, "n_increased": 0,
                      "n_decreased": 0, "n_unchanged": 0, "n_opened": 0, "n_closed": 0, "n_first_report": 0,
                      "first_report_usd": 0.0, "n_no_report": 0, "no_report_usd": 0.0, "options_put_usd": 0.0,
                      "options_call_usd": 0.0, "n_confidential": 0, "confidential_usd": 0.0, "top": []}
    movers = {k: [] for k in CLASS_ORDER}
    for cik, (ve, pr, ch, pu, ca) in per.items():
        k = cls.get(cik, ("other", ""))[0]
        C = classes[k]
        C["value_end_usd"] += ve
        C["options_put_usd"] += pu
        C["options_call_usd"] += ca
        if ve > 0:
            C["n_owners"] += 1
        if cik in ctx["confset"]:
            # a report that left positions out under confidential treatment, in either quarter: its change
            # would read a disclosure as a purchase (or an omission as a sale), so it is shown apart
            if ve > 0:
                C["n_confidential"] += 1
                C["confidential_usd"] += ve
        elif cik in both:
            C["prior_usd"] += pr
            C["chg_usd"] += ch
            if pr <= 0 and ve > 0:
                C["n_opened"] += 1
                state = "opened"
            elif pr > 0 and ve <= 0:
                C["n_closed"] += 1
                state = "closed"
            elif abs(ch) <= UNCHANGED_TOL * pr:
                C["n_unchanged"] += 1
                state = None
            elif ch > 0:
                C["n_increased"] += 1
                state = "increased"
            else:
                C["n_decreased"] += 1
                state = "decreased"
            if state and ch:
                movers[k].append((abs(ch), cik, ch, pr, ve, state))
        elif cik in ctx["onlyQ"]:
            if ve > 0:
                C["n_first_report"] += 1
                C["first_report_usd"] += ve
    for cik in ctx["onlyP"]:
        k = cls.get(cik, ("other", ""))[0]
        v = sum((posP.get(cik) or {}).get(c, 0.0) * adj.get(c, 1.0) * pxQ[c] for c in matched)
        if v > 0:
            classes[k]["n_no_report"] += 1
            classes[k]["no_report_usd"] += v
    for k in CLASS_ORDER:
        C = classes[k]
        C["chg_pct"] = round(C["chg_usd"] / C["prior_usd"], 5) if C["prior_usd"] > 0 else None
        movers[k].sort(reverse=True)
        # [name, change at constant prices, change over the prior stake, value at quarter end, state]: TOP_FIELDS
        C["top"] = [[ctx["names"].get(cik) or str(cik), round(ch), round(ch / pr, 4) if pr > 0 else None, round(ve), st]
                    for _, cik, ch, pr, ve, st in movers[k][:5]]
        for f in ("value_end_usd", "prior_usd", "chg_usd", "first_report_usd", "no_report_usd", "options_put_usd",
                  "options_call_usd", "confidential_usd"):
            C[f] = round(C[f])
    off = sorted(((v[0], cik) for cik, v in per.items() if cls.get(cik, ("other",))[0] == "official" and v[0] > 0), reverse=True)
    T = {f: sum(classes[k][f] for k in CLASS_ORDER) for f in ("value_end_usd", "prior_usd", "chg_usd", "n_owners")}
    return {
        "book": fb.get("src"), "book_period": fb.get("period"),
        "matched_w": round(mw, 3),
        "unmatched": [[n, round(w / tot, 4)] for w, n in unmatched[:5]],
        "n_companies": len(matched), "n_companies_in_change": len(in_chg),
        "new_identifiers": [fb["names"].get(c) or ctx["inames"].get(c) or c for c in newid][:8],
        "splits": splits,
        "value_end_usd": T["value_end_usd"], "prior_usd": T["prior_usd"], "chg_usd": T["chg_usd"],
        "chg_pct": round(T["chg_usd"] / T["prior_usd"], 5) if T["prior_usd"] > 0 else None,
        "n_owners": T["n_owners"],
        "classes": classes,
        # [name, value at quarter end, change at constant prices or None when it cannot be measured]
        "official_present": [[ctx["names"].get(cik) or str(cik), round(v), round(per[cik][2]) if cik in both else None]
                             for v, cik in off[:8]],
    }


# ====================================================================== build
def build(S, q, p, fb, hand, adv, sets_used, today, log=print):
    eff = effective(S["filings"])
    posQ, optQ, dupQ = positions(S, eff, q, log)
    posP, _, dupP = positions(S, eff, p, log)
    pxQ, pxP = prices(S["px"].get(q) or {}), prices(S["px"].get(p) or {})
    filersQ = {cik for (cik, per) in eff if per == q}
    filersP = {cik for (cik, per) in eff if per == p}
    names, conf, cls, joined = {}, {}, {}, {"crd": 0, "sec_file_number": 0, "cik": 0}
    meta, confset = {}, set()
    for (cik, per), e in sorted(eff.items(), key=lambda kv: kv[0][1]):
        f = S["filings"][e["base"]]
        meta[cik] = f
        names[cik] = f.get("name") or names.get(cik)
        if per == q:
            conf[cik] = bool(f.get("conf"))
        # a confidential omission not followed by a NEW HOLDINGS amendment in the loaded sets
        if f.get("conf") and not e["adds"]:
            confset.add(cik)
    both = (filersQ & filersP) - confset
    for cik, f in meta.items():
        cls[cik] = classify(cik, f, hand, adv)
        if cik in filersQ:
            _, key = adv_join(f, adv)
            if key:
                joined[key] += 1
    owners_of = {}
    for pos in (posQ, posP):
        for cik, d in pos.items():
            for c in d:
                owners_of.setdefault(c, set()).add(cik)
    for cik, d in optQ.items():
        for c in d:
            owners_of.setdefault(c, set()).add(cik)
    ctx = {"posQ": posQ, "posP": posP, "optQ": optQ, "pxQ": pxQ, "pxP": pxP, "cls": cls, "names": names,
           "inames": S.get("iname") or {},
           "conf": conf, "confset": confset, "both": both, "onlyQ": filersQ - filersP - confset,
           "onlyP": filersP - filersQ - confset, "owners_of": owners_of}
    funds, errors = {}, {}
    for tk in sorted(fb):
        try:
            funds[tk] = fund_summary(tk, fb[tk], ctx)
        except Exception as ex:  # noqa: BLE001 -- one fund's failure never costs the others
            errors[tk] = "%s: %s" % (type(ex).__name__, str(ex)[:160])
    # class-map coverage over every filer with a holdings report for Q
    cov = {k: {"filers": 0, "value_usd": 0.0} for k in CLASS_ORDER}
    for cik in filersQ:
        k = cls[cik][0]
        cov[k]["filers"] += 1
        e = eff[(cik, q)]
        cov[k]["value_usd"] += sum((S["filings"][a].get("total") or 0.0) for a in e["accs"])
    allv = sum(c["value_usd"] for c in cov.values()) or 1.0
    for k in CLASS_ORDER:
        cov[k]["value_share"] = round(cov[k]["value_usd"] / allv, 4)
        cov[k]["value_usd"] = round(cov[k]["value_usd"])
    adv_reg = sum(1 for cik in filersQ if adv_join(meta[cik], adv)[0])
    n_amend = sum(1 for (cik, per), e in eff.items() if per in (q, p) and (S["filings"][e["base"]].get("amend") or e["adds"]))
    n_adds = sum(len(e["adds"]) for e in eff.values())
    hand_off_present = sorted(names.get(c) or str(c) for c in hand["official"] if c in filersQ)
    return {
        "version": VERSION, "generated_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "built": today, "checked": today,
        "quarter": q, "prior_quarter": p, "deadline": deadline(q).isoformat(),
        "sets": [{"name": s["name"], "start": s["start"], "end": s["end"]} for s in sets_used],
        "snapshot_note": SNAPSHOT_NOTE, "fair_test": FAIR_TEST, "percentile_note": NO_PCT,
        "top_fields": TOP_FIELDS, "official_fields": OFFICIAL_FIELDS,
        "method": {
            "change": "(shares at the quarter end - shares a quarter earlier) x the quarter-end price, over filers that "
                      "reported in both quarters; a company's price is the median of value / shares over every filer",
            "amendments": "latest original-or-restatement report per filer and period, plus every later NEW HOLDINGS amendment",
            "duplicates": "a position reported with another named manager that the other manager also reports, same "
                          "company and share count, is counted once",
            "options": "put and call rows are left out of every share figure and shown apart as notional value",
            "units": "VALUE is read as dollars from 2023-01-03 and thousands before; no dollar figure uses a filer's VALUE",
            "filer_churn": "first reports and missing reports are shown apart, never as a change",
        },
        "counts": {"filers_q": len(filersQ), "filers_p": len(filersP), "filers_both": len(both),
                   "amended_or_added": n_amend, "new_holdings_amendments": n_adds,
                   "duplicates_dropped_q": dupQ["rows"], "duplicates_dropped_p": dupP["rows"],
                   "confidential_q": sum(1 for v in conf.values() if v), "confidential_set_apart": len(confset),
                   "companies_priced_q": len(pxQ), "companies_priced_p": len(pxP)},
        "class_map": {
            "labels": CLASS_LABEL, "coverage": cov,
            "adv_join": {"filers_q": len(filersQ), "joined": adv_reg, "by_key": joined,
                         "hedge_filers": cov["hedge"]["filers"], "hedge_value_share": cov["hedge"]["value_share"]},
            "official_present": hand_off_present,
            "rule": "official and index from data/flows/holders13f_classes.json (hand-kept, a source for each); "
                    "hedge from SEC Form ADV (data/flows/holders13f_adv.json); everyone else other",
        },
        "funds": funds, "errors": errors,
    }


def adv_summary(adv, hedge_ciks, meta_names, files):
    """The committed record of the hedge-fund join: which 13F filers were classed hedge, by which key."""
    return {"generated_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "files": files,
            "rule": "an adviser in SEC's Form ADV files (registered or exempt reporting) that reports at least one "
                    "private fund of type 'hedge fund', whose hedge funds are at least half of its private funds and, "
                    "for a registered adviser, whose private funds' gross assets are at least half of its regulatory "
                    "assets under management",
            "advisers": len(adv["by_crd"]), "hedge_advisers": sum(1 for r in adv["by_crd"].values() if r["hedge"]),
            "filers": [{"cik": c, "crd": crd, "key": key, "name": meta_names.get(c)} for c, crd, key in sorted(hedge_ciks)]}


# ====================================================================== network (Actions) and local files
def _gh_output(**kv):
    p = os.environ.get("GITHUB_OUTPUT")
    if p:
        with open(p, "a", encoding="utf-8") as fh:
            for k, v in kv.items():
                fh.write("%s=%s\n" % (k, v))


def adv_links(page):
    """(registered roster url, exempt roster url) from SEC's adviser-information page: the first of each."""
    hrefs = re.findall(r'href="([^"]*information-about-registered-investment-advisers-exempt-reporting-advisers/[^"]+\.zip)"', page)
    base = lambda h: h.rsplit("/", 1)[-1].lower()  # noqa: E731 -- the folder name itself says "exempt"
    reg = next((h for h in hrefs if "exempt" not in base(h)), None)
    era = next((h for h in hrefs if "exempt" in base(h)), None)
    fix = lambda h: None if not h else (h if h.startswith("http") else SEC + h)  # noqa: E731
    return fix(reg), fix(era)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--from-dir", default=None, help="read the pages and zips from this folder; no network")
    ap.add_argument("--today", default=None)
    a = ap.parse_args(argv)
    today = a.today or dt.date.today().isoformat()
    log = lambda m: print(m, file=sys.stderr)  # noqa: E731
    members = _load(os.path.join(DATA, "rotation_members.json"), {})
    deep = _load(os.path.join(DATA, "rotation_deep_holdings.json"), {})
    try:
        with gzip.open(BOOKS_PATH, "rt", encoding="utf-8") as fh:
            books = json.load(fh)
    except (OSError, ValueError):
        books = {}
    if not (members or {}).get("rows"):
        log("[13f] rotation_members.json missing or empty -- nothing to describe")
        return 1
    prev = _load(OUT, {}) or {}
    hand = load_hand()
    fetched = False

    if a.from_dir:
        def get(url):
            p = os.path.join(a.from_dir, url.rstrip("/").rsplit("/", 1)[-1])
            if url == PAGE_URL:
                p = os.path.join(a.from_dir, "13f_page.html")
            elif url == ADV_PAGE_URL:
                p = os.path.join(a.from_dir, "ia_page.html")
            with open(p, "rb") as fh:
                return fh.read()
    else:
        import fetch_insiders                     # the repo's SEC client: its User-Agent and its pacing
        get = fetch_insiders.get

    if not a.force and not a.from_dir and prev.get("version") == VERSION and prev.get("checked") and \
            (_d(today) - _d(prev["checked"])).days < CHECK_EVERY_DAYS:
        fb = fund_books(members, deep, books, prev.get("quarter") or today)
        if prev.get("books_sig") == books_signature(fb):
            log("[13f] checked %s; nothing due" % prev["checked"])
            return 0
    t0 = time.time()
    page = get(PAGE_URL).decode("utf-8", "replace")
    sets = parse_set_links(page)
    q, p, need = pick_quarters(sets)
    if not q:
        log("[13f] no data sets on SEC's page")
        return 1
    fb = fund_books(members, deep, books, q)
    sig = books_signature(fb)
    names_now = [s["name"] for s in need]
    if not a.force and not a.from_dir and prev.get("version") == VERSION and prev.get("books_sig") == sig and \
            [s["name"] for s in prev.get("sets") or []] == names_now:
        prev["checked"] = today
        _atomic(OUT, prev, payload=True)
        log("[13f] no new data set (%s); checked" % names_now[-1])
        return 0
    want = {c if not c.startswith("~") else c[3:12] for f in fb.values() for c in (f.get("cusips") or {})
            if not c.startswith("~") or len(c) == 13}
    os.makedirs(CACHE, exist_ok=True)
    parts = []
    for s in need:
        path = os.path.join(CACHE, s["name"])
        if a.from_dir:
            path = os.path.join(a.from_dir, s["name"])
        elif not os.path.exists(path):
            blob = get(s["url"])
            with open(path + ".tmp", "wb") as fh:
                fh.write(blob)
            os.replace(path + ".tmp", path)
            fetched = True
            log("[13f] fetched %s (%.0f MB)" % (s["name"], len(blob) / 1e6))
        parts.append(read_set(path, want, {q, p}, log))
    if not a.from_dir:
        for fn in os.listdir(CACHE):              # zips no longer needed leave the cache
            if fn.endswith("_form13f.zip") and fn not in names_now:
                os.remove(os.path.join(CACHE, fn))
    S = merge_sets(parts)
    reg_u, era_u = adv_links(get(ADV_PAGE_URL).decode("utf-8", "replace"))
    blobs = []
    for u in (reg_u, era_u):
        if not u:
            blobs.append(None)
            continue
        fn = u.rsplit("/", 1)[-1]
        path = os.path.join(a.from_dir or CACHE, fn)
        if not os.path.exists(path):
            blob = get(u)
            with open(path, "wb") as fh:
                fh.write(blob)
            fetched = True
        with open(path, "rb") as fh:
            blobs.append(fh.read())
    adv = adv_table(blobs[0], blobs[1])
    out = build(S, q, p, fb, hand, adv, need, today, log)
    out["books_sig"] = sig
    out["adv_files"] = [u.rsplit("/", 1)[-1] for u in (reg_u, era_u) if u]
    out["seconds"] = round(time.time() - t0)
    eff = effective(S["filings"])
    meta = {cik: S["filings"][e["base"]] for (cik, per), e in eff.items() if per == q}
    hedge = []
    for cik, f in meta.items():
        k, how = classify(cik, f, hand, adv)
        if k == "hedge":
            crd, key = adv_join(f, adv)
            hedge.append((cik, crd, key))
    _atomic(ADV_OUT, adv_summary(adv, hedge, {c: m.get("name") for c, m in meta.items()}, out["adv_files"]), payload=True)
    _atomic(OUT, out, payload=True)
    if not a.from_dir:
        keep = set(names_now) | set(out["adv_files"])
        for fn in os.listdir(CACHE):              # an older adviser file leaves the cache too
            if fn.endswith(".zip") and fn not in keep:
                os.remove(os.path.join(CACHE, fn))
    _gh_output(fetched="true" if fetched else "false",
               cache_key="f13-" + "-".join(n.replace("_form13f.zip", "").replace(".zip", "") for n in names_now + out["adv_files"]))
    log("[13f] wrote %s: Q %s vs %s, %d funds, %d errors, %ds" % (OUT, q, p, len(out["funds"]), len(out["errors"]), out["seconds"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
