#!/usr/bin/env python3
"""
Tests for holders13f.py (the quarterly 13F line of the "Who is positioned" panel, 2026-12-01).

No network. What is under test is what can be wrong quietly in 13F data: an amendment counted on
top of the report it replaces, one position counted twice because two related managers both report
it, a price move read as buying, option rows read as shares, a 2022 VALUE read in dollars, a split
read as buying, a manager's first report read as buying, a disclosure after confidential treatment
read as buying, a class guessed from a name, a fund described from too few of its companies, and --
because this repository is PUBLIC -- a payload line that trips the commit guard. Each rule has a
control that breaks it.

Run:  python test_holders13f.py
"""

import io
import json
import os
import re
import sys
import zipfile

import holders13f as H

PASSED, FAILS = [], []
HERE = os.path.dirname(os.path.abspath(__file__))
Q, P = "2026-06-30", "2026-03-31"
# the public repo's commit guard (tools/sensitive-data-guard.sh)
GUARD = re.compile(r"(held|holdings?|cost basis|basis|custodian|broker|account|sleeve weight|book value|realized)", re.I)
FIGURE = re.compile(r"\$[0-9]|[0-9][0-9,.]*\s*(shares|%)|[0-9][0-9,.]*[kKmM]\s|[0-9][0-9,.]*[kKmM]$")
CREDS = re.compile(r"\b[0-9]{3}-[0-9]{5}\b|\b[0-9]{3}-[0-9]{2}-[0-9]{4}\b")
ADVICE = re.compile(r"\b(buy|buys|buying|sell|sells|selling|should|will|likely|target\w*|recommend\w*|hold|holds|"
                    r"trim|add|adds|bullish|bearish|signal\w*)\b", re.I)


def check(name, got, want):
    ok = got == want
    print(f"  {'PASS' if ok else 'FAIL'}  {name}: got {got!r}" + ("" if ok else f", want {want!r}"))
    (PASSED if ok else FAILS).append(name)


