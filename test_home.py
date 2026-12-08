#!/usr/bin/env python3
"""
home.py (the landing tab's data/home.json), offline.

Every fetcher is a fake: daily bars, the 5-minute index read, the second quote,
the Treasury CSV, Finnhub's market news and the issuer member files. Runs in a
copy with no price database and no .git. The one live check runs only with
HOME_LIVE=1 and prints a SKIP line otherwise.

Run:  python test_home.py
"""
import datetime as dt
import json
import os
import sys
import tempfile

import home as H
import rotation_members as rm

FAILS = []
N = [0]


def check(name, got, want):
    N[0] += 1
    ok = got == want
    print(f"  {'PASS' if ok else 'FAIL'}  {name}: got {got!r}" + ("" if ok else f", want {want!r}"))
    if not ok:
        FAILS.append(name)


def utc(s):
    return dt.datetime.fromisoformat(s).replace(tzinfo=dt.timezone.utc)


print("# market_state: daylight-saving boundaries, holidays, early closes")
# 2026: DST starts Sun 3/8, ends Sun 11/1
check("Fri 3/6 09:29 EST is pre", H.market_state(utc("2026-03-06T14:29:00")), ("pre", dt.date(2026, 3, 5)))
check("Fri 3/6 09:31 EST is open", H.market_state(utc("2026-03-06T14:31:00")), ("open", dt.date(2026, 3, 6)))
check("Mon 3/9 13:31 UTC = 09:31 EDT is open", H.market_state(utc("2026-03-09T13:31:00")), ("open", dt.date(2026, 3, 9)))
check("Mon 3/9 13:29 UTC = 09:29 EDT is pre, session Fri", H.market_state(utc("2026-03-09T13:29:00")),
      ("pre", dt.date(2026, 3, 6)))
check("Fri 10/30 19:59 UTC = 15:59 EDT is open", H.market_state(utc("2026-10-30T19:59:00"))[0], "open")
check("Fri 10/30 20:01 UTC = 16:01 EDT is closed, session today", H.market_state(utc("2026-10-30T20:01:00")),
      ("closed", dt.date(2026, 10, 30)))
check("Mon 11/2 20:01 UTC = 15:01 EST is still open", H.market_state(utc("2026-11-02T20:01:00"))[0], "open")
check("Mon 11/2 14:29 UTC = 09:29 EST is pre", H.market_state(utc("2026-11-02T14:29:00"))[0], "pre")
check("Sat is closed, session Fri", H.market_state(utc("2026-12-12T16:00:00")), ("closed", dt.date(2026, 12, 11)))
check("03:00 ET on a session day is closed, last session",
      H.market_state(utc("2026-12-08T08:00:00")), ("closed", dt.date(2026, 12, 7)))
check("Good Friday 2026-04-03 is closed", H.market_state(utc("2026-04-03T15:00:00")), ("closed", dt.date(2026, 4, 2)))
check("Thanksgiving 2026-11-26 is closed", H.market_state(utc("2026-11-26T15:00:00")),
      ("closed", dt.date(2026, 11, 25)))
check("day after Thanksgiving closes 13:00 ET", H.market_state(utc("2026-11-27T18:05:00")),
      ("closed", dt.date(2026, 11, 27)))
check("...and is open at 12:55 ET", H.market_state(utc("2026-11-27T17:55:00"))[0], "open")
check("Christmas Eve 2026 (Thu) closes early", H.close_time(dt.date(2026, 12, 24)), dt.time(13))
check("Christmas 2026 (Fri) is a holiday", H.is_session(dt.date(2026, 12, 25)), False)
check("Monday after Christmas: pre-market session is Thu 12/24",
      H.market_state(utc("2026-12-28T13:00:00")), ("pre", dt.date(2026, 12, 24)))
