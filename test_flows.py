#!/usr/bin/env python3
"""
Tests for flows.py (the sector ladder's "Who is positioned" panel, 2026-12-01).

No network. What is under test is what can be wrong quietly: a split read as a flow, a percentile
with too little history, a stale reading shown as current, a class with no data shown as zero
instead of absent, an evidence tag missing from a line, a forecast or advice word in the text,
and -- because this repository is PUBLIC -- a State Street, FINRA or OCC figure reaching the public
payload. Each rule has a control that breaks it.

Run:  python test_flows.py
"""

import csv
import datetime as dt
import gzip
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import zipfile

import flows as F

PASSED, FAILS = [], []
HERE = os.path.dirname(os.path.abspath(__file__))
TODAY = "2026-12-01"
ADVICE = re.compile(r"\b(buy|buys|buying|sell|sells|selling|should|will|likely|target\w*|recommend\w*|hold|holds|"
                    r"trim|add|adds|bullish|bearish|signal\w*)\b", re.I)
# the public repo's commit guard (tools/sensitive-data-guard.sh): a guard word and a figure on one line
GUARD = re.compile(r"(held|holdings?|cost basis|basis|custodian|broker|account|sleeve weight|book value|realized)", re.I)
FIGURE = re.compile(r"\$[0-9]|[0-9][0-9,.]*\s*(shares|%)|[0-9][0-9,.]*[kKmM]\s|[0-9][0-9,.]*[kKmM]$")


def check(name, got, want):
    ok = got == want
    print(f"  {'PASS' if ok else 'FAIL'}  {name}: got {got!r}" + ("" if ok else f", want {want!r}"))
    (PASSED if ok else FAILS).append(name)


