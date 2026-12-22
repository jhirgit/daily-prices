#!/usr/bin/env python3
"""health.py -- one public-safe line per payload: there, fresh, full, errored (review M1).

Five failure paths shipped a fresh-stamped payload with no alert (review M1,
2026-09-26): a swallowed regime-layer exception, the continue-on-error rotation
steps, EDGAR errors that exit 0, per-name price lag, and a news feed whose key
expired. Each one reads FRESH on the board because its generated_at is fresh.

This reads what the run just wrote and emits data/health.json:

    session     SPY's last bar (latest.json), the session every EOD payload
                should speak for
    status      "ok" or "degraded"; `degraded` lists why, one line each
    warnings    worth a look, not a failure (options payload near its cap)
    steps       the outcomes of continue-on-error workflow steps, from the
                STEP_OUTCOMES env ("rotation_members=success rotation_phase=failure")
    jobs        the results of the workflow's other jobs, from the JOB_OUTCOMES env
    payloads    per file: present, bytes, generated_at, asof, rows, errors
    due_session the session the most recent 22:00 UTC slot was for, from the NYSE
                calendar: `session` behind it means the whole pipeline stopped
    stale_after when the next health.json is overdue; a reader past this instant
                holds an old file, whatever its status says
    close_check Yahoo's stored closes against Finnhub's previous closes

Run it LAST: it judges what the earnings and options jobs committed too.

Degraded when: `session` trails `due_session`; an EOD payload is missing, unreadable
or undated; its asof trails the session; a job did not succeed; a ticker's stored
history could not be squared with its latest prices; the close check fails; the regime layer failed; more than LAG_SHARE of the tickers.txt names
in latest.json trail the session; EDGAR detection errored or a print is
overdue; more than NEWS_DEAD_SHARE of news names are unavailable (an expired
key); a continue-on-error step failed.

PUBLIC REPO: counts, dates, percentages and ticker symbols (already in tickers.txt) only.
Exception text is reduced to its type (review L7). Never exits non-zero unless
--strict, so it can never cost the price commit.

    python health.py              # write data/health.json
    python health.py --strict     # ...and exit 1 when degraded
"""
import argparse
import datetime as dt
import json
import os
import re
import sys

import pricedb
from fallback_guard import SLOT_UTC, due_session
from home import is_session, prev_session, to_et

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")
TICKERS = os.path.join(HERE, "tickers.txt")

LAG_SHARE = 0.05          # resilience F3: >5% of names behind = a partial fetch outage
NEWS_DEAD_SHARE = 0.5     # most names unavailable = the key or the feed is gone
OPTIONS_WARN_SHARE = 0.9  # review M2: warn at 90% of options_flow's hard cap
# intl_fx weights: warn this long after the filing period (board cutoff 200). From the
# real cadence (12/7/26 third review, N5): N-PORT is public for each fund's fiscal
# quarter-end month only, so the next public period ends ~92 days later; it is filed up
# to 60 days after that period, EDGAR is listed weekly (intl_fx.STALE_DAYS, 7), plus 14
# days' slack for a late filing: 92 + 60 + 7 + 14 = 173 -> 175. In normal operation a
# period is replaced by ~159 days, so this fires only when a refresh is really behind.
INTL_FX_WARN_DAYS = 175
# The run and its two follow-on jobs take ~35 minutes; the Worker may run a dead close
# twice more. Three hours after the slot, a missing health.json is a stopped pipeline.
STALE_AFTER_H = 3
# One settled close, two sources: Finnhub's previous close (intraday.json) and Yahoo's
# stored close for the same session. In the 2026-12-21 snapshot 297 of 301 names agreed;
# the other four were over-the-counter lines, which the two sources mark differently.
CLOSE_TOL = 0.005
CLOSE_OFF_SHARE = 0.05    # more names off than this = the session's closes are wrong, not one name
OTC = re.compile(r"[A-Z]{4}[FY]$")      # five letters ending F or Y: an over-the-counter foreign line
FUND_ERROR_SHARE = 0.2    # fundamentals.json: more names than this errored = SEC was down