check("July 3 2026 (Fri) is the Independence Day holiday", H.is_session(dt.date(2026, 7, 3)), False)
check("Juneteenth 2027 (Sat) observed Fri 6/18", H.is_session(dt.date(2027, 6, 18)), False)
check("New Year 2028 is a Saturday: Fri 12/31/2027 still trades", H.is_session(dt.date(2027, 12, 31)), True)
check("New Year 2023 was a Sunday: Mon 1/2 closed", H.is_session(dt.date(2023, 1, 2)), False)
check("Easter 2027 is March 28", H.easter(2027), dt.date(2027, 3, 28))
check("MLK 2026 = Jan 19, Memorial 2026 = May 25",
      (dt.date(2026, 1, 19) in H.nyse_holidays(2026), dt.date(2026, 5, 25) in H.nyse_holidays(2026)), (True, True))
check("Columbus Day is a session (federal holiday, not NYSE)", H.is_session(dt.date(2026, 10, 12)), True)
check("session close in UTC follows DST", (H.iso(H.session_close_utc(dt.date(2026, 7, 1))),
                                            H.iso(H.session_close_utc(dt.date(2026, 12, 1)))),
      ("2026-07-01T20:00:00Z", "2026-12-01T21:00:00Z"))

print("\n# share classes and member rows")
check("SSGA BRK.B -> Yahoo BRK-B", rm.candidates("BRK.B", "ssga"), ["BRK-B"])
check("SSGA BF.B -> BF-B", rm.candidates("BF.B", "ssga"), ["BF-B"])
check("issuer BRK.B -> BRK-B", rm.bbg_yahoo("BRK.B"), ["BRK-B"])
rows = H.member_rows([{"sym": "GOOGL", "name": "ALPHABET INC CL A", "w": 0.03},
                      {"sym": "GOOG", "name": "ALPHABET INC CL C", "w": 0.025},
                      {"sym": "GOOGL", "name": "dup line", "w": 0.001},
                      {"sym": "XYZ", "name": "Acme Hold" + "ings 5" + "%", "w": 0.0001}])   # split: the commit guard
check("both Alphabet classes are members, one line each, by ticker",
      [r[0] for r in rows], ["GOOG", "GOOGL", "XYZ"])
check("member rows carry ticker and name only (no weight)", [len(r) for r in rows], [2, 2, 2])
check("an older three-column cache is slimmed and re-sorted",
      H._slim([["MSFT", "Microsoft", 0.05], ["AAPL", "Apple", 0.07]]), [["AAPL", "Apple"], ["MSFT", "Microsoft"]])
check("a name that would trip the commit guard is made safe", rm.guard_trips(json.dumps(rows[2])), False)
check("display name drops suffix and class", H.display_name("ALPHABET INC CL A"), "Alphabet")
check("display name: SSGA '+' and lone S", (H.display_name("AT+T INC"), H.display_name("MCDONALD S CORP"),
                                            H.display_name("COCA COLA CO/THE")), ("AT&T", "Mcdonald's", "Coca Cola"))
check("display name keeps mixed case", H.display_name("Nvidia Corp"), "Nvidia")

print("\n# member-list refresh: at most daily, refuses a list that lost names")
big = [{"sym": "S%03d" % i, "name": "Co %d" % i, "w": 0.002} for i in range(500)]
calls = []


def fetchers(n_spx=500, n_ndx=100, n_dow=30, fail=()):
    def ssga(f):
        calls.append(f)
        if f in fail:
            raise OSError("HTTP 503")
        return "2026-12-07", (big[:n_spx] if f == "SPY" else big[:n_dow]), (n_spx if f == "SPY" else n_dow)

    def inv(f):
        calls.append(f)
        if f in fail:
            raise OSError("HTTP 503")
        return "2026-12-07", big[:n_ndx], n_ndx
    return {"ssga": ssga, "invesco": inv}


