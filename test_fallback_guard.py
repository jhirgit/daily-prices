#!/usr/bin/env python3
"""
fallback_guard.py: a late GitHub delivery works only when the close is missing. Offline.

Run:  python test_fallback_guard.py
"""

import contextlib
import datetime as dt
import io
import os
import sys
import tempfile

import fallback_guard as G

FAILS = []


def check(name, got, want):
    ok = got == want
    print(f"  {'PASS' if ok else 'FAIL'}  {name}: got {got!r}" + ("" if ok else f", want {want!r}"))
    if not ok:
        FAILS.append(name)


def at(s):
    return dt.datetime.fromisoformat(s + ":00+00:00")


def runs(now, session, gen):
    return G.decide({"session": session, "generated_at": gen}, at(now))[0]


MON = ("2026-12-14", "2026-12-14T22:09:00Z")       # the Worker published Monday's close
print("# the cron of Monday 12/14, delivered late, when Monday's close is already published")
for hhmm in ("03:00", "09:43", "15:56", "21:22"):
    check("delivered Tuesday %s UTC: skip" % hhmm, runs("2026-12-15T" + hhmm, *MON), False)
print("# ...and when it is not")
for hhmm in ("03:00", "09:43", "15:56", "21:22"):
    check("delivered Tuesday %s UTC: run" % hhmm,
          runs("2026-12-15T" + hhmm, "2026-12-11", "2026-12-11T22:09:00Z"), True)
check("on time, the Worker did not publish: run", runs("2026-12-15T22:03", *MON), True)
check("on time, the Worker did: skip", runs("2026-12-15T22:40", "2026-12-15", "2026-12-15T22:10:00Z"), False)
check("the session date is there but the file predates its close: run",
      runs("2026-12-16T09:43", "2026-12-15", "2026-12-15T16:20:00Z"), True)

print("# which session a slot is for")
for label, now, want in (
        ("a weekend", "2026-12-13T12:00", "2026-12-11"),
        ("Monday before the slot", "2026-12-14T21:59", "2026-12-11"),
        ("Christmas (Friday)", "2026-12-25T22:05", "2026-12-24"),
        ("the 13:00 early close, before the slot", "2026-12-24T19:00", "2026-12-23"),
        ("the 13:00 early close, at the slot", "2026-12-24T22:00", "2026-12-24"),
        ("Thanksgiving", "2026-11-26T22:30", "2026-11-25"),
        ("summer time, at the slot", "2026-07-15T22:00", "2026-07-15"),
        ("summer time, before it", "2026-07-15T21:30", "2026-07-14"),
        ("the Friday before daylight time starts", "2026-03-06T22:00", "2026-03-06"),
        ("the Monday after", "2026-03-09T22:00", "2026-03-09"),
        ("the Friday before daylight time ends", "2026-10-30T22:00", "2026-10-30"),
        ("the Monday after", "2026-11-02T22:00", "2026-11-02")):
    check(label, G.due_session(at(now)).isoformat(), want)
check("an early-close session published that evening is covered",
      runs("2026-12-25T04:00", "2026-12-24", "2026-12-24T22:08:00Z"), False)

print("# main(): prints the workflow output; an unusable file means run")


def out(text):
    fd, p = tempfile.mkstemp(suffix=".json")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()):
            G.main(p, at("2026-12-15T09:43"))
    finally:
        os.remove(p)
    return buf.getvalue()


check("covered", out('{"session": "2026-12-14", "generated_at": "2026-12-14T22:09:00Z"}'), "run=false\n")
for label, text in (("not JSON", "{"), ("a list", "[]"), ("no fields", "{}"),
                    ("a bad timestamp", '{"session": "2026-12-14", "generated_at": "x"}')):
    check(label, out(text), "run=true\n")

print()
if FAILS:
    print(f"FAILED: {len(FAILS)} check(s): {', '.join(FAILS)}")
    sys.exit(1)
print("all tests passed")