# EOD payloads: (file, how its session is read). Written by the 22:00 job and
# its siblings, so each should speak for latest.json's session.
EOD = [
    ("latest.json", lambda j: j.get("session")),
    ("technicals.json", lambda j: (j.get("regime") or {}).get("asof")),
    ("closes.json", lambda j: j.get("asof")),
    # SPY's row: the newest row of any ticker is an FX or crypto bar, a day ahead of the session
    ("crowd.json", lambda j: ((j.get("tickers") or {}).get("SPY") or {}).get("asof")),
    ("rotation_members.json", lambda j: j.get("asof")),
    ("rotation_phase.json", lambda j: j.get("asof")),
    ("rotation_corr.json", lambda j: j.get("asof")),
    ("rotation_fundamentals.json", lambda j: j.get("asof")),     # B1, 2026-11-20
    ("exhaustion.json", lambda j: j.get("asof")),
    ("event_view.json", lambda j: j.get("asof")),    # 2026-12-01, jr-dash event view card
    ("thesis_gauge.json", lambda j: j.get("asof")),
    ("flows.json", lambda j: j.get("asof")),
    ("options_flow.json", lambda j: j.get("as_of")),
    ("earnings_dates.json", lambda j: (j.get("generated_at") or "")[:10] or None),
    ("earnings_detected.json", lambda j: (j.get("generated_at") or "")[:10] or None),
]
# Written by the 22:50 valuation workflow, after this file: judged against the session
# before, by generated_at.
NEXT_SLOT = ["fundamentals.json", "valuation.json"]
# Other payloads the board reads, on their own cadence: reported, not judged
# against the session.
OTHER = ["overnight.json", "news.json", "intraday.json", "insiders_12m.json", "home.json"]
# home.py's cached index member lists: warn when an index's list is older than this
MEMBERS_WARN_DAYS = 7
# Steps whose failure is reported, never counted as degraded: the landing tab's quick
# hits refresh every 30 minutes and carry their own errors (2026-12-08 review item 6).
INFO_STEPS = {"home"}


def _rows(j):
    for k in ("tickers", "names", "rows", "quotes", "dates", "groups"):
        v = j.get(k)
        if isinstance(v, (list, dict)):
            if k == "groups":
                return sum(len(g.get("items") or []) for g in v)
            return len(v)
    return None


def _err_type(text):
    """'KeyError: something' -> 'KeyError'. Never repeats exception text."""
    m = re.match(r"\s*([A-Za-z_][A-Za-z0-9_.]*)", str(text or ""))
    return m.group(1) if m else "error"


def load_tickers(path=TICKERS):
    out = set()
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            t = line.split("#", 1)[0].strip().upper()
            if t:
                out.add(t)
    return out


def parse_steps(s):
    """'a=success b=failure' -> {'a': 'success', 'b': 'failure'}; junk is ignored."""
    out = {}
    for part in (s or "").split():
        k, sep, v = part.partition("=")
        if sep and k and v:
            out[k] = v
    return out


def _read(path):
    try:
        with open(path, encoding="utf-8") as fh:
            j = json.load(fh)
        return (j, None) if isinstance(j, dict) else (None, "not a JSON object")
    except FileNotFoundError:
        return None, "missing"
    except Exception as e:  # noqa: BLE001
        return None, "unreadable (%s)" % type(e).__name__


def stale_after(now):
    """STALE_AFTER_H past the first session slot after `now`, as an ISO instant."""
    d = now.date() if now.time() < SLOT_UTC else now.date() + dt.timedelta(days=1)
    while not is_session(d):
        d += dt.timedelta(days=1)
    t = dt.datetime.combine(d, SLOT_UTC, tzinfo=dt.timezone.utc) + dt.timedelta(hours=STALE_AFTER_H)
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def close_check(quotes, conn):
    """Finnhub's previous close against the stored Yahoo close of the SAME session.

    A quote's previous close belongs to the session before the quote's own Eastern date,
    so a line that last traded days ago is compared on its own dates."""
    out = {"tolerance_pct": CLOSE_TOL * 100, "compared": 0, "no_stored_close": 0, "off": [], "off_otc": []}
    sessions = set()
    for q in quotes:
        t, pc, qt = q.get("ticker"), q.get("prev_close"), q.get("quote_time")
        if not t or not pc or pc <= 0 or not qt:
            continue
        day = prev_session(to_et(dt.datetime.fromisoformat(qt.replace("Z", "+00:00"))).date()).isoformat()
        row = conn.execute("SELECT close FROM daily_prices WHERE ticker=? AND date=?", (t, day)).fetchone()
        if not row or not row[0]:
            out["no_stored_close"] += 1
            continue
        out["compared"] += 1
        sessions.add(day)
        diff = row[0] / pc - 1.0
        if abs(diff) > CLOSE_TOL:
            out["off_otc" if OTC.match(t) else "off"].append(
                {"ticker": t, "session": day, "yahoo_vs_finnhub_pct": round(diff * 100, 2)})
    out["session"] = max(sessions, default=None)
    return out