doc, err = H.refresh_members(None, fetchers(), "2026-12-08", log=lambda *a: None)
check("first fetch accepted", {k: len(v) for k, v in doc["indices"].items()}, {"spx": 500, "ndx": 100, "dow": 30})
check("no errors", err, {})
calls.clear()
doc2, err = H.refresh_members(doc, fetchers(), "2026-12-08", log=lambda *a: None)
check("same day: no issuer request", calls, [])
check("same day: list unchanged", doc2["indices"], doc["indices"])
doc3, err = H.refresh_members(doc, fetchers(n_spx=480, n_dow=29), "2026-12-09", log=lambda *a: None)
check("lost 20 of 500: refused, cached kept", len(doc3["indices"]["spx"]), 500)
check("refusal is an error naming the counts", "480 names against 500" in err.get("spx", ""), True)
check("lost 1 of 30: accepted", len(doc3["indices"]["dow"]), 29)
check("a refused index is not re-asked the same day", doc3["sources"]["spx"]["checked"], "2026-12-09")
doc4, err = H.refresh_members(None, fetchers(n_spx=100), "2026-12-09", log=lambda *a: None)
check("a short first list is refused", ("spx" in doc4["indices"], "only 100 names" in err.get("spx", "")),
      (False, True))
doc5, err = H.refresh_members(doc, fetchers(fail=("QQQ",)), "2026-12-10", log=lambda *a: None)
check("a failed fetch keeps the cached list", len(doc5["indices"]["ndx"]), 100)
check("...and says so", "HTTP 503" in err.get("ndx", ""), True)
txt = H.members_text(doc, utc("2026-12-08T15:00:00"))
check("members file is valid JSON, one member per line", (len(json.loads(txt)["indices"]["spx"]),
                                                         txt.count('\n   ["S')), (500, 630))
bad = {"indices": {"spx": [["X", "he" + "ld 100 sh" + "ares", 0.1]]}, "sources": {}}   # split: the commit guard
try:
    H.members_text(bad, utc("2026-12-08T15:00:00"))
    check("members_text refuses a guard-tripping line", "no error", "ValueError")
except ValueError:
    check("members_text refuses a guard-tripping line", "ValueError", "ValueError")
with tempfile.TemporaryDirectory() as td:
    p = os.path.join(td, "data", "m.json")
    H.write_atomic(p, txt)
    check("atomic write leaves no temp file", sorted(os.listdir(os.path.dirname(p))), ["m.json"])

print("\n# movers: ranking, ties, share classes, the 90% rule, the bad-tick rule")
S = "2026-12-08"
P = "2026-12-07"


def bars(prev, last, d=S):
    return [(P, prev, prev, prev), (d, last, last, last)]


members = {"spx": [[t, t + " Inc", 0.01] for t in ("AAA", "BBB", "CCC", "DDD", "EEE", "FFF", "GOOGL", "GOOG",
                                                   "HHH", "JJJ", "KKK", "LLL")],
           "ndx": [[t, t, 0.1] for t in ("AAA", "BBB", "CCC", "DDD", "EEE", "FFF", "GOOGL", "GOOG", "HHH", "ZZZ")],
           "dow": [["AAA", "A", 0.5], ["BBB", "B", 0.5]]}
daily = {"AAA": bars(100, 105), "BBB": bars(100, 105), "CCC": bars(100, 103), "DDD": bars(100, 99),
         "EEE": bars(100, 98), "FFF": bars(100, 100), "GOOGL": bars(100, 110), "GOOG": bars(100, 110.5),
         "HHH": bars(100, 150), "JJJ": bars(100, 60), "KKK": bars(100, 97), "LLL": bars(100, 96),
         "ZZZ": bars(100, 101, d=P)}
quotes = {"HHH": (150.5, 100.0), "JJJ": (97.0, 100.0)}


def qfn(t):
    if t not in quotes:
        raise KeyError(t)
    return quotes[t]


errors, degraded = {}, []
mv = H.build_movers(members, daily, qfn, S, "2026-12-08T16:00:00Z", errors, degraded)
spx = mv["spx"]
check("spx top: confirmed +50% first, one Alphabet class, ties by ticker",
      [x["t"] for x in spx["top"]], ["HHH", "GOOG", "AAA", "BBB", "CCC"])