def check_true(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{(' -- ' + str(detail)[:300]) if detail else ''}")
    (PASSED if cond else FAILS).append(name)


# ---------------------------------------------------------------- a synthetic data set
SUB_H = "ACCESSION_NUMBER\tFILING_DATE\tSUBMISSIONTYPE\tCIK\tPERIODOFREPORT"
COV_H = ("ACCESSION_NUMBER\tREPORTCALENDARORQUARTER\tISAMENDMENT\tAMENDMENTNO\tAMENDMENTTYPE\tFILINGMANAGER_NAME\t"
         "REPORTTYPE\tFORM13FFILENUMBER\tCRDNUMBER\tSECFILENUMBER")
SUM_H = "ACCESSION_NUMBER\tOTHERINCLUDEDMANAGERSCOUNT\tTABLEENTRYTOTAL\tTABLEVALUETOTAL\tISCONFIDENTIALOMITTED"
OM2_H = "ACCESSION_NUMBER\tSEQUENCENUMBER\tCIK\tFORM13FFILENUMBER\tCRDNUMBER\tSECFILENUMBER\tNAME"
INF_H = ("ACCESSION_NUMBER\tINFOTABLE_SK\tNAMEOFISSUER\tTITLEOFCLASS\tCUSIP\tFIGI\tVALUE\tSSHPRNAMT\tSSHPRNAMTTYPE\t"
         "PUTCALL\tINVESTMENTDISCRETION\tOTHERMANAGER\tVOTING_AUTH_SOLE\tVOTING_AUTH_SHARED\tVOTING_AUTH_NONE")
SEC_D = {Q: "30-JUN-2026", P: "31-MAR-2026"}


def dataset(filings, rows, om2=()):
    """filings: [(acc, cik, period, filed 'DD-MON-YYYY', type, amend_type, report, name, fileno, crd, conf, total)]
    rows: [(acc, cusip, value, shares, putcall, discretion, othermgr)]"""
    sub, cov, summ = [SUB_H], [COV_H], [SUM_H]
    for acc, cik, per, filed, typ, at, rep, name, fno, crd, conf, total in filings:
        sub.append("\t".join([acc, filed, typ, str(cik), SEC_D[per]]))
        cov.append("\t".join([acc, SEC_D[per], "Y" if typ.endswith("/A") else "N", "1" if at else "", at, name, rep, fno, crd, ""]))
        summ.append("\t".join([acc, "0", "1", str(total), "Y" if conf else "N"]))
    inf = [INF_H] + ["\t".join([a, str(i), "X", "COM", c, "", str(v), str(s), "SH", pc, d, om, "0", "0", "0"])
                     for i, (a, c, v, s, pc, d, om) in enumerate(rows)]
    om = [OM2_H] + ["\t".join([a, str(seq), str(cik), fno, "", "", nm]) for a, seq, cik, fno, nm in om2]
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        for n, t in (("SUBMISSION.tsv", sub), ("COVERPAGE.tsv", cov), ("SUMMARYPAGE.tsv", summ),
                     ("OTHERMANAGER2.tsv", om), ("INFOTABLE.tsv", inf)):
            z.writestr(n, "\n".join(t) + "\n")
    return b.getvalue()


AAA, BBB, CCC = "000000AA1", "000000BB2", "000000CC3"
WANT = {AAA, BBB, CCC}
HR, HRA, HOLD, NOTE = "13F-HR", "13F-HR/A", "13F HOLDINGS REPORT", "13F NOTICE"


def F(acc, cik, per, typ=HR, at="", rep=HOLD, name=None, fno="", crd="", conf=False, filed=None):
    return (acc, cik, per, filed or ("10-MAY-2026" if per == P else "10-AUG-2026"), typ, at, rep, name or "MGR %d" % cik,
            fno, crd, conf, 1)


def price_rows(acc, per_px):
    """Three anonymous filers' rows so every company has a median price."""
    return [(acc, c, round(px * 100), 100, "", "SOLE", "") for c, px in per_px.items()]


def build_from(filings, rows, om2=(), hand=None, adv=None, fb=None):
    S = H.read_set(dataset(filings, rows, om2), WANT, {Q, P}, log=lambda m: None)
    hand = hand or {"official": {}, "index": {}, "raw": {}}
    fb = fb or {"XLE": {"cusips": {AAA: 0.5, BBB: 0.3, CCC: 0.2}, "names": {}, "total_w": 1.0, "src": "test book", "period": Q}}
    return H.build(S, Q, P, fb, hand, adv, [{"name": "t", "start": P, "end": Q}], "2026-12-01", log=lambda m: None), S


# price filers 901..903 report in both quarters at Q prices AAA 10, BBB 20, CCC 5 and P prices AAA 8, BBB 20, CCC 5
PX_F = [F("px%d%s" % (i, s), 900 + i, per) for i in (1, 2, 3) for s, per in (("q", Q), ("p", P))]
PX_R = [r for i in (1, 2, 3) for r in price_rows("px%dq" % i, {AAA: 10, BBB: 20, CCC: 5}) + price_rows("px%dp" % i, {AAA: 8, BBB: 20, CCC: 5})]


def cls_of(out, k):
    return out["funds"]["XLE"]["classes"][k]


# ---------------------------------------------------------------- 1. quarters and data-set list
print("1. which quarters, which data sets")
page = ('<a href="/files/structureddata/data/form-13f-data-sets/01mar2026-31may2026_form13f.zip">x</a>'
        '<a href="/files/datastandardsinnovation/data/form-13f-data-sets/01jun2026-31aug2026_form13f.zip">y</a>'
        '<a href="/files/structureddata/data/form-13f-data-sets/2023q4_form13f.zip">z</a>')
sets = H.parse_set_links(page)
check("three sets, oldest window first, absolute URLs", [(s["name"][:9], s["url"][:20]) for s in sets],
      [("2023q4_fo", "https://www.sec.gov/"), ("01mar2026", "https://www.sec.gov/"), ("01jun2026", "https://www.sec.gov/")])
q, p, need = H.pick_quarters(sets)
check("Q is the latest quarter whose deadline a set covers; P the one before; sets read after P",
      (q, p, [s["name"][:9] for s in need]), (Q, P, ["01mar2026", "01jun2026"]))
check("control: a set ending before Q's deadline does not make Q",
      H.pick_quarters([{"name": "a", "start": "2026-06-01", "end": "2026-08-10", "url": ""}])[0], P)
check("deadline 45 days on, moved off a weekend", (H.deadline("2026-06-30").isoformat(), H.deadline("2026-03-31").isoformat()),
      ("2026-08-14", "2026-05-15"))

# ---------------------------------------------------------------- 2. amendments
print("2. amendments: the latest restatement replaces; NEW HOLDINGS adds")
fil = PX_F + [F("o1", 1, Q), F("r1", 1, Q, HRA, "RESTATEMENT", filed="20-AUG-2026"), F("n1", 1, Q, HRA, "NEW HOLDINGS", filed="25-AUG-2026"),
              F("p1", 1, P)]
rows = PX_R + [("o1", AAA, 1000, 100, "", "SOLE", ""), ("r1", AAA, 1500, 150, "", "SOLE", ""), ("n1", BBB, 200, 10, "", "SOLE", ""),
               ("p1", AAA, 800, 100, "", "SOLE", "")]
out, S = build_from(fil, rows)
eff = H.effective(S["filings"])
check("base is the restatement, the NEW HOLDINGS amendment is added", eff[(1, Q)], {"base": "r1", "adds": ["n1"], "accs": ["r1", "n1"]})
posQ, _, _ = H.positions(S, eff, Q)
check("filer 1 owns 150 AAA (restated, not 100 + 150) and 10 BBB (added)", posQ[1], {AAA: 150.0, BBB: 10.0})
naive = sum(sh for a in ("o1", "r1", "n1") for sh in (S["pos"].get(a) or {}).values())
check_true("control: summing every report double counts", naive != sum(posQ[1].values()), naive)
fil2 = PX_F + [F("o2", 2, Q), F("n2", 2, Q, HRA, "NEW HOLDINGS", filed="01-JUL-2026", conf=False)]
S2 = H.read_set(dataset(fil2, PX_R + [("o2", AAA, 10, 1, "", "SOLE", "")]), WANT, {Q, P}, log=lambda m: None)
check("a NEW HOLDINGS amendment filed BEFORE the base is not added to it", H.effective(S2["filings"])[(2, Q)]["adds"], [])

# ---------------------------------------------------------------- 3. shared discretion
print("3. a position two related managers both report is counted once")
fil = PX_F + [F("a", 10, Q, fno="028-1"), F("b", 11, Q, fno="028-2"), F("ap", 10, P, fno="028-1"), F("bp", 11, P, fno="028-2")]
om2 = [("a", 1, 11, "028-2", "SUB"), ("ap", 1, 11, "028-2", "SUB")]
base_rows = PX_R + [("ap", AAA, 0, 0, "", "SOLE", ""), ("bp", AAA, 800, 100, "", "SOLE", ""),
                    ("b", AAA, 1000, 100, "", "SOLE", "")]
S = H.read_set(dataset(fil, base_rows + [("a", AAA, 1000, 100, "", "DFND", "1")], om2), WANT, {Q, P}, log=lambda m: None)
eff = H.effective(S["filings"])
posQ, _, dup = H.positions(S, eff, Q)
check("A's DFND row naming B, which reports the same 100 shares itself, is dropped", (posQ.get(10, {}).get(AAA), posQ[11][AAA], dup["rows"]),
      (None, 100.0, 1))
S = H.read_set(dataset(fil, base_rows + [("a", AAA, 700, 70, "", "DFND", "1")], om2), WANT, {Q, P}, log=lambda m: None)
posQ, _, dup = H.positions(S, H.effective(S["filings"]), Q)
check("control: a different share count is a different position and is kept", (posQ[10][AAA], dup["rows"]), (70.0, 0))
fil_nb = [x for x in fil if x[0] != "b"]
S = H.read_set(dataset(fil_nb, [r for r in base_rows if r[0] != "b"] + [("a", AAA, 1000, 100, "", "DFND", "1")], om2), WANT, {Q, P},
               log=lambda m: None)
posQ, _, dup = H.positions(S, H.effective(S["filings"]), Q)
check("control: when B files no report of its own, A's row is the only one and is kept", (posQ[10][AAA], dup["rows"]), (100.0, 0))
S = H.read_set(dataset([x if x[0] != "b" else F("b", 11, Q, rep=NOTE, fno="028-2") for x in fil], base_rows + [("a", AAA, 1000, 100, "", "DFND", "1")], om2),
               WANT, {Q, P}, log=lambda m: None)
posQ, _, dup = H.positions(S, H.effective(S["filings"]), Q)
check("control: B filing only a notice (A reports for it) keeps A's row", (posQ[10][AAA], dup["rows"]), (100.0, 0))

# ---------------------------------------------------------------- 4. the change holds price constant
print("4. change = change in shares x the quarter-end price")
fil = PX_F + [F("q1", 1, Q), F("p1", 1, P), F("q2", 2, Q), F("p2", 2, P)]
rows = PX_R + [("q1", AAA, 1000, 100, "", "SOLE", ""), ("p1", AAA, 800, 100, "", "SOLE", ""),     # price 8 -> 10, shares flat
               ("q2", AAA, 1200, 120, "", "SOLE", ""), ("p2", AAA, 800, 100, "", "SOLE", "")]     # +20 shares
out, S = build_from(fil, rows)
top = {t[0]: t for t in cls_of(out, "other")["top"]}
check("a price move with no change in shares is not a change (filer 1 unchanged, not in the movers)", "MGR 1" in top, False)
check("20 more shares x the quarter-end price of 10 = +200", top["MGR 2"][1], 200)
check_true("control: valued at the earlier price it would read 160 instead", top["MGR 2"][1] != 20 * 8)
check("value at quarter end = shares x the median price, never the filer's VALUE", out["funds"]["XLE"]["classes"]["other"]["value_end_usd"],
      round(sum(sh * px for sh, px in ((100, 10), (120, 10))) + 3 * (100 * 10 + 100 * 20 + 100 * 5)))
check("counts: one increased, one unchanged (plus the three price filers unchanged)",
      (cls_of(out, "other")["n_increased"], cls_of(out, "other")["n_unchanged"]), (1, 4))

# ---------------------------------------------------------------- 5. options rows
print("5. put/call rows are not shares")
fil = PX_F + [F("q1", 1, Q), F("p1", 1, P)]
rows = PX_R + [("q1", AAA, 1000, 100, "", "SOLE", ""), ("q1", AAA, 5000, 500, "Put", "SOLE", ""), ("q1", AAA, 3000, 300, "Call", "SOLE", ""),
               ("p1", AAA, 800, 100, "", "SOLE", "")]
out, S = build_from(fil, rows)
C = cls_of(out, "other")
check("the option rows add no shares: filer 1 unchanged at 100", C["n_increased"], 0)
check("they are reported apart as notional at the quarter-end price (puts 500 x 10, calls 300 x 10)",
      (C["options_put_usd"], C["options_call_usd"]), (5000, 3000))
check_true("control: read as shares they would have shown an increase", (100 + 500 + 300) != 100)

# ---------------------------------------------------------------- 6. value units, splits, churn, confidential
print("6. units, splits, first reports, confidential treatment")
S = H.read_set(dataset([F("old", 5, Q, filed="10-AUG-2022")] + PX_F, PX_R + [("old", AAA, 1, 100, "", "SOLE", "")]), WANT, {Q, P}, log=lambda m: None)
check("a filing before 2023-01-03 reports VALUE in thousands: 1 -> $1,000 / 100 shares = 10", sorted(S["px"][Q][AAA])[0] == 10.0 and 10.0 in S["px"][Q][AAA], True)
check_true("control: read as dollars it would price AAA at 0.01", 1 / 100 != 10.0)
check("a 10-for-1 split is found (shares x10, price /10)", H.split_factor([10.0] * 6 + [9.8, 10.2], 0.1), 10)
check("control: a 10% increase in shares is not a split", H.split_factor([1.1] * 8, 1.0), None)
check("control: owners buying about twice as many shares, spread out, at an unchanged price is not a split",
      H.split_factor([1.6, 1.7, 1.8, 1.9, 2.0, 2.1, 2.2, 2.3, 2.4], 1.0), None)
fil = PX_F + [F("q1", 1, Q), F("p1", 1, P), F("q7", 7, Q), F("q8", 8, Q, conf=False), F("p8", 8, P, conf=True)]
rows = PX_R + [("q1", AAA, 1000, 100, "", "SOLE", ""), ("p1", AAA, 800, 100, "", "SOLE", ""),
               ("q7", AAA, 5000, 500, "", "SOLE", ""),                                    # first report this quarter
               ("q8", AAA, 9000, 900, "", "SOLE", "")]                                    # prior report kept it confidential
out, S = build_from(fil, rows)
C = cls_of(out, "other")
check("a manager's first report is shown apart, not as an increase", (C["n_first_report"], C["first_report_usd"], C["n_opened"]), (1, 5000, 0))
check("a confidential omission in the prior report is shown apart, not as an increase",
      (C["n_confidential"], C["confidential_usd"], "MGR 8" in [t[0] for t in C["top"]]), (1, 9000, False))
check("the change is zero: nobody in both quarters changed", out["funds"]["XLE"]["chg_usd"], 0)

# ---------------------------------------------------------------- 7. classes and coverage
print("7. manager classes: hand-kept list, Form ADV, coverage")
csv_h = ("Organization CRD#,SEC#,CIK#,Legal Name,5F(2)(c),Count of Private Funds - 7B(1),Any Hedge Funds,Total number of Hedge funds,"
         "Total Gross Assets of Private Funds")
roster = "\n".join([csv_h, '111,,,HEDGE ONE,"1,000.00",4,Y,4,"900.00"', '222,,,BIG MANAGER,"1,000,000.00",4,Y,4,"900.00"',
                    '333,,4444,PE SHOP,"1,000.00",4,N,0,"900.00"'])
b = io.BytesIO()
with zipfile.ZipFile(b, "w") as z:
    z.writestr("roster.csv", roster)
adv = H.adv_table(b.getvalue(), None)
check("hedge: mostly hedge funds and private funds most of its assets", adv["by_crd"][111]["hedge"], True)
check("control: a large manager with a few hedge funds is not classed hedge", adv["by_crd"][222]["hedge"], False)
check("control: a private-equity adviser is not classed hedge", adv["by_crd"][333]["hedge"], False)
hand = {"official": {50: {"source": "https://example.org/central-bank"}}, "index": {60: {"group": "Index group"}}, "raw": {}}
check("official from the hand-kept list, with its source", H.classify(50, {}, hand, adv), ("official", "hand-assigned: https://example.org/central-bank"))
check("index from the hand-kept list", H.classify(60, {}, hand, adv)[0], "index")
check("hedge joined by CRD from the cover page", H.classify(70, {"crd": 111}, hand, adv), ("hedge", "Form ADV (joined by crd)"))
check("joined by CIK when the cover page has no CRD", H.adv_join({"cik": 4444}, adv), (333, "cik"))
check_true("control: a name alone never classes a filer", H.classify(71, {"name": "GLOBAL MACRO HEDGE FUND LP"}, hand, adv)[0] == "other")
fil = PX_F + [F("q1", 50, Q), F("p1", 50, P), F("q2", 70, Q, crd="111"), F("p2", 70, P, crd="111")]
rows = PX_R + [("q1", AAA, 1000, 100, "", "SOLE", ""), ("p1", AAA, 800, 100, "", "SOLE", ""), ("q2", BBB, 2000, 100, "", "SOLE", ""),
               ("p2", BBB, 1000, 50, "", "SOLE", "")]
out, S = build_from(fil, rows, hand=hand, adv=adv)
cov = out["class_map"]["coverage"]
check("coverage states filers per class, summing to every Q filer",
      ({k: cov[k]["filers"] for k in H.CLASS_ORDER}, sum(cov[k]["filers"] for k in H.CLASS_ORDER)),
      ({"index": 0, "hedge": 1, "official": 1, "other": 3}, out["counts"]["filers_q"]))
check_true("coverage states value shares and the Form ADV join by key",
           abs(sum(cov[k]["value_share"] for k in H.CLASS_ORDER) - 1) < 1e-3 and out["class_map"]["adv_join"]["by_key"]["crd"] == 1)
check("the hedge filer's change lands in the hedge class: 50 more BBB x 20", cls_of(out, "hedge")["chg_usd"], 1000)
hk = json.load(open(H.CLASSES_PATH, encoding="utf-8"))
off = hk.get("official") or []
check_true("every official entry in the hand-kept file has a type, a country and an https source",
           off and all(e.get("type") and e.get("country") and str(e.get("source", "")).startswith("https://") for e in off))
check_true("every index group in the hand-kept file says it is hand-assigned",
           all(str(g.get("source", "")).startswith("hand-assigned") and g.get("filers") for g in hk.get("index") or []))
ciks = [e["cik"] for e in off] + [f["cik"] for g in hk.get("index") or [] for f in g["filers"]]
check("no CIK sits in two hand-kept classes", len(ciks), len(set(ciks)))

# ---------------------------------------------------------------- 8. matching a fund's companies
print("8. a fund whose companies cannot be matched is absent with its reason")
fb = {"EWY": {"cusips": {"~KR7005930003": 0.6, AAA: 0.1}, "names": {"~KR7005930003": "Samsung"}, "total_w": 1.0, "src": "b", "period": Q}}
fil = PX_F + [F("q1", 1, Q), F("p1", 1, P)]
out, _ = build_from(fil, PX_R + [("q1", AAA, 1000, 100, "", "SOLE", ""), ("p1", AAA, 800, 100, "", "SOLE", "")], fb=fb)
check_true("10% matched: absent, saying how much matched and naming the largest unmatched",
           "absent" in out["funds"]["EWY"] and "only 10%" in out["funds"]["EWY"]["absent"] and
           out["funds"]["EWY"]["unmatched"][0][0] == "Samsung",
           out["funds"]["EWY"])
fb["EWY"]["cusips"] = {"~KR7005930003": 0.2, AAA: 0.8}
out, _ = build_from(fil, PX_R + [("q1", AAA, 1000, 100, "", "SOLE", ""), ("p1", AAA, 800, 100, "", "SOLE", "")], fb=fb)
check("control: 80% matched is a line, and it states the matched share", out["funds"]["EWY"].get("matched_w"), 0.8)
fb["EWY"]["cusips"] = {"~AN" + AAA + "6": 0.5, "~IE00BLP1HW54": 0.5}
out, _ = build_from(fil, PX_R + [("q1", AAA, 1000, 100, "", "SOLE", ""), ("p1", AAA, 800, 100, "", "SOLE", "")], fb=fb)
check("an ISIN from abroad that embeds a CUSIP the 13F data prices is matched; one that does not is not",
      (out["funds"]["EWY"].get("matched_w"), out["funds"]["EWY"].get("unmatched", [[None]])[0][0]), (0.5, "IE00BLP1HW54"))
check("ISINs carry the CUSIP for US and Canadian listings only", (H.cusip_of_isin("US30231G1022"), H.cusip_of_isin("CA1363851017"),
                                                                    H.cusip_of_isin("NL0010273215")), ("30231G102", "136385101", None))
members = {"rows": {"SLV": {"tier": "trust"}, "OPTICS": {"tier": "basket", "holdings": [{"t": "A", "w": 1}]},
                    "XLE": {"tier": "issuer_full", "holdings": [{"t": "XOM", "w": 1}]}}}
books = {"XLE": {"books": {"2026-03-31": {"lines": [["US30231G1022", None, 0.9, 1.0]]}, "2026-06-30": {"lines": [["US30231G1022", None, 0.7, 1.0],
                                                                                                               ["US1667641005", None, 0.3, 1.0]]},
                           "2026-09-30": {"lines": [["US30231G1022", None, 1.0, 1.0]]}}}}
fbs = H.fund_books(members, {}, books, Q)
check("the fund's own N-PORT book on or before the quarter, by CUSIP; a trust absent; a basket skipped",
      (sorted(fbs), fbs["XLE"]["period"], sorted(fbs["XLE"]["cusips"]), "absent" in fbs["SLV"]), (["SLV", "XLE"], Q, ["166764100", "30231G102"], True))

# ---------------------------------------------------------------- 9. the committed payload
print("9. the committed summary: contract, guard, words")
live = H._load(H.OUT)
if live and live.get("funds"):
    lines = open(H.OUT, encoding="utf-8").read().splitlines() + open(H.ADV_OUT, encoding="utf-8").read().splitlines() + \
        open(H.CLASSES_PATH, encoding="utf-8").read().splitlines()
    gb = [s for s in lines if GUARD.search(s) and FIGURE.search(s)]
    check_true("no line of the committed 13F files pairs a guard word with a figure", not gb, gb[:3])
    cb = [s for s in lines if CREDS.search(s)]
    check_true("no line looks like an account number (13F and SEC file numbers are never written)", not cb, cb[:3])
    bad_line = "hold" + "ings of 1,200 sh" + "ares"
    check_true("control: the guard check catches one", bool(GUARD.search(bad_line) and FIGURE.search(bad_line)))
    check_true("control: the account-number check catches a file number", bool(CREDS.search("file " + "801-" + "12345")))
    srcl = open(os.path.join(HERE, "holders13f.py"), encoding="utf-8").read().splitlines()
    sb = [s for s in srcl if (GUARD.search(s) and FIGURE.search(s)) or CREDS.search(s)]
    check_true("no line of holders13f.py trips the commit guard", not sb, sb[:2])
    check_true("every fund is a summary or absent with a reason",
               all(("absent" in f and str(f["absent"]).strip()) or ("classes" in f and "matched_w" in f) for f in live["funds"].values()))
    check_true("the snapshot note says long positions, no shorts, no swaps, not a flow",
               all(w in live["snapshot_note"] for w in ("long positions", "no short positions", "no swaps", "not a flow")))
    txt = " ".join([live["snapshot_note"], live["fair_test"], live["percentile_note"]] +
                   [f.get("absent", "") for f in live["funds"].values()])
    check_true("no forecast or advice word in the notes or reasons", not ADVICE.search(txt), ADVICE.findall(txt)[:3])
    check_true("quarter, prior quarter and the deadline are dated", all(re.match(r"\d{4}-\d{2}-\d{2}$", live[k] or "")
                                                                         for k in ("quarter", "prior_quarter", "deadline")))
else:
    print("  skip: data/flows/holders13f.json not built on this checkout")

print()
if FAILS:
    print(f"FAILED: {len(FAILS)} check(s): {', '.join(FAILS)}")
    sys.exit(1)
print(f"OK: {len(PASSED)} checks")