def options_size_fail():
    try:
        import options_flow
        return options_flow.SIZE_FAIL
    except Exception:  # noqa: BLE001
        return 300 * 1024


def build(data=DATA, tickers_path=TICKERS, steps_env=None, now=None, jobs_env=None, db=None):
    """`db`: the price database for the close check; None skips it (tests)."""
    now = now or dt.datetime.now(dt.timezone.utc)
    degraded, warnings, payloads = [], [], {}
    docs = {}
    for name in [f for f, _ in EOD] + NEXT_SLOT + OTHER:
        path = os.path.join(data, name)
        j, why = _read(path)
        docs[name] = j
        rec = {"present": j is not None}
        if j is None:
            rec["problem"] = why
        else:
            rec["bytes"] = os.path.getsize(path)
            rec["generated_at"] = j.get("generated_at") or j.get("as_of")
            rec["rows"] = _rows(j)
        payloads[name] = rec

    latest = docs.get("latest.json") or {}
    session = latest.get("session")
    due = due_session(now).isoformat()
    if latest and (session or "") < due:
        degraded.append("latest.json's session is %s; the most recent 22:00 UTC run was due to publish %s" % (session, due))
    for name, asof_of in EOD:
        j, rec = docs[name], payloads[name]
        if j is None:
            degraded.append("%s %s" % (name, rec["problem"]))
            continue
        try:
            rec["asof"] = asof_of(j)
        except Exception:  # noqa: BLE001
            rec["asof"] = None
        if session and rec["asof"] and rec["asof"] < session:
            degraded.append("%s speaks for %s, behind the %s session" % (name, rec["asof"], session))
        elif not rec["asof"] and "error" not in (j.get("regime") or {}):     # the regime error has its own line
            degraded.append("%s carries no session date" % name)

    for name in NEXT_SLOT:
        j, rec = docs[name], payloads[name]
        if j is None:
            degraded.append("%s %s" % (name, rec["problem"]))
            continue
        rec["asof"] = (j.get("generated_at") or "")[:10] or None
        want = prev_session(dt.date.fromisoformat(session)).isoformat() if session else ""
        if (rec["asof"] or "") < want:
            degraded.append("%s was written %s, before the %s session's run" % (name, rec["asof"], want))
        n, bad = rec["rows"] or 0, len(j.get("errors") or {})
        if bad:
            rec["errors"] = {"names": bad}
        if not n or bad / (n + bad) > FUND_ERROR_SHARE:
            degraded.append("%s: %d names, %d errored (source down?)" % (name, n, bad))

    # Tickers fetch_prices could not re-base (written by every close; absent before the first).
    uns, _ = _read(os.path.join(data, "rebase_unsure.json"))
    for t, r in sorted(((uns or {}).get("tickers") or {}).items()):
        if r.get("status") == "close-mismatch":
            degraded.append("prices: %s's close on %s moved x%s with no split event; its older history may be "
                            "on another basis (repair_adj.py)" % (t, r.get("date"), r.get("close_ratio")))
        else:
            warnings.append("prices: %s's window does not reach its stored history; older rows not re-based "
                            "(repair_adj.py)" % t)

    check = None
    if db:
        try:
            conn = pricedb.connect(db, readonly=True)
            try:
                check = close_check((docs.get("intraday.json") or {}).get("quotes") or [], conn)
            finally:
                conn.close()
        except Exception as e:  # noqa: BLE001
            warnings.append("the Yahoo / Finnhub close check did not run (%s)" % type(e).__name__)
    if check:
        off = check["off"]
        if off:
            many = len(off) > CLOSE_OFF_SHARE * check["compared"] or any(x["ticker"] == "SPY" for x in off)
            shown = ", ".join("%s %+.2f%%" % (x["ticker"], x["yahoo_vs_finnhub_pct"]) for x in off[:10])
            (degraded if many else warnings).append(
                "closes: %d of %d stored Yahoo closes differ from Finnhub's previous close by more than %.1f%%: %s%s"
                % (len(off), check["compared"], CLOSE_TOL * 100, shown, " ..." if len(off) > 10 else ""))
        if not check["compared"]:
            warnings.append("the Yahoo / Finnhub close check had nothing to compare")

    # latest.json: names in tickers.txt whose own bar trails the session.
    if latest:
        try:
            covered = load_tickers(tickers_path)
        except OSError:
            covered = set()
        lag = [r["ticker"] for r in latest.get("lagging") or [] if r.get("ticker") in covered]
        n = sum(1 for r in latest.get("tickers") or [] if r.get("ticker") in covered)
        payloads["latest.json"]["errors"] = {"lagging": lag}
        if n and len(lag) / n > LAG_SHARE:
            degraded.append("latest.json: %d of %d covered names trail the %s session"
                            % (len(lag), n, session))

    tech = docs.get("technicals.json") or {}
    if "error" in (tech.get("regime") or {}):
        et = _err_type(tech["regime"]["error"])
        payloads["technicals.json"]["errors"] = {"regime": et}
        degraded.append("technicals.json: the regime layer failed (%s); ladders render nothing" % et)

    for name in ("rotation_members.json", "rotation_phase.json", "rotation_corr.json"):
        j = docs.get(name) or {}
        if j.get("errors"):
            payloads[name]["errors"] = {"rows": sorted(j["errors"])}
    # B1 (2026-11-20): an issuer whose EVERY fund file failed has changed shape or gone away
    for k, v in sorted(((docs.get("rotation_members.json") or {}).get("issuer_files") or {}).items()):
        if (v or {}).get("status") == "failed":
            degraded.append("rotation_members.json: every %s holdings file failed (%d funds; source changed?)"
                            % (k, len(v.get("failed") or [])))
    cst = (docs.get("rotation_members.json") or {}).get("store") or {}
    if cst.get("store") == "partial" or cst.get("warning"):
        warnings.append("rotation_members.json constituents store: %s" % (cst.get("warning") or "partial"))
    rf = docs.get("rotation_fundamentals.json") or {}
    if rf.get("status") in ("partial", "failed"):
        payloads["rotation_fundamentals.json"]["errors"] = {"status": rf["status"]}
        (degraded if rf["status"] == "failed" else warnings).append(
            "rotation_fundamentals.json is %s (see its error field)" % rf["status"])
    # M1 (2026-11-20): the economic-data payload (macro.py). Reported when the file exists or the macro step
    # ran: its asof (the run date) must not trail the session; one line per core series not ok, summarised past
    # five; calendar-source and futures-strip failures each get a line. Series ids and dates only (public-safe).
    mac, why = _read(os.path.join(data, "macro.json"))
    ran_macro = "macro" in parse_steps(steps_env if steps_env is not None else os.environ.get("STEP_OUTCOMES"))
    if mac is not None or ran_macro:
        rec = {"present": mac is not None}
        if mac is None:
            rec["problem"] = why
            degraded.append("macro.json %s" % why)
        else:
            rec.update({"bytes": os.path.getsize(os.path.join(data, "macro.json")), "generated_at": mac.get("generated_at"),
                        "asof": mac.get("asof"), "rows": len(mac.get("series") or {})})
            rec["errors"] = {"counts": mac.get("counts") or {},
                             "not_ok": sorted(k for k, r in (mac.get("series") or {}).items() if (r or {}).get("status") != "ok")}
            if session and rec["asof"] and rec["asof"] < session:
                degraded.append("macro.json speaks for %s, behind the %s session" % (rec["asof"], session))
            core = [x for x in mac.get("degraded") or [] if x.startswith("core series ")]
            rest = [x for x in mac.get("degraded") or [] if not x.startswith("core series ")]
            if len(core) > 5:
                core = ["%d core series not ok: %s" % (len(core), ", ".join(x[len("core series "):].split(":")[0] for x in core))]
            for line in core + rest:
                degraded.append("macro.json: " + line)
        payloads["macro.json"] = rec

    # 2026-12-07 (review 3a): the international funds' currency weights (intl_fx.py --refresh,
    # weekly per fund, continue-on-error). A warning per fund whose last refresh errored or
    # whose filing period is more than INTL_FX_WARN_DAYS old -- well before the board's own
    # cutoff (intl_fx.WEIGHTS_MAX_AGE, 200 days) turns its Local cells to dashes. Error
    # text is reduced to its type; tickers and dates only.
    ifx, why = _read(os.path.join(data, "intl_fx_weights.json"))
    if ifx is not None or "intl_fx" in parse_steps(steps_env if steps_env is not None
                                                   else os.environ.get("STEP_OUTCOMES")):
        rec = {"present": ifx is not None}
        if ifx is None:
            rec["problem"] = why
            warnings.append("intl_fx_weights.json %s" % why)
        else:
            rec.update({"bytes": os.path.getsize(os.path.join(data, "intl_fx_weights.json")),
                        "generated_at": ifx.get("generated_at"), "rows": len(ifx.get("funds") or {})})
            errs, old = {}, {}
            for t, f in sorted((ifx.get("funds") or {}).items()):
                f = f or {}
                if f.get("error_last"):
                    errs[t] = _err_type(f["error_last"])
                    warnings.append("intl_fx_weights.json: %s refresh failed (%s) on %s; older weights kept"
                                    % (t, errs[t], f.get("error_at") or "?"))
                try:
                    age = (now.date() - dt.date.fromisoformat(f.get("period") or "")).days
                except ValueError:
                    age = None
                if age is None or age > INTL_FX_WARN_DAYS:
                    old[t] = f.get("period")
                    warnings.append("intl_fx_weights.json: %s weights are from a filing period of %s "
                                    "(over %d days old)" % (t, f.get("period"), INTL_FX_WARN_DAYS))
                if f.get("refused"):
                    warnings.append("intl_fx_weights.json: %s newer filing (period %s) not accepted; "
                                    "older weights kept (intl_fx.py --refresh --accept %s if the fund "
                                    "really changed)" % (t, (f["refused"] or {}).get("period"), t))
            rec["errors"] = {"refresh": errs, "old": old}
        payloads["intl_fx_weights.json"] = rec
    # N3 (third review): an exchange-rate move beyond intl_fx.FX_JUMP_LIMIT that is not on
    # the hand-kept bad-print list is KEPT in the figures; a recent one is a warning so a
    # person looks (and lists it in intl_fx.KNOWN_BAD_FX if it is a bad print).
    # The report lists only jumps inside the longest window (intl_fx.JUMP_SESSIONS).
    filt = ((tech.get("regime") or {}).get("intl_fx_filter") or {}) if isinstance(tech, dict) else {}
    for sym, lst in sorted((filt.get("unlisted_jumps") or {}).items()):
        for d, m in lst or []:
            if isinstance(d, str):
                warnings.append("technicals.json: %s moved %+.1f%% on the %s session, over the %.0f%% "
                                "review limit and not on the bad-print list; kept" % (sym, m * 100, d,
                                                                                    (filt.get("limit") or 0) * 100))

    det = docs.get("earnings_detected.json") or {}
    c = det.get("counts") or {}
    if det:
        payloads["earnings_detected.json"]["errors"] = {"edgar": c.get("errors", 0),
                                                        "overdue": c.get("overdue", 0)}
        if c.get("errors"):
            degraded.append("earnings_detected.json: %d EDGAR error(s)" % c["errors"])
        if c.get("overdue"):
            degraded.append("earnings_detected.json: %d print(s) overdue" % c["overdue"])
    dates = docs.get("earnings_dates.json") or {}
    if dates.get("errors"):
        payloads["earnings_dates.json"]["errors"] = {"names": sorted(dates["errors"])}

    news = docs.get("news.json") or {}
    if news:
        un = news.get("unavailable") or []
        tot = len(news.get("names") or {}) + len(news.get("empty") or []) + len(un)
        payloads["news.json"]["errors"] = {"unavailable": len(un), "of": tot}
        if tot and len(un) / tot > NEWS_DEAD_SHARE:
            degraded.append("news.json: %d of %d names unavailable (key or feed down?)" % (len(un), tot))

    ovn = docs.get("overnight.json") or {}
    if ovn:
        dead = [i.get("ticker") for g in ovn.get("groups") or [] for i in g.get("items") or []
                if i.get("last") is None]
        payloads["overnight.json"]["errors"] = {"no_quote": dead}

    intr = docs.get("intraday.json") or {}
    if intr.get("errors"):
        payloads["intraday.json"]["errors"] = {"count": len(intr["errors"])}

    # 2026-12-08: the landing tab's quick hits (home.py; intraday, pre-market and after the close).
    # Reported, not judged against the session: its sections that failed, and a warning when
    # one of the cached index member lists has not been refreshed in MEMBERS_WARN_DAYS.
    hom = docs.get("home.json") or {}
    if hom:
        payloads["home.json"]["asof"] = hom.get("session")
        payloads["home.json"]["errors"] = {"degraded": list(hom.get("degraded") or []),
                                           "sections": sorted(hom.get("errors") or {})}
    mem, why = _read(os.path.join(data, "index_members.json"))
    if mem is not None:
        for k, src in sorted((mem.get("sources") or {}).items()):
            try:
                age = (now.date() - dt.date.fromisoformat((src or {}).get("asof") or "")).days
            except ValueError:
                age = None
            if age is None or age > MEMBERS_WARN_DAYS:
                warnings.append("index_members.json: the %s member list is from %s (over %d days old)"
                                % (k, (src or {}).get("asof"), MEMBERS_WARN_DAYS))

    ins = docs.get("insiders_12m.json") or {}
    if ins:
        bad = sorted(t for t, v in (ins.get("tickers") or {}).items() if (v or {}).get("status") == "error")
        payloads["insiders_12m.json"]["errors"] = {"fetch_error": bad}

    opt = payloads["options_flow.json"]
    if opt.get("bytes"):
        cap = options_size_fail()
        opt["cap_share"] = round(opt["bytes"] / cap, 3)
        if opt["bytes"] >= OPTIONS_WARN_SHARE * cap:
            per = opt["bytes"] / max(opt.get("rows") or 1, 1)
            warnings.append("options_flow.json is %.0f%% of its %d KB cap (~%d names of headroom)"
                            % (100 * opt["bytes"] / cap, cap // 1024, max(0, int((cap - opt["bytes"]) / per))))

    steps = parse_steps(steps_env if steps_env is not None else os.environ.get("STEP_OUTCOMES"))
    for k, v in sorted(steps.items()):
        if v == "failure" and k in INFO_STEPS:
            warnings.append("step %s failed (informational; its payload says what failed)" % k)
        elif v == "failure":
            degraded.append("step %s failed (continue-on-error; its payload is yesterday's)" % k)
    jobs = parse_steps(jobs_env if jobs_env is not None else os.environ.get("JOB_OUTCOMES"))
    for k, v in sorted(jobs.items()):
        if v != "success":
            degraded.append("job %s: %s" % (k, v))

    return {
        "generated_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "session": session,
        "due_session": due,
        "stale_after": stale_after(now),
        "status": "degraded" if degraded else "ok",
        "degraded": degraded,
        "warnings": warnings,
        "steps": steps,
        "jobs": jobs,
        "close_check": check,
        "note": ("Public-safe pipeline health (review M1): counts, dates, percentages and ticker symbols "
                 "only. `asof` is the session a payload speaks for; EOD payloads should equal "
                 "`session`. Degraded = something shipped fresh-stamped but short or stale, or the "
                 "run did not happen. Past `stale_after` this file itself is old: treat it as degraded."),
        "payloads": payloads,
    }


def main(argv=None, now=None):
    ap = argparse.ArgumentParser(description="Write data/health.json.")
    ap.add_argument("--data", default=DATA)
    ap.add_argument("--tickers", default=TICKERS)
    ap.add_argument("--db", default=pricedb.DEFAULT_DB, help="price database for the close check")
    ap.add_argument("--out", default=os.path.join(DATA, "health.json"))
    ap.add_argument("--strict", action="store_true", help="exit 1 when degraded")
    a = ap.parse_args(argv)
    doc = build(a.data, a.tickers, now=now, db=a.db)
    with open(a.out, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=1)
        fh.write("\n")
    print("health: %s (session %s) -> %s" % (doc["status"].upper(), doc["session"], a.out))
    for line in doc["degraded"]:
        print("  DEGRADED  " + line)
    for line in doc["warnings"]:
        print("  warn      " + line)
    return 1 if (a.strict and doc["degraded"]) else 0


if __name__ == "__main__":
    sys.exit(main())