check("spx bottom: unconfirmed -40% dropped", [x["t"] for x in spx["bottom"]], ["LLL", "KKK", "EEE", "DDD", "FFF"])
check("bad tick named in errors", "JJJ bar -40.0% vs quote -3.0%" in errors.get("movers.spx", ""), True)
check("dropped bad tick not priced", (spx["members"], spx["priced"]), (12, 11))
check("adv/dec exclude unchanged", (spx["adv"], spx["dec"]), (6, 4))
check("rows carry t, name, chg_pct, last", sorted(spx["top"][0]), ["chg_pct", "last", "name", "t"])
check("chg_pct is percent vs previous close", spx["top"][0]["chg_pct"], 50.0)
ndx = mv["ndx"]
check("ndx: ZZZ has no bar for the session -> not priced", (ndx["members"], ndx["priced"]), (10, 9))
check("ndx 9 of 10 = 90%: published", (len(ndx["top"]), ndx.get("degraded")), (5, None))
members["ndx"].append(["YYY", "Y", 0.1])
errors, degraded = {}, []
mv = H.build_movers(members, daily, qfn, S, "x", errors, degraded)
check("ndx 9 of 11 under 90%: degraded, no lists", (mv["ndx"]["top"], mv["ndx"]["bottom"], mv["ndx"].get("degraded")),
      ([], [], True))
check("...listed in degraded and errors", ("movers.ndx" in degraded, "9 of 11" in errors.get("movers.ndx", "")),
      (True, True))
check("dow with 2 of 2 priced is fine", (len(mv["dow"]["top"]), mv["dow"]["priced"]), (2, 2))
quotes["JJJ"] = (60.5, 100.0)
errors, degraded = {}, []
mv = H.build_movers(members, daily, qfn, S, "x", errors, degraded)
check("a -40% the quote confirms within 2 points is kept", mv["spx"]["bottom"][0]["t"], "JJJ")
del quotes["HHH"]
errors, degraded = {}, []
mv = H.build_movers(members, daily, qfn, S, "x", errors, degraded)
check("a +50% with no second quote is dropped", "HHH" in [x["t"] for x in mv["spx"]["top"]], False)

print("\n# indices: stale flags and the session sparkline")
now = utc("2026-12-08T16:00:00")      # 11:00 EST, open
open_ts = int(utc("2026-12-08T14:30:00").timestamp())
dly = {s: bars(100, 101) for _k, _n, s in H.INDICES}
dly["^RUT"] = bars(100, 101, d=P)     # no bar for today
spark = [(open_ts - 300, 1.0)] + [(open_ts + 300 * i, 100.0 + i) for i in range(20)]


def intr(sym):
    t = now.timestamp() - (3600 if sym == "^VIX" else 60)
    return {"time": t, "spark": spark}


errs = {}
ix = H.build_indices(dly, intr, dt.date(2026, 12, 8), "open", now, errs)
byk = {r["key"]: r for r in ix}
check("order and keys", [r["key"] for r in ix], ["spx", "ndx", "dow", "rut", "comp", "sox", "vix"])
check("fresh quote is not stale", byk["spx"]["stale"], False)
check("quote an hour old while open is stale", byk["vix"]["stale"], True)
check("no bar for the session: stale, no figures", (byk["rut"]["stale"], byk["rut"]["last"]), (True, None))
check("spark keeps only the session's bars", (len(byk["spx"]["spark"]), byk["spx"]["spark"][0]), (20, 100.0))
check("chg_pct vs previous close", byk["spx"]["chg_pct"], 1.0)
check("missing index named in errors", "^RUT" in errs.get("indices", ""), True)
ix = H.build_indices(dly, intr, dt.date(2026, 12, 8), "closed", utc("2026-12-08T23:00:00"), {})
check("after the close an old quote time is not stale", ix[6]["stale"], False)

print("\n# headlines: window, newest first, de-duplication")
now = utc("2026-12-08T16:00:00")
t0 = int(now.timestamp())
raw = [{"datetime": t0 - 100, "headline": "Fed holds rates", "url": "u1", "source": "A", "summary": "s"},
       {"datetime": t0 - 50, "headline": "Fed holds rates!", "url": "u2", "source": "B", "summary": ""},
       {"datetime": t0 - 200, "headline": "Oil jumps", "url": "u1", "source": "C"},
       {"datetime": t0 - 30 * 3600, "headline": "Old news", "url": "u3"},
       {"datetime": t0 - 10, "headline": "", "url": "u4"},
       {"datetime": t0 - 20, "headline": "No link", "url": ""},
       {"datetime": t0 - 300, "headline": "Jobs report beats", "url": "u5", "summary": "x" * 500},
       "junk"]