def check_true(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{(' -- ' + str(detail)[:300]) if detail else ''}")
    (PASSED if cond else FAILS).append(name)


REQ_PRESENT = ("class", "label", "value", "unit", "direction", "what", "size", "asof", "published", "stale",
               "stale_after_days", "source", "evidence", "detail")


def line_ok(ln):
    """The payload contract for one line: present (every field) or absent (a reason), evidence always."""
    if not isinstance(ln, dict) or not ln.get("evidence") or ln.get("class") not in F.CLASSES:
        return False
    if "absent" in ln:
        return bool(str(ln["absent"]).strip()) and "value" not in ln
    if any(k not in ln for k in REQ_PRESENT):
        return False
    s = ln["size"]
    return isinstance(s, dict) and all(k in s for k in ("pct_1y", "n_1y", "pct_5y", "n_5y"))


def texts(p):
    for f in (p.get("funds") or {}).values():
        for ln in (f.get("lines") or {}).values():
            for k in ("label", "what", "absent", "evidence"):
                if ln.get(k):
                    yield str(ln[k])


# ---------------------------------------------------------------- fixtures
def xlsx_bytes(rows):
    """A minimal one-sheet xlsx with inline strings."""
    def cell(ref, v):
        return '<c r="%s" t="inlineStr"><is><t>%s</t></is></c>' % (ref, v)
    body = "".join('<row r="%d">%s</row>' % (i + 1, "".join(cell("%s%d" % ("ABCD"[j], i + 1), v) for j, v in enumerate(r)))
                   for i, r in enumerate(rows))
    xml = ('<?xml version="1.0"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
           '<sheetData>%s</sheetData></worksheet>' % body)
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr("xl/worksheets/sheet1.xml", xml)
    return b.getvalue()


def navhist(n=400, split_at=None, flow_at=None):
    rows = [["Fund Name:", "X"], ["Date", "NAV", "Shares Outstanding", "Total Net Assets"]]
    d = dt.date(2025, 6, 2)
    so, nav = 1.0e8, 50.0
    recs = []
    while len(recs) < n:
        if d.weekday() < 5:
            i = len(recs)
            if split_at is not None and i == split_at:
                so, nav = so * 2, nav / 2
            if flow_at is not None and i == flow_at:
                so += 2.0e6
            recs.append((d, nav, so))
        d += dt.timedelta(days=1)
    for d, nav, so in reversed(recs):
        rows.append([d.strftime("%d-%b-%Y"), "%.6f" % nav, "%.6E" % so, "%.6E" % (nav * so)])
    return xlsx_bytes(rows), recs


def nport_xml(period="2026-09-30", sid="S000000001"):
    return ('<edgarSubmission xmlns="http://www.sec.gov/edgar/nport"><formData><genInfo><seriesId>%s</seriesId>'
            '<repPdDate>%s</repPdDate></genInfo><fundInfo><netAssets>1000000000.00</netAssets>'
            '<mon1Flow redemption="10000000" reinvestment="0" sales="30000000"/>'
            '<mon2Flow redemption="50000000" reinvestment="0" sales="10000000"/>'
            '<mon3Flow redemption="0" reinvestment="1000000" sales="20000000"/></fundInfo></formData></edgarSubmission>'
            % (sid, period)).encode()


def form345_zip():
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr("SUBMISSION.tsv", "ACCESSION_NUMBER\tFILING_DATE\tDOCUMENT_TYPE\tISSUERCIK\tAFF10B5ONE\n"
                   "a1\t05-AUG-2026\t4\t100\t0\n"
                   "a2\t06-AUG-2026\t4\t100\t1\n"
                   "a3\t07-AUG-2026\t4/A\t100\t0\n"
                   "a4\t08-AUG-2026\t4\t999\t0\n"
                   "a5\t09-AUG-2026\t4\t100\t0\n")
        z.writestr("REPORTINGOWNER.tsv", "ACCESSION_NUMBER\tRPTOWNERCIK\na1\t11\na2\t12\na3\t13\na4\t14\na5\t15\n")
        z.writestr("NONDERIV_TRANS.tsv", "ACCESSION_NUMBER\tTRANS_CODE\tTRANS_SHARES\tTRANS_PRICEPERSHARE\n"
                   "a1\tP\t100\t10\n"     # kept: open-market acquisition
                   "a2\tS\t100\t10\n"     # dropped: a 10b5-1 sale
                   "a3\tP\t100\t10\n"     # dropped: an amendment
                   "a4\tP\t100\t10\n"     # dropped: not a kept company
                   "a5\tS\t0\t10\n"       # dropped: zero shares
                   "a5\tA\t100\t0\n")     # dropped: an award
    return b.getvalue()


def cot_zip(report="disaggregated", code="067651", weeks=60):
    cls = F.COT_CLASSES[report]
    cols = ["Market_and_Exchange_Names", "As_of_Date_In_Form_YYMMDD", "CFTC_Contract_Market_Code", "Open_Interest_All"]
    for _, lk, sk in cls:
        cols += [lk, sk]
    s = io.StringIO()
    w = csv.writer(s)
    w.writerow(cols)
    d = dt.date(2025, 9, 2)
    for i in range(weeks):
        row = ["X", (d + dt.timedelta(weeks=i)).strftime("%y%m%d"), code, "1000"]
        for j in range(len(cls)):
            row += [str(500 + i * (j + 1)), "400"]
        w.writerow(row)
    w.writerow(["Y", "260101", "999999", "10", "1", "1", "1", "1", "1", "1"])
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr("f.txt", s.getvalue())
    return b.getvalue()


# ---------------------------------------------------------------- 1. percentiles and staleness
print("1. percentile against own history; staleness")
check("ties count half", F.pct_rank([1, 2, 3, 3] * 5, 3), (0.75, 20))
check("too little history: no percentile, n kept", F.pct_rank([1, 2, 3], 5), (None, 3))
check("control: enough history gives one", F.pct_rank(list(range(30)), 30)[0], 1.0)
check("stale after its window", F.stale_flag("2026-11-20", TODAY, 5), True)
check("control: fresh inside it", F.stale_flag("2026-11-28", TODAY, 5), False)
check("no as-of date is stale", F.stale_flag(None, TODAY, 5), True)

# ---------------------------------------------------------------- 2. creations and redemptions
print("2. State Street NAV history: flows, splits, windows")
blob, recs = navhist(400, split_at=300, flow_at=390)
parsed = F.parse_navhist(blob)
check("parsed every session, oldest first", (len(parsed), parsed[0][0] < parsed[-1][0]), (400, True))
fl = F.daily_flows(parsed)
check("a 2-for-1 split (shares x2, NAV /2) is not a flow", fl[299][1], 0.0)
check("control: a real creation day is a flow (2m shares x NAV)", round(fl[389][1]), round(2.0e6 * parsed[390][1]))
fl2 = F.daily_flows(parsed, splits=[parsed[390][0].isoformat()])
check("a date on the split table is zeroed too", fl2[389][1], 0.0)
ln = F.flows_line_daily("XLE", parsed, TODAY, TODAY)
check_true("daily line meets the payload contract", line_ok(ln), ln)
check("21-session figure includes the creation", ln["direction"], "in")
check_true("5/21/63 windows each carry dollars, share of assets and a percentile",
           all(k in ln["detail"]["windows"] and "size" in ln["detail"]["windows"][k] for k in ("5", "21", "63")))
check("too short a file is absent, not zero", "absent" in F.flows_line_daily("XLE", parsed[:40], TODAY, TODAY), True)

print("3. N-PORT monthly flows")
nd = F.parse_nport_flows(nport_xml())
check("three months, Month 3 is the period's own month", [m[0] for m in nd["months"]], ["2026-07-31", "2026-08-31", "2026-09-30"])
entry = {"filings": {"a": {"filed": "2026-11-20", "period": "2026-09-30", "net_assets": 1e9, "months": nd["months"]}}}
ln = F.flows_line_nport("SMH", entry, TODAY)
check("net = sales + reinvestment - redemptions, last month", ln["detail"]["months"][-1], ["2026-09-30", 21000000])
check("published = the filing date", ln["published"], "2026-11-20")
check_true("N-PORT line meets the contract", line_ok(ln), ln)
check("SPY (a UIT) is absent with its reason", "unit investment trust" in F.flows_line_nport("SPY", None, TODAY)["absent"], True)
check("a fund not fetched yet is absent, not zero", "absent" in F.flows_line_nport("IWM", None, TODAY), True)

# ---------------------------------------------------------------- 4. short interest
print("4. short interest (fund and companies)")
hist = {}
d0 = dt.date(2026, 1, 15)
for i in range(14):
    d = (d0 + dt.timedelta(days=15 * i)).isoformat()
    hist[d] = {"XLE": (50e6 + i * 1e6, 1.5, False), "AAA": (10e6, 2.0, False), "BBB": (60e6, 3.0, False)}
ln = F.short_fund_line("XLE", hist, TODAY)
check_true("fund line meets the contract", line_ok(ln), ln)
check("change over 2 reports", ln["detail"]["chg_2"], round((63e6) / (61e6) - 1, 4))
h2 = json.loads(json.dumps(hist))
h2 = {k: {s: tuple(v) for s, v in r.items()} for k, r in h2.items()}
last = sorted(h2)[-1]
h2[last]["XLE"] = (h2[last]["XLE"][0], 1.5, True)
check("control: a split flag in the window blanks the change", F.short_fund_line("XLE", h2, TODAY)["detail"]["chg_2"], None)
check("no reports for the fund: absent", "absent" in F.short_fund_line("ZZZ", hist, TODAY), True)
sh = {"AAA": 100e6, "BBB": 100e6}
ln = F.short_cos_line("XLE", [("AAA", 0.5), ("BBB", 0.5)], hist, sh.get, TODAY)
check("a company above 50% of its shares short is discarded (a split or a mismatch)", ln["value"], 0.1)
check_true("companies line meets the contract", line_ok(ln), ln)
check("no company with a share count: absent", "absent" in F.short_cos_line("XLE", [("CCC", 1.0)], hist, sh.get, TODAY), True)
check("published follows FINRA's schedule unless first seen", F.finra_published("2026-11-13"), ("2026-11-24", "FINRA schedule"))

# ---------------------------------------------------------------- 5. options
print("5. options snapshot and OCC volume")
of = {"as_of": "2026-11-30", "generated_at": "2026-12-01T10:00:00Z",
      "names": {"XLE": {"pc_vol": 0.6, "pc_oi": 3.9, "iv30": 0.31, "iv60": 0.2, "kink": 0.1}}, "skipped": {"BTC": "crypto"}}
ivh = {"sessions": ["2026-11-%02d" % i for i in range(1, 31)], "names": {"XLE": [25.0 + (i % 7) for i in range(29)] + [0.31]}}
closes = [60 * (1 + 0.01 * ((-1) ** i)) for i in range(30)]
ln = F.options_line("XLE", of, ivh, closes, TODAY)
check("a blanked implied volatility falls back to the last usable reading and its date", (ln["detail"]["iv30"], ln["asof"]),
      (ivh["names"]["XLE"][28], "2026-11-29"))
check("a blanked 60-day reading is not shown", ln["detail"]["iv60"], None)
check_true("options line meets the contract and says skew is not in the snapshot", line_ok(ln) and ln["detail"]["skew"] is None and ln["detail"]["skew_note"])
check("no snapshot: absent with the snapshot's reason", "crypto" in F.options_line("BTC", of, ivh, closes, TODAY)["absent"], True)
occ_csv = ("quantity,underlying,symbol,actype,porc,exchange,actdate\n100,XLE,XLE,C,C,CBOE,11/27/2026\n50,XLE,XLE,C,P,BOX,11/27/2026\n"
           "50,XLE,XLE,M,P,BOX,11/27/2026\n70,XLE,XLE,F,C,ISE,11/27/2026\n999,AAPL,AAPL,C,C,CBOE,11/27/2026\n")
check("OCC rows kept for ladder funds only, by trader type and put/call", F.parse_occ(occ_csv, {"XLE"}), {"XLE": [100, 50, 70, 0, 0, 50]})
occ = {"dates": {"2026-11-%02d" % i: {"XLE": [100, 50 + i, 0, 0, 0, 0]} for i in range(2, 30) if dt.date(2026, 11, i).weekday() < 5}}
ln = F.occ_line("XLE", occ, TODAY)
check_true("OCC line meets the contract", line_ok(ln), ln)
check_true("'customer' is labelled as not the same as retail", "not the same as retail" in F.CLASSES["options_occ"]["who"])
check("fewer than 5 sessions: absent", "absent" in F.occ_line("XLE", {"dates": {"2026-11-27": {"XLE": [1] * 6}}}, TODAY), True)

# ---------------------------------------------------------------- 6. futures
print("6. CFTC positioning")
store = {}
F.cot_merge(store, F.parse_cot_zip(cot_zip(), "disaggregated", {"067651"}))
check("only the mapped contract is kept", sorted(store["contracts"]), ["067651"])
ln = F.futures_line("XLE", store, "2026-10-30")
check_true("futures line meets the contract", line_ok(ln), ln)
check("net share of open interest, managed money first", ln["detail"]["groups"][0]["who"], "Managed money")
check("released three days after the report date", ln["published"], (F._d(ln["asof"]) + dt.timedelta(days=3)).isoformat())
check("a row with no contract is absent", "absent" in F.futures_line("XLK", store, TODAY), True)
check("equity-index rows carry the too-few-turns evidence", F.futures_line("SPY", {}, TODAY)["evidence"], F.EVIDENCE["futures_eq"])

# ---------------------------------------------------------------- 7. insiders
print("7. insiders by filing date")
rows = F.parse_form345(form345_zip(), keep_ciks={100})
check("open-market acquisition kept; 10b5-1 sale, amendment, other company, zero shares and award dropped", sorted(rows),
      [("2026-08-05", 100, 11, "P")])
rows = [("2026-11-20", 100, 1, "P"), ("2026-11-21", 100, 1, "P"), ("2026-11-22", 100, 2, "S"),
        ("2026-11-30", 100, 3, "S"), ("2026-10-01", 100, 4, "S"), ("2026-11-25", 200, 5, "P")]
ln = F.insiders_line("XLE", [("AAA", 0.6), ("BBB", 0.4)], {"AAA": "100", "BBB": "200"}.get, rows, "2026-11-29", "2026-12-01", TODAY)
check("distinct buyers and sellers over 30 days, to the end of the data", (ln["detail"]["n_buyers_30"], ln["detail"]["n_sellers_30"]), (2, 1))
check("a filing after the data's end is not counted (filing dates only)", ln["detail"]["window_end"], "2026-11-29")
check("weighted buyer ratio", ln["value"], round((0.6 * 1 + 0.4 * 1) / (0.6 * 1 + 0.4 * 1 + 0.6 * 1), 3))
check_true("insider text shows no dollar figure (net insider dollars are not shown)", "$" not in ln["what"] and "dollar" not in ln["what"].lower())
check_true("insiders line meets the contract", line_ok(ln), ln)
check("no company maps to a filer: absent", "absent" in F.insiders_line("XLE", [("ZZZ", 1)], {}.get, rows, "2026-11-29", None, TODAY), True)

# ---------------------------------------------------------------- 8. supply
print("8. companies as supply")
fund = {"asof": "2026-11-30", "generated_at": "2026-11-30T22:00:00Z", "rows": {"XLE": {"coverage_w": 0.9, "m": {"share_change": -0.021}},
                                                                             "QQQ": {"why": "not shown: coverage 40%", "m": None}}}
fh = {"rows": {"XLE": {"q": [{"m": {"share_change": -0.01 * i}} for i in range(10)]}}}
ln = F.supply_line("XLE", fund, fh, TODAY)
check("share count shrank, net of buybacks", (ln["direction"], "net of buybacks" in ln["what"]), ("down", True))
check_true("supply line meets the contract and says the filings count is left out", line_ok(ln) and ln["detail"]["filings_count"] is None)
check("a composite the payload leaves out: absent with its reason", "coverage 40%" in F.supply_line("QQQ", fund, fh, TODAY)["absent"], True)

# ---------------------------------------------------------------- 8b. quarterly 13F owners
print("8b. quarterly 13F owners (from holders13f.py's summary)")
def h13_class(chg, pct):
    return {"value_end_usd": 1e9, "prior_usd": 1e9, "chg_usd": chg, "chg_pct": pct, "n_owners": 3, "n_increased": 1,
            "n_decreased": 1, "n_unchanged": 1, "n_opened": 0, "n_closed": 0, "n_first_report": 0, "first_report_usd": 0,
            "n_no_report": 0, "no_report_usd": 0, "options_put_usd": 0, "options_call_usd": 0, "n_confidential": 0,
            "confidential_usd": 0, "top": [["MGR", chg, pct, 1e9, "increased"]]}
h13 = {"quarter": "2026-06-30", "prior_quarter": "2026-03-31", "deadline": "2026-08-14", "built": TODAY,
       "sets": [{"name": "01jun2026-31aug2026_form13f.zip"}], "percentile_note": "only two quarters are loaded",
       "snapshot_note": "long positions", "fair_test": "untested", "class_map": {"labels": {}, "coverage": {}},
       "funds": {"XLE": {"value_end_usd": 1.4e12, "prior_usd": 1.4e12, "chg_usd": 4.7e9, "chg_pct": 0.0034, "matched_w": 0.96,
                         "classes": {"index": h13_class(1.2e10, 0.021), "hedge": h13_class(9e9, 0.32),
                                     "official": h13_class(5e7, 0.004), "other": h13_class(-1.7e10, -0.021)},
                         "official_present": [["NORGES BANK", 2e10, None]]},
                 "EWY": {"absent": "only 0% of EWY's weight could be matched to companies in the 13F data set"}}}
ln = F.holders13f_line("XLE", h13, TODAY)
check_true("13F line meets the payload contract", line_ok(ln), ln)
check("as of the quarter end, published on the filing deadline, evidence untested",
      (ln["asof"], ln["published"], ln["evidence"]), ("2026-06-30", "2026-08-14", "untested"))
check_true("one figure per class in the text, at constant prices", all(w in ln["what"] for w in
           ("index managers +2.1%", "hedge funds +32.0%", "official owners +0.4%", "other long-only and unclassified −2.1%",
            "constant prices")), ln["what"].encode("ascii", "replace").decode())
check_true("no percentile, with the reason (two quarters loaded)", ln["size"]["pct_1y"] is None and ln["size"]["pct_5y"] is None
           and "two quarters" in ln["size"]["why"])
check("stale after 200 days from the quarter end", (F.holders13f_line("XLE", h13, "2026-12-01")["stale"],
                                                     F.holders13f_line("XLE", h13, "2027-02-01")["stale"]), (False, True))
check("a fund the summary could not match is absent with the summary's reason",
      F.holders13f_line("EWY", h13, TODAY).get("absent"), h13["funds"]["EWY"]["absent"])
check_true("no summary built: absent saying so, never zero",
           "not built yet" in F.holders13f_line("XLE", {}, TODAY)["absent"] and "value" not in F.holders13f_line("XLE", {}, TODAY))
check_true("a fund missing from the summary is absent, not zero", "absent" in F.holders13f_line("XLK", h13, TODAY))
bad13 = [t for t in (ln["what"], ln["label"], F.CLASSES["holders13f"]["who"]) if ADVICE.search(t)]
check_true("no forecast or advice word in the 13F line or its description", not bad13, bad13)
check_true("the class description says long positions, no shorts, no swaps, not a flow, and only official owners that file",
           all(w in F.CLASSES["holders13f"]["who"] for w in ("Long positions", "no short positions", "no swaps", "not a flow",
                                                                "only official owners that file")))

# ---------------------------------------------------------------- 9. the public payload
print("9. the public payload: schema, evidence, no private source, no advice words")
members = {"rows": {"XLE": {"tier": "issuer_full", "holdings": [{"t": "AAA", "w": 0.6}, {"t": "BBB", "w": 0.4}]},
                    "SLV": {"tier": "trust"}, "OPTICS": {"tier": "basket", "holdings": [{"t": "AAA", "w": 1}]}}}
p = F.build_public(members, {}, {"map": {"AAA": "100", "BBB": "200"}}, fund, fh, of, ivh, store,
                   {"funds": {}}, rows, {"fetched": {"2026q3": "2026-12-01"}}, TODAY)
check("one entry per fund; the equal-weight basket is not a fund", sorted(p["funds"]), ["SLV", "XLE"])
allines = [ln for f in p["funds"].values() for ln in f["lines"].values()]
check_true("every line meets the contract (present with every field, or absent with a reason)", all(line_ok(x) for x in allines),
           [x for x in allines if not line_ok(x)][:1])
check_true("every line carries an evidence tag from the studies", all(x["evidence"] in F.EVIDENCE.values() for x in allines))
check("every class is on every fund, in the panel's order", [list(f["lines"]) for f in p["funds"].values()][0], F.ORDER)
priv = [x for x in allines if x["class"] in F.PRIVATE_CLASSES]
check_true("FINRA and OCC classes are absent in the public payload, with the terms reason",
           all("absent" in x and "private board" in x["absent"] for x in priv))
check_true("no State Street daily figure in the public payload",
           all(x.get("source") is None or "State Street" not in x["source"] for x in allines if "absent" not in x))
bad = [t for t in texts(p) if ADVICE.search(t)]
check_true("no forecast or advice word in any label, line, reason or tag", not bad, bad[:3])
check_true("control: the advice check catches one", bool(ADVICE.search("insiders will likely add")))
check_true("method block names both studies with dates and the pre-registration hash",
           "3a3881959b1523cd2040d1d3b7bcb566da56761e1bf7c1ca7f2ab1860cdd4ff0" in json.dumps(p["method"]) and
           [s["date"] for s in p["method"]["studies"]] == ["2026-11-30", "2026-12-01"])
gbad = [t for t in texts(p) if GUARD.search(t) and FIGURE.search(t)]
check_true("no payload text trips the public repo's commit guard (guard word beside a figure)", not gbad, gbad[:2])
src = open(os.path.join(HERE, "flows.py"), encoding="utf-8").read().splitlines()
sbad = [s for s in src if GUARD.search(s) and FIGURE.search(s)]
check_true("no line of flows.py trips the commit guard", not sbad, sbad[:2])

# ---------------------------------------------------------------- 10. the private route
print("10. the private route never writes under data/")
r = subprocess.run([sys.executable, os.path.join(HERE, "flows.py"), "--private", "--offline", "--out",
                    os.path.join(HERE, "data", "flows-private.json")], capture_output=True, text=True, cwd=HERE)
check("--private --out data/... is refused", (r.returncode, os.path.exists(os.path.join(HERE, "data", "flows-private.json"))), (2, False))
check_true("the refusal says why", "public" in r.stderr, r.stderr)
gi = open(os.path.join(HERE, ".gitignore"), encoding="utf-8").read()
check_true("the private cache sits under data/cache/, which .gitignore excludes",
           "data/cache/" in gi and F.PRIV_CACHE.replace("\\", "/").endswith("data/cache/flows_private"))
if os.path.exists(F.OUT_PUBLIC):
    live = json.load(open(F.OUT_PUBLIC, encoding="utf-8"))
    ll = [x for f in live.get("funds", {}).values() for x in f.get("lines", {}).values()]
    check_true("the committed data/flows.json carries no FINRA/OCC/State Street figure",
               all("absent" in x for x in ll if x.get("class") in F.PRIVATE_CLASSES) and
               all("State Street" not in (x.get("source") or "") for x in ll if "absent" not in x))
    check_true("the committed data/flows.json meets the contract", ll and all(line_ok(x) for x in ll),
               [x for x in ll if not line_ok(x)][:1])

print()
if FAILS:
    print(f"FAILED: {len(FAILS)} check(s): {', '.join(FAILS)}")
    sys.exit(1)
print(f"OK: {len(PASSED)} checks")