hl, nd = H.select_headlines(raw, now)
check("newest copy of a repeated headline survives; repeated url dropped; old, empty, unlinked dropped",
      [h["url"] for h in hl], ["u2", "u5"])
check("summary is capped", len(hl[1]["summary"]) <= H.SUMMARY_MAX, True)
check("t is ISO UTC", hl[0]["t"], "2026-12-08T15:59:10Z")
many = [{"datetime": t0 - i, "headline": "Stocks h%d" % i, "url": "u%d" % i} for i in range(30)]
check("capped at HEADLINES_MAX (20)", len(H.select_headlines(many, now)[0]), 20)

print("\n# headlines: the relevance rule on real headline shapes (Finnhub general, 2026-12-08)")
C = "https://www.cnbc.com/2026/12/08/"
real = [
    ("Amazon testing four-legged delivery robots in Austin", "CNBC", C + "amazon-delivery-robots.html"),
    ("We're taking more profits in one of the market's biggest winners this year", "CNBC",
     "https://www.cnbc.com/investingclub/2026/12/08/taking-more-profits.html"),
    ("How automating retirement savings can help you stay on track: It's like a 'cheat code,' says CFP", "CNBC",
     "https://www.cnbc.com/make-it/2026/12/08/automating-retirement-savings.html"),
    ("US sanctions shipping network it says transported oil for Iran - Reuters", "Reuters",
     "https://www.reuters.com/world/us-sanctions-shipping-network-2026-12-08/"),
    ("Kalshi and Wall Street are building sports indexes, claiming that hedging helps manage risk", "CNBC",
     C + "kalshi-sports-indexes.html"),
    ("China says it will counter new US sanctions over Iran oil purchases", "CNBC", C + "china-iran-sanctions.html"),
    ("PODCAST: The week's biggest money moves", "CNBC", C + "podcast-money-moves.html"),
    ("Cramer's lightning round: I like this chip name", "CNBC", C + "cramer-lightning-round.html"),
    ("Barrick to restart Mali gold mine after deal with junta", "Reuters", "https://www.reuters.com/markets/barrick"),
    ("Kai Cenat signs streaming deal", "CNBC", C + "kai-cenat-deal.html"),
    ("KKR to buy software firm in $4 billion deal", "CNBC", C + "kkr-software-deal.html"),
    ("Shutdown odds rise as Congress misses funding deadline", "CNBC", C + "shutdown-odds.html"),
    ("Watch: Fed chair on the economy", "CNBC", "https://www.cnbc.com/video/2026/12/08/fed-chair.html"),
    ("Treasury yields climb ahead of inflation report", "CNBC", C + "treasury-yields.html"),
    # off-topic wire items seen in the 2026-12-08 17:18 run: a wire source alone admits nothing
    ("Lawyer urges Belgian fugitive to surrender after she escaped jail in daughter's car - Reuters", "Reuters",
     "https://www.reuters.com/world/europe/belgian-fugitive-2026-12-08/"),
    ("What plans does Germany's far-right AfD have for Saxony-Anhalt? - Reuters", "Reuters",
     "https://www.reuters.com/world/europe/afd-saxony-anhalt-2026-12-08/"),
    ("Bank of Japan nears hike as policymakers weigh weak yen - Reuters", "Reuters",
     "https://www.reuters.com/markets/asia/boj-2026-12-08/"),
]
summaries = {"Bank of Japan nears hike as policymakers weigh weak yen - Reuters":
             "The central bank could raise its short-term policy rate this month."}
rraw = [{"datetime": t0 - 60 * (i + 1), "headline": h, "source": s, "url": u, "summary": summaries.get(h, "")}
        for i, (h, s, u) in enumerate(real)]
kept, nd = H.select_headlines(rraw, now)
check("kept: macro/market words in headline or summary, newest first",
      [h["headline"][:24] for h in kept],
      ["US sanctions shipping ne", "China says it will count", "Barrick to restart Mali ",
       "Shutdown odds rise as Co", "Treasury yields climb ah", "Bank of Japan nears hike"])
check("must-drop: the Belgian fugitive and AfD Reuters items",
      [h for h in kept if "Belgian" in h["headline"] or "AfD" in h["headline"]], [])
check("a central-bank item kept on its summary alone", kept[-1]["source"], "Reuters")
check("dropped: robots, Investing Club, Make It, Kalshi, podcast, Cramer, Kai Cenat, KKR, video, 2 wire", nd, 11)
check("no top-up: fewer than the cap is published as is", len(kept), 6)
check("all dropped -> empty list", H.select_headlines(rraw[:3], now), ([], 3))

print("\n# Treasury CSV")
csv_text = 'Date,"1 Mo","2 Yr","10 Yr"\n12/07/2026,4.28,4.79,5.01\n12/04/2026,4.28,4.81,5.01\n'
check("newest first", H.parse_treasury(csv_text), [("2026-12-07", 4.79), ("2026-12-04", 4.81)])
try:
    H.parse_treasury("Date,x\n")
    check("a changed shape raises", "no error", "ValueError")
except ValueError:
    check("a changed shape raises", "ValueError", "ValueError")

print("\n# build(): one section failing does not take the others down")
mprev = {"indices": {k: v for k, v in members.items()},
         "sources": {k: {"checked": "2026-12-08", "asof": "2026-12-07"} for k in members}}
members["ndx"].pop()
quotes["HHH"] = (150.5, 100.0)
macro_daily = {m[2]: [(P, None, None, 4.0), (S, None, None, 4.1)] for m in H.MACRO}


def daily_fn(syms):
    if "AAA" in syms:
        raise RuntimeError("Yahoo down for members")
    out = {s: dly[s] for s in syms if s in dly}
    out.update({s: macro_daily[s] for s in syms if s in macro_daily})
    return out


def news_fn(token):
    raise OSError("HTTP 401 for token=" + token)


def treasury_fn(y):
    return csv_text


payload, mdoc = H.build(now=utc("2026-12-08T16:00:00"), members_prev=mprev, member_fetchers=fetchers(),
                        daily_fn=daily_fn, intraday_fn=intr, quote_fn=qfn, treasury_fn=treasury_fn,
                        news_fn=news_fn, token="SECRETKEY123", log=lambda *a: None)
check("top-level keys", sorted(payload), sorted(["generated_at", "session", "market_state", "source", "note",
                                                  "indices", "movers", "members_asof", "macro_strip", "headlines",
                                                  "errors", "degraded", "next_refresh", "headlines_dropped"]))
check("session and state", (payload["session"], payload["market_state"]), ("2026-12-08", "open"))
check("indices still built", sum(1 for r in payload["indices"] if r["last"] is not None), 6)
check("movers degraded (no member quotes)", sorted(x for x in payload["degraded"] if x.startswith("movers")),
      ["movers.dow", "movers.ndx", "movers.spx"])
check("macro strip built", [m["key"] for m in payload["macro_strip"] if m["last"] is not None],
      [m[0] for m in H.MACRO])
check("yield change in pp, others in %", (payload["macro_strip"][1]["chg"], payload["macro_strip"][3]["chg"]),
      (0.1, 2.5))
check("2-year from Treasury, dated, end of day",
      (payload["macro_strip"][0]["last"], payload["macro_strip"][0]["chg"], payload["macro_strip"][0]["asof"],
       payload["macro_strip"][0]["intraday"]), (4.79, -0.02, "2026-12-07", False))
check("headlines failed, key scrubbed", ("SECRETKEY123" in json.dumps(payload), payload["headlines"],
                                          "headlines" in payload["degraded"]), (False, [], True))
check("members_asof from the cached sources", payload["members_asof"], {"spx": "2026-12-07", "ndx": "2026-12-07",
                                                                       "dow": "2026-12-07"})
p2, _ = H.build(now=utc("2026-12-08T16:00:00"), members_prev=mprev, member_fetchers=fetchers(),
                daily_fn=lambda s: (_ for _ in ()).throw(RuntimeError("all down")), intraday_fn=intr, quote_fn=qfn,
                treasury_fn=lambda y: (_ for _ in ()).throw(OSError("treasury down")),
                news_fn=lambda t: [{"datetime": t0 - 5, "headline": "Stocks open flat", "url": "u9"}],
                token=None, log=lambda *a: None)
check("no key: headlines empty with an error", (p2["headlines"], "FINNHUB_API_KEY" in p2["errors"]["headlines"]),
      ([], True))
check("every quote source down: indices and macro degraded, payload still written",
      sorted(x for x in p2["degraded"] if not x.startswith("movers")), ["headlines", "indices", "macro_strip"])
p3, _ = H.build(now=utc("2026-12-08T16:00:00"), members_prev=mprev, member_fetchers=fetchers(),
                daily_fn=daily_fn, intraday_fn=lambda s: (_ for _ in ()).throw(OSError("5m down")),
                quote_fn=qfn, treasury_fn=treasury_fn,
                news_fn=lambda t: [{"datetime": t0 - 5, "headline": "Stocks open flat", "url": "u9"}],
                token="k", log=lambda *a: None)
check("intraday read down: levels kept, spark empty, marked stale while open",
      (p3["indices"][0]["last"], p3["indices"][0]["spark"], p3["indices"][0]["stale"]), (1.01e2, [], True))
check("headlines with a key", [h["headline"] for h in p3["headlines"]], ["Stocks open flat"])

print("\n# review 2026-12-08: key scrub, members write, basis, asof, next_refresh, macro quote times")
key = "fakeKEY0123456789abcdef"
msg = "x" * 150 + key + " tail"            # the key straddles the 160-character cut
w = H._why(OSError(msg), key)
check("a key straddling the cut leaves no prefix", ("fakeKEY" in w, "***" in w), (False, True))
with tempfile.TemporaryDirectory() as td:
    pay = {"errors": {}, "x": 1}
    trip = {"indices": {"spx": [["X", "he" + "ld 100 sh" + "ares"]]}, "sources": {}}   # split: the commit guard
    H.write_outputs(pay, trip, None, os.path.join(td, "home.json"), os.path.join(td, "m.json"))
    check("a members write that trips the guard does not stop home.json",
          (os.path.exists(os.path.join(td, "home.json")), os.path.exists(os.path.join(td, "m.json"))), (True, False))
    check("...and is recorded in errors", "guard" in json.load(open(os.path.join(td, "home.json")))["errors"]
          .get("members", ""), True)
check("next_refresh: open 11:00 EST -> 11:03 EST slot", H.iso(H.next_refresh(utc("2026-12-08T16:00:00"))),
      "2026-12-08T16:03:00Z")
check("next_refresh: after the last slot -> 22:00 UTC", H.iso(H.next_refresh(utc("2026-12-08T20:40:00"))),
      "2026-12-08T22:00:00Z")
check("next_refresh: Friday night -> Monday 11:30 UTC", H.iso(H.next_refresh(utc("2026-12-11T23:00:00"))),
      "2026-12-14T11:30:00Z")
check("next_refresh: summer 09:03 EDT is 13:03 UTC", H.iso(H.next_refresh(utc("2026-07-01T12:00:00"))),
      "2026-07-01T13:03:00Z")
check("payload carries next_refresh", payload["next_refresh"], "2026-12-08T16:03:00Z")
check("open: basis today on indices and movers",
      ({r["basis"] for r in payload["indices"]}, {b["basis"] for b in payload["movers"].values()}),
      ({"today"}, {"today"}))
pq = dict(p3["indices"][0])
check("open: movers asof is the index's own quote time",
      [p["movers"]["spx"]["asof"] for p in (payload,)], [payload["indices"][0]["quote_time"]])
pp, _ = H.build(now=utc("2026-12-08T12:00:00"), members_prev=mprev, member_fetchers=fetchers(),
                daily_fn=lambda s: {k: [("2026-12-04", None, None, 99.0), (P, None, None, 100.0)] for k in s}, intraday_fn=intr, quote_fn=qfn,
                treasury_fn=treasury_fn, news_fn=None, token=None, log=lambda *a: None)
check("pre-market: basis previous session", ({r["basis"] for r in pp["indices"]},
                                             {b["basis"] for b in pp["movers"].values()}),
      ({"previous session"}, {"previous session"}))
check("pre-market: movers asof is the previous session's close", pp["movers"]["spx"]["asof"], "2026-12-07T21:00:00Z")
pw, _ = H.build(now=utc("2026-12-12T16:00:00"), members_prev=mprev, member_fetchers=fetchers(),
                daily_fn=lambda s: {}, intraday_fn=intr, quote_fn=qfn, treasury_fn=treasury_fn,
                news_fn=None, token=None, log=lambda *a: None)
check("Saturday: basis previous session", {b["basis"] for b in pw["movers"].values()}, {"previous session"})
qt_epoch = int(utc("2026-12-08T15:58:00").timestamp())


def last_fn(sym):
    if sym == "CL=F":
        return {"last": 81.39, "prev": 81.59, "time": qt_epoch}
    if sym == "GC=F":
        raise OSError("timeout")
    return {"last": None, "prev": None, "time": None}


errs = {}
mac = H.build_macro({"CL=F": [(P, None, None, 81.59), (S, None, None, 81.59)],
                     "GC=F": [(P, None, None, 3784.8), (S, None, None, 3801.4)]},
                    treasury_fn, dt.date(2026, 12, 8), errs, last_fn=last_fn)
mk = {m["key"]: m for m in mac}
check("WTI: the last trade, not a lagging daily bar", (mk["wti"]["last"], mk["wti"]["chg"]), (81.39, -0.25))
check("WTI carries its quote time", mk["wti"]["quote_time"], "2026-12-08T15:58:00Z")
check("gold: last-trade read failed -> daily bar, no quote time, said in errors",
      (mk["gold"]["last"], mk["gold"]["quote_time"], "daily bar used" in errs.get("macro.gold", "")),
      (3801.4, None, True))
check("headlines_dropped in the payload", (p3["headlines_dropped"], payload["headlines_dropped"]), (0, 0))
p4, _ = H.build(now=utc("2026-12-08T16:00:00"), members_prev=mprev, member_fetchers=fetchers(),
                daily_fn=daily_fn, intraday_fn=intr, quote_fn=qfn, treasury_fn=treasury_fn,
                news_fn=lambda t: rraw[:3], token="k", log=lambda *a: None)
check("all headlines dropped: empty, a plain note, not an error",
      (p4["headlines"], p4["headlines_dropped"], "relevance rule" in p4.get("headlines_note", ""),
       "headlines" in p4["errors"]), ([], 3, True, False))

print("\n# live (network)")
if os.environ.get("HOME_LIVE") == "1":
    lp, _ = H.build(members_prev=H.load_json(H.MEMBERS_PATH), member_fetchers=H.default_member_fetchers(),
                    daily_fn=H.yahoo_daily, intraday_fn=H.yahoo_intraday, quote_fn=H.yahoo_quote,
                    treasury_fn=H.treasury_csv, news_fn=H.finnhub_general,
                    token=os.environ.get("FINNHUB_API_KEY"), log=lambda *a: None)
    check("live: S&P 500 priced", lp["indices"][0]["last"] is not None, True)
    check("live: S&P 500 members priced >= 90%", lp["movers"]["spx"]["priced"] >= 0.9 * lp["movers"]["spx"]["members"],
          True)
else:
    print("  SKIP  live Yahoo/issuer/Treasury/Finnhub reads (set HOME_LIVE=1 to run them)")

print()
if FAILS:
    print(f"FAILED: {len(FAILS)} of {N[0]} check(s): {', '.join(FAILS)}")
    sys.exit(1)
print(f"all {N[0]} tests passed")
