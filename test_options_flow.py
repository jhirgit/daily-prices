#!/usr/bin/env python3
"""Offline tests for options_flow.py (SPEC-62 phase 1).

Stdlib unittest, NO NETWORK and no yfinance import: every case runs against the
committed synthetic fixture (data/fixtures/options_flow_fixture.json) or against
chains built inline here. The point is the arithmetic that is easy to get wrong
and expensive to get wrong — the three ANDed legs of UNUSUAL, the skew floor, an
open interest of zero, and an IV rank that must stay BLANK until it means
something.

    ./.venv/Scripts/python.exe -m unittest test_options_flow -v
"""

import copy
import datetime as dt
import io
import json
import os
import unittest

import options_flow as of

HERE = os.path.dirname(os.path.abspath(__file__))


def load_fixture():
    with io.open(of.FIXTURE, "r", encoding="utf-8") as fh:
        return json.load(fh)


FX = load_fixture()


def row(ticker, fx=None):
    fx = fx or FX
    return of.summarize_name(
        ticker, fx["chains"][ticker],
        prior=(fx.get("prior") or {}).get(ticker),
        hist=of.hist_for(fx.get("iv_hist"), ticker, fx["chains"][ticker].get("as_of")),
        earnings=fx.get("earnings"))


def contract(**kw):
    c = {"s": "X", "k": 100.0, "v": 0, "oi": 0, "iv": 0.3, "px": 10.0}
    c.update(kw)
    return c


class TestUnusual(unittest.TestCase):
    """vol/OI > 3 AND volume > 500 AND notional > $1M — all three, ANDed."""

    def test_fires_on_the_fixture_contract(self):
        r = row("UNU")
        self.assertEqual(r["n_unusual"], 1)
        self.assertIn("UNUSUAL", r["flags"])

    def test_the_unusual_contract_is_the_one_we_authored(self):
        c = FX["chains"]["UNU"]["expiries"]["2026-09-18"]["calls"][0]
        self.assertTrue(of.is_unusual(c))
        self.assertAlmostEqual(of.vol_oi(c), 10.0)
        self.assertAlmostEqual(of.notional(c), 1_200_000.0)

    def test_near_miss_on_vol_oi(self):
        c = FX["chains"]["UNU"]["expiries"]["2026-09-18"]["calls"][1]
        self.assertAlmostEqual(of.vol_oi(c), 2.5)          # 1000/400, not > 3
        self.assertGreater(c["v"], of.VOL_MIN)
        self.assertGreater(of.notional(c), of.NOTIONAL_MIN)
        self.assertFalse(of.is_unusual(c))

    def test_near_miss_on_volume(self):
        c = FX["chains"]["UNU"]["expiries"]["2026-09-18"]["calls"][2]
        self.assertEqual(c["v"], of.VOL_MIN)               # == 500, not > 500
        self.assertGreater(of.vol_oi(c), of.VOLOI_MIN)
        self.assertGreater(of.notional(c), of.NOTIONAL_MIN)
        self.assertFalse(of.is_unusual(c))

    def test_near_miss_on_notional(self):
        c = FX["chains"]["UNU"]["expiries"]["2026-09-18"]["calls"][3]
        self.assertAlmostEqual(of.notional(c), 999_000.0)  # not > $1M
        self.assertGreater(of.vol_oi(c), of.VOLOI_MIN)
        self.assertGreater(c["v"], of.VOL_MIN)
        self.assertFalse(of.is_unusual(c))

    def test_one_more_cent_tips_the_notional_leg(self):
        c = dict(FX["chains"]["UNU"]["expiries"]["2026-09-18"]["calls"][3])
        c["bid"], c["ask"] = 10.0, 10.02                   # mid 10.01 -> $1,001,000
        self.assertTrue(of.is_unusual(c))

    def test_premium_uses_mid_when_two_sided_else_last(self):
        self.assertAlmostEqual(of.mid_or_last(contract(bid=1.0, ask=2.0, px=9.0)), 1.5)
        self.assertAlmostEqual(of.mid_or_last(contract(bid=0.0, ask=2.0, px=9.0)), 9.0)
        self.assertAlmostEqual(of.mid_or_last(contract(bid=2.0, ask=1.0, px=9.0)), 9.0)
        self.assertIsNone(of.mid_or_last(contract(px=0.0)))


class TestZeroOpenInterest(unittest.TestCase):
    """SPEC-62 s9: oi = 0 everywhere yields voloi_max null — never 0, never inf."""

    def test_vol_oi_is_none_not_inf(self):
        self.assertIsNone(of.vol_oi(contract(v=900, oi=0)))
        self.assertIsNone(of.vol_oi(contract(v=900, oi=None)))

    def test_name_level(self):
        r = row("ZERO")
        self.assertIsNone(r["voloi_max"])
        self.assertIsNone(r["voloi_max_c"])
        self.assertIsNone(r["pc_oi"])
        self.assertEqual(r["n_unusual"], 0)


class TestSkew(unittest.TestCase):
    def test_put_heavy(self):
        r = row("SKEWP")
        self.assertAlmostEqual(r["pc_vol"], 2.0)
        self.assertIn("SKEW", r["flags"])

    def test_call_heavy(self):
        r = row("SKEWC")
        self.assertAlmostEqual(r["pc_vol"], 0.30)
        self.assertIn("SKEW", r["flags"])

    def test_volume_floor_suppresses_the_flag(self):
        r = row("QUIET")
        self.assertAlmostEqual(r["pc_vol"], 2.0)           # ratio would flag
        self.assertEqual(r["cv"] + r["pv"], 900)           # but volume <= 1,000
        self.assertNotIn("SKEW", r["flags"])


class TestOpenInterestDelta(unittest.TestCase):
    def test_aggregate_delta_against_the_prior_snapshot(self):
        r = row("UNU")
        self.assertEqual(r["coi"], 1200)
        self.assertEqual(r["poi"], 1350)
        self.assertEqual(r["d_coi"], 200)                  # 1200 - 1000
        self.assertEqual(r["d_poi"], -50)                  # 1350 - 1400

    def test_per_contract_delta_on_the_carried_contracts(self):
        r = row("UNU")
        by_sym = {t["s"]: t for t in r["top"]}
        self.assertEqual(by_sym["UNU260918C00105000"]["d_oi"], 40)    # 100 - 60
        self.assertEqual(by_sym["UNU260918C00106000"]["d_oi"], 20)    # 400 - 380
        self.assertIsNone(by_sym["UNU260918C00107000"]["d_oi"])       # not carried

    def test_no_prior_means_null_not_zero(self):
        r = row("KINK")
        self.assertIsNone(r["d_coi"])
        self.assertIsNone(r["d_poi"])
        self.assertTrue(all(t["d_oi"] is None for t in r["top"]))

    def test_oi_top_is_the_state_carried_forward(self):
        r = row("UNU")
        self.assertLessEqual(len(r["oi_top"]), of.OI_TOP_N)
        vals = list(r["oi_top"].values())
        self.assertEqual(vals, sorted(vals, reverse=True))
        self.assertEqual(r["oi_top"]["UNU260918P00095000"], 1000)

    def test_top5_is_by_premium_notional_and_reproduces(self):
        r = row("UNU")
        self.assertEqual(len(r["top"]), of.TOP_N)
        self.assertEqual([t["n"] for t in r["top"]],
                         sorted([t["n"] for t in r["top"]], reverse=True))
        self.assertEqual(r["top"][0]["s"], "UNU260918C00107000")      # 500*100*30 = $1.5M
        for t in r["top"]:
            self.assertAlmostEqual(t["n"], t["v"] * 100.0 * t["px"], delta=1.0)


class TestIvRank(unittest.TestCase):
    """Below 60 sessions the rank is BLANK. A rank over three weeks of history is
    a number that means nothing, and shipping it is worse than shipping a null."""

    def test_boundaries(self):
        h = [float(i % 37) + 10.0 for i in range(400)]
        self.assertEqual(of.iv_rank(h[:58], 20.0)[3], "null")          # 58 + 1 = 59
        self.assertEqual(of.iv_rank(h[:59], 20.0)[3], "provisional")   # 59 + 1 = 60
        self.assertEqual(of.iv_rank(h[:250], 20.0)[3], "provisional")  # 251
        self.assertEqual(of.iv_rank(h[:251], 20.0)[3], "full")         # 252
        self.assertEqual(of.iv_rank(h[:300], 20.0)[3], "full")

    def test_null_state_returns_no_numbers(self):
        rank, pct, n, state = of.iv_rank([10.0] * 10, 20.0)
        self.assertIsNone(rank)
        self.assertIsNone(pct)
        self.assertEqual(n, 11)
        self.assertEqual(state, "null")

    def test_missing_iv30_is_null_whatever_the_history(self):
        rank, pct, n, state = of.iv_rank([10.0] * 400, None)
        self.assertEqual(state, "null")
        self.assertIsNone(rank)

    def test_rank_arithmetic_includes_today(self):
        rank, pct, n, state = of.iv_rank([10.0] * 100 + [30.0] * 151, 20.0)
        self.assertEqual(n, 252)
        self.assertAlmostEqual(rank, 0.5)                  # (20-10)/(30-10)
        self.assertAlmostEqual(pct, 100 / 252.0)

    def test_flat_history_gives_no_rank_rather_than_a_divide_by_zero(self):
        rank, pct, n, state = of.iv_rank([25.0] * 260, 25.0)
        self.assertIsNone(rank)
        self.assertEqual(state, "full")

    def test_fixture_states(self):
        self.assertEqual(row("IVNULL")["iv_state"], "null")
        self.assertEqual(row("IVPROV")["iv_state"], "provisional")
        self.assertEqual(row("IVFULL")["iv_state"], "full")

    def test_rank_flags_only_once_non_provisional(self):
        prov, full, low = row("IVPROV"), row("IVFULL"), row("IVLOW")
        self.assertAlmostEqual(prov["iv_rank"], 1.0)
        self.assertNotIn("IV-HIGH", prov["flags"])         # provisional never flags
        self.assertIn("IV-HIGH", full["flags"])
        self.assertIn("IV-LOW", low["flags"])

    def test_null_rank_renders_as_nothing_not_zero(self):
        r = row("IVNULL")
        self.assertIsNone(r["iv_rank"])
        self.assertIsNone(r["iv_pct"])
        self.assertEqual(r["iv_rank_n"], 11)


class TestTermStructure(unittest.TestCase):
    def test_interpolation_is_linear_between_bracketing_expiries(self):
        pts = [(14, 0.60), (42, 0.40), (77, 0.38)]
        self.assertAlmostEqual(of.interp_term(pts, 30), 0.60 + (0.40 - 0.60) * (16 / 28.0))
        self.assertAlmostEqual(of.interp_term(pts, 60), 0.40 + (0.38 - 0.40) * (18 / 35.0))

    def test_flat_outside_the_listed_term(self):
        pts = [(40, 0.50), (70, 0.45)]
        self.assertAlmostEqual(of.interp_term(pts, 30), 0.50)
        self.assertAlmostEqual(of.interp_term(pts, 90), 0.45)
        self.assertIsNone(of.interp_term([(40, None)], 30))

    def test_atm_iv_averages_the_nearest_call_and_put(self):
        calls = [contract(k=95.0, iv=0.5), contract(k=101.0, iv=0.3)]
        puts = [contract(k=99.0, iv=0.4)]
        self.assertAlmostEqual(of.atm_iv(calls, puts, 100.0), 0.35)
        self.assertIsNone(of.atm_iv(calls, puts, None))

    def test_kink_flags_and_names_a_known_print(self):
        r = row("KINK")
        self.assertAlmostEqual(r["iv30"], 48.57, places=2)
        self.assertAlmostEqual(r["iv60"], 38.97, places=2)
        self.assertAlmostEqual(r["kink"], 9.60, places=2)
        self.assertIn("EVENT", r["flags"])
        self.assertEqual(r["kink_event"]["date"], "2026-09-15")

    def test_kink_without_a_known_print_is_still_flagged_but_unnamed(self):
        r = row("KINKX")
        self.assertIn("EVENT", r["flags"])
        self.assertIsNone(r["kink_event"])

    def test_small_kink_does_not_flag(self):
        r = row("UNU")
        self.assertLess(r["kink"], of.KINK_PTS)
        self.assertNotIn("EVENT", r["flags"])

    def test_earnings_window_accepts_both_feed_shapes(self):
        new = {"T": {"date": "2026-09-15", "estimated": True}}
        old = {"T": "2026-09-15"}
        for feed in (new, old):
            hit = of.earnings_in_window(feed, "T", "2026-09-04", "2026-10-04")
            self.assertEqual(hit["date"], "2026-09-15")
        self.assertIsNone(of.earnings_in_window(new, "T", "2026-09-04", "2026-09-10"))
        self.assertIsNone(of.earnings_in_window(new, "T", "2026-09-15", "2026-10-04"))
        self.assertIsNone(of.earnings_in_window(new, "OTHER", "2026-09-04", "2026-10-04"))


class TestExpiryChoice(unittest.TestCase):
    def test_third_friday(self):
        self.assertEqual(of.third_friday(2026, 9), dt.date(2026, 9, 18))
        self.assertEqual(of.third_friday(2026, 10), dt.date(2026, 10, 16))
        self.assertTrue(of.is_monthly("2026-11-20"))
        self.assertFalse(of.is_monthly("2026-09-11"))

    def test_prefers_monthlies(self):
        exps = ["2026-09-09", "2026-09-11", "2026-09-18", "2026-09-25",
                "2026-10-16", "2026-11-20", "2026-12-18"]
        self.assertEqual(of.pick_expiries(exps, 3, dt.date(2026, 9, 5)),
                         ["2026-09-18", "2026-10-16", "2026-11-20"])

    def test_falls_back_to_the_nearest_three_when_monthlies_are_short(self):
        exps = ["2026-09-09", "2026-09-11", "2026-09-25", "2026-10-16"]
        self.assertEqual(of.pick_expiries(exps, 3, dt.date(2026, 9, 5)),
                         ["2026-09-09", "2026-09-11", "2026-09-25"])

    def test_expired_dates_are_dropped(self):
        exps = ["2026-08-21", "2026-09-18", "2026-10-16", "2026-11-20"]
        self.assertNotIn("2026-08-21", of.pick_expiries(exps, 3, dt.date(2026, 9, 5)))


class TestUniverse(unittest.TestCase):
    def test_structural_skips(self):
        self.assertEqual(of.structural_skip("^GSPC"), "index")
        self.assertEqual(of.structural_skip("CL=F"), "futures")
        self.assertEqual(of.structural_skip("BTC-USD"), "crypto")
        self.assertIsNone(of.structural_skip("NVDA"))
        self.assertIsNone(of.structural_skip("005930.KS"))   # probed, not assumed


class TestSizeGuard(unittest.TestCase):
    def test_thresholds(self):
        self.assertEqual(of.size_verdict(of.SIZE_WARN), "ok")
        self.assertEqual(of.size_verdict(of.SIZE_WARN + 1), "warn")
        self.assertEqual(of.size_verdict(of.SIZE_FAIL), "warn")
        self.assertEqual(of.size_verdict(of.SIZE_FAIL + 1), "fail")

    def test_per_name_row_stays_inside_the_measured_budget(self):
        """A row is summary + oi_top(12) + top(5). Measured live on 2026-09-08:
        ~1,270 B median across 195 names. SPEC-62 s5's 850 B estimate is not
        reachable with the ten-field `top` entry the same section prescribes, so
        the bound pinned here is the MEASURED one — this test exists to catch a
        row that suddenly doubles, not to re-litigate the estimate."""
        names = {tk: row(tk) for tk in FX["chains"]}
        payload = of.assemble(names, {}, list(names), FX["as_of"], 1.0)
        med, mx, avg = of.per_name_bytes(payload)
        self.assertLess(med, 1400)
        self.assertLess(mx, 1700)

    def test_payload_carries_no_iv_history(self):
        """252 floats/name projects to ~342 KB — inside the payload that is an
        outright breach of the 300 KB cap, so it lives in its own artifact."""
        names = {tk: row(tk) for tk in FX["chains"]}
        payload = of.assemble(names, {}, list(names), FX["as_of"], 1.0)
        blob = of.dump(payload)
        self.assertNotIn('"iv_hist"', blob)
        self.assertNotIn('"sessions"', blob)
        self.assertEqual(payload["iv_history"], "options_iv_hist.json")


class TestOiStateFile(unittest.TestCase):
    """2026-09-27: `oi_top` is carry-forward state, moved out of the payload at
    89% of the 300 KB cap. The delta must survive the round trip."""

    def test_split_moves_oi_top_out_of_the_payload(self):
        names = {tk: row(tk) for tk in FX["chains"]}
        display, state = of.split_oi_state(names)
        self.assertTrue(all("oi_top" not in r for r in display.values()))
        self.assertEqual(state["UNU"], names["UNU"]["oi_top"])
        self.assertIn("oi_top", names["UNU"])               # input untouched
        payload = of.assemble(display, {}, list(display), FX["as_of"], 1.0)
        self.assertNotIn('"oi_top"', of.dump(payload))
        self.assertEqual(payload["oi_state"], "options_oi_state.json")

    def test_display_row_is_well_under_the_old_budget(self):
        display, _ = of.split_oi_state({tk: row(tk) for tk in FX["chains"]})
        payload = of.assemble(display, {}, list(display), FX["as_of"], 1.0)
        med, mx, avg = of.per_name_bytes(payload)
        self.assertLess(mx, 1300)

    def test_round_trip_reproduces_the_per_contract_delta(self):
        full = {tk: row(tk) for tk in FX["chains"]}
        display, state = of.split_oi_state(full)
        payload = of.assemble(display, {}, list(display), FX["as_of"], 1.0)
        doc = json.loads(of.dump(of.oi_state_doc(payload["generated_at"], FX["as_of"], state)))
        back = of.prior_rows(json.loads(of.dump(payload)), doc)
        for tk in full:
            self.assertEqual(back[tk]["oi_top"], full[tk]["oi_top"])
            self.assertEqual(back[tk]["coi"], full[tk]["coi"])

    def test_legacy_payload_with_inline_oi_top_still_seeds_the_delta(self):
        legacy = {"names": {"UNU": {"coi": 1, "poi": 2, "oi_top": {"X": 5}}}}
        self.assertEqual(of.prior_rows(legacy, {})["UNU"]["oi_top"], {"X": 5})
        self.assertEqual(of.prior_rows(legacy, {"names": {"UNU": {"Y": 7}}})["UNU"]["oi_top"], {"Y": 7})
        self.assertEqual(of.prior_rows({}, {}), {})


class TestIvHistoryFile(unittest.TestCase):
    def test_appends_against_a_shared_axis(self):
        prev = {"cap": 252, "sessions": ["2026-09-03"], "names": {"A": [10.0]}}
        nxt = of.update_iv_hist(prev, "2026-09-04", {"A": 11.0, "B": 22.0})
        self.assertEqual(nxt["sessions"], ["2026-09-03", "2026-09-04"])
        self.assertEqual(nxt["names"]["A"], [10.0, 11.0])
        self.assertEqual(nxt["names"]["B"], [None, 22.0])       # new name padded

    def test_a_missing_name_gets_a_null_not_a_gap(self):
        prev = {"cap": 252, "sessions": ["2026-09-03"], "names": {"A": [10.0], "B": [20.0]}}
        nxt = of.update_iv_hist(prev, "2026-09-04", {"A": 11.0})
        self.assertEqual(nxt["names"]["B"], [20.0, None])
        self.assertTrue(all(len(v) == len(nxt["sessions"]) for v in nxt["names"].values()))

    def test_rerunning_the_same_session_replaces_rather_than_double_counts(self):
        prev = {"cap": 252, "sessions": ["2026-09-03"], "names": {"A": [10.0]}}
        once = of.update_iv_hist(prev, "2026-09-04", {"A": 11.0})
        twice = of.update_iv_hist(once, "2026-09-04", {"A": 12.0})
        self.assertEqual(twice["sessions"], ["2026-09-03", "2026-09-04"])
        self.assertEqual(twice["names"]["A"], [10.0, 12.0])

    def test_hist_for_drops_a_same_session_tail(self):
        h = {"sessions": ["2026-09-03", "2026-09-04"], "names": {"A": [10.0, 11.0]}}
        self.assertEqual(of.hist_for(h, "A", "2026-09-04"), [10.0])
        self.assertEqual(of.hist_for(h, "A", "2026-09-05"), [10.0, 11.0])
        self.assertEqual(of.hist_for(h, "MISSING", "2026-09-05"), [])

    def test_self_caps(self):
        prev = {"cap": 4, "sessions": ["d%d" % i for i in range(4)],
                "names": {"A": [1.0, 2.0, 3.0, 4.0]}}
        nxt = of.update_iv_hist(prev, "d4", {"A": 5.0}, cap=4)
        self.assertEqual(nxt["sessions"], ["d1", "d2", "d3", "d4"])
        self.assertEqual(nxt["names"]["A"], [2.0, 3.0, 4.0, 5.0])

    def test_a_name_that_falls_out_of_the_window_stops_being_carried(self):
        prev = {"cap": 2, "sessions": ["d0", "d1"], "names": {"GONE": [1.0, None]}}
        nxt = of.update_iv_hist(prev, "d2", {}, cap=2)
        self.assertNotIn("GONE", nxt["names"])


class TestParityFixture(unittest.TestCase):
    # The pass case is the workflow's `options_flow.py --verify` step (and
    # tests.yml); this is its negative control.
    def test_drift_is_actually_caught(self):
        """The guard has to fail when a number moves, or --verify proves nothing."""
        import tempfile
        bad = copy.deepcopy(FX)
        bad["expected"]["UNU"]["n_unusual"] = 99
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "fx.json")
            with io.open(p, "w", encoding="utf-8") as fh:
                json.dump(bad, fh)
            self.assertEqual(of.verify(p), 1)


class TestBlankedChainGuard(unittest.TestCase):
    def test_atm_iv_ignores_placeholder_iv_below_floor(self):
        calls = [{"k": 100.0, "iv": 1e-5}, {"k": 105.0, "iv": 0.35}]
        puts = [{"k": 100.0, "iv": 0.005}]
        # Calls pick k=105 (0.35) since k=100 is < IV_FLOOR; puts have nothing >= IV_FLOOR
        self.assertAlmostEqual(of.atm_iv(calls, puts, 100.0), 0.35)
        self.assertIsNone(of.atm_iv([{"k": 100.0, "iv": 1e-5}], [{"k": 100.0, "iv": 0.015}], 100.0))

    def test_atm_iv_never_reaches_past_the_band_for_a_replacement(self):
        # review D4: near strikes blanked, a far wing still priced -> no ATM reading, not the wing's
        calls = [{"k": 100.0, "iv": 1e-5}, {"k": 105.0, "iv": 1e-5}, {"k": 150.0, "iv": 0.90}]
        puts = [{"k": 100.0, "iv": 1e-5}, {"k": 95.0, "iv": 1e-5}, {"k": 50.0, "iv": 1.20}]
        self.assertIsNone(of.atm_iv(calls, puts, 100.0))
        # the edge of the band (10% of spot) still counts; just past it does not
        self.assertAlmostEqual(of.atm_iv([{"k": 100.0, "iv": 1e-5}, {"k": 110.0, "iv": 0.30}], [], 100.0), 0.30)
        self.assertIsNone(of.atm_iv([{"k": 100.0, "iv": 1e-5}, {"k": 110.5, "iv": 0.30}], [], 100.0))

    def test_atm_iv_prices_a_grid_wider_than_the_band_at_its_nearest_strike(self):
        # a $4 name with $2.50 strikes: the nearest listed strike is 25% away and still qualifies
        self.assertAlmostEqual(of.atm_iv([{"k": 5.0, "iv": 0.80}], [{"k": 5.0, "iv": 0.90}], 4.0), 0.85)
        # ...but a placeholder at that nearest strike is not replaced by one further still
        self.assertIsNone(of.atm_iv([{"k": 5.0, "iv": 1e-5}, {"k": 7.5, "iv": 0.80}], [], 4.0))

    def test_a_chain_blanked_near_the_money_counts_as_blanked(self):
        # every expiry's near strikes blanked, wings priced: no iv30, so the name is not "valid"
        wing = {"calls": [{"k": 100.0, "iv": 1e-5, "oi": 10, "v": 1}, {"k": 160.0, "iv": 0.9, "oi": 10, "v": 1}],
                "puts": [{"k": 100.0, "iv": 1e-5, "oi": 10, "v": 1}, {"k": 40.0, "iv": 1.1, "oi": 10, "v": 1}]}
        ivs = [of.atm_iv(wing["calls"], wing["puts"], 100.0) for _ in range(2)]
        self.assertEqual(ivs, [None, None])
        self.assertIsNone(of.interp_term([(20, ivs[0]), (50, ivs[1])], 30))
        names = {"T%d" % i: {"iv30": None, "coi": 10, "poi": 10} for i in range(4)}
        names["OK"] = {"iv30": 30.0, "coi": 10, "poi": 10}
        self.assertTrue(any("valid iv30" in p for p in of.blanked_chain_problems(names, names)))

    def test_blanked_chain_problems_detects_iv_and_oi_collapse(self):
        healthy = {
            tk: {"iv30": 35.0, "coi": 5000, "poi": 4000}
            for tk in ("A", "B", "C", "D")
        }
        self.assertEqual(of.blanked_chain_problems(healthy, healthy), [])

        iv_blanked = {
            "A": {"iv30": None, "coi": 5000, "poi": 4000},
            "B": {"iv30": None, "coi": 5000, "poi": 4000},
            "C": {"iv30": 0.39, "coi": 5000, "poi": 4000},
            "D": {"iv30": 35.0, "coi": 5000, "poi": 4000},
        }
        self.assertTrue(any("valid iv30" in p for p in of.blanked_chain_problems(iv_blanked, healthy)))

        oi_zeroed = {
            "A": {"iv30": 35.0, "coi": 0, "poi": 0},
            "B": {"iv30": 35.0, "coi": 0, "poi": 0},
            "C": {"iv30": 35.0, "coi": 5000, "poi": 4000},
            "D": {"iv30": 35.0, "coi": 5000, "poi": 4000},
        }
        probs = of.blanked_chain_problems(oi_zeroed, healthy)
        self.assertTrue(any("zero open interest" in p for p in probs))
        self.assertTrue(any("collapsed to 0" in p for p in probs))

    # ---- review H (2026-12-07): placeholder readings ABOVE the absolute floor ----
    @staticmethod
    def _chain(iv):
        leg = lambda v: [{"k": 100.0, "iv": v, "v": 10, "oi": 500}]
        return {"as_of": "2026-12-03", "spot": 100.0,
                "expiries": {"2026-12-31": {"calls": leg(iv), "puts": leg(iv)},
                             "2027-01-29": {"calls": leg(iv), "puts": leg(iv)}}}

    def test_placeholder_iv_relative_to_the_names_own_median(self):
        hist = [110.0] * of.IV_REL_MIN_N
        self.assertTrue(of.placeholder_iv(hist, 2.29))            # the 2026-12-03 placeholder shape
        self.assertTrue(of.placeholder_iv(hist + [None] * 5, 6.25))
        self.assertFalse(of.placeholder_iv(hist, of.IV_REL_MIN * 110.0))   # the edge itself stays
        self.assertFalse(of.placeholder_iv(hist, 45.0))           # a large but plausible fall
        self.assertFalse(of.placeholder_iv(hist[:-1], 2.29))      # too little history to judge
        self.assertFalse(of.placeholder_iv([6.0] * 30, 6.25))     # a low-vol fund at its own level
        self.assertFalse(of.placeholder_iv(hist, None))

    def test_a_placeholder_reading_is_nulled_and_kept_aside(self):
        hist = [110.0] * 30
        row = of.summarize_name("AXTI", self._chain(0.0229), hist=hist)
        self.assertIsNone(row["iv30"])
        self.assertIsNone(row["iv60"])
        self.assertIsNone(row["kink"])
        self.assertIsNone(row["iv_rank"])
        self.assertEqual(row["iv30_placeholder"], 2.29)
        ok = of.summarize_name("AXTI", self._chain(0.95), hist=hist)
        self.assertEqual(ok["iv30"], 95.0)
        self.assertNotIn("iv30_placeholder", ok)

    def test_placeholder_readings_count_toward_the_blanked_run_refusal(self):
        hist = [110.0] * 30
        names = {"P%d" % i: of.summarize_name("P%d" % i, self._chain(0.0625), hist=hist) for i in range(4)}
        names["OK"] = of.summarize_name("OK", self._chain(0.95), hist=hist)
        probs = of.blanked_chain_problems(names, names)
        self.assertTrue(any("valid iv30 on only 1/5" in p and "4 of the invalid rejected as placeholders" in p
                            for p in probs), probs)

    # ---- third review M6: a genuine collapse is accepted; the stored placeholder runs are not ----
    def test_m6_a_consistent_valid_collapse_is_accepted_after_n_sessions(self):
        hist = [60.0] * 40
        tail = [(5.0 + 0.05 * i, True) for i in range(of.IV_ADAPT_N - 1)]
        self.assertFalse(of.placeholder_iv(hist, 5.2, tail, True), "a takeover-target collapse is accepted")
        self.assertTrue(of.placeholder_iv(hist, 5.2, tail[1:], True), "one session short: still rejected")
        self.assertTrue(of.placeholder_iv(hist, 5.2, tail, False), "today's chain invalid: rejected")
        self.assertTrue(of.placeholder_iv(hist, 5.2, tail[:-1] + [(5.0, None)], True),
                        "a session whose chain validity is unknown does not count")
        self.assertTrue(of.placeholder_iv(hist, 9.0, tail, True), "readings that disagree (x1.8): rejected")
        # sessions with no reading at all do not break the run
        self.assertFalse(of.placeholder_iv(hist, 5.2, tail[:4] + [None, None] + tail[4:], True))

    def test_d1_espo_placeholder_run_is_never_accepted(self):
        # ESPO's stored rejected run (2026-11 / 12), as if every chain had been valid
        espo = [6.45, 6.25, 6.25, 6.25, 6.28, 6.25, 6.25, 6.54, 6.25]
        hist = [40.0] * 40
        tail = [(v, True) for v in espo]
        for today in (6.25, 6.54, 6.3):
            self.assertTrue(of.placeholder_iv(hist, today, tail, True), today)
        # one value repeated to the cent, off the solver list, is refused too
        self.assertTrue(of.placeholder_iv(hist, 5.37, [(5.37, True)] * 5 + [(5.2 + 0.03 * i, True) for i in range(4)],
                                          True))
        # a genuine collapse with varying values is still accepted (control)
        self.assertFalse(of.placeholder_iv(hist, 5.2, [(5.0 + 0.05 * i, True) for i in range(of.IV_ADAPT_N - 1)],
                                           True))

    def test_d1_an_adapted_value_on_three_names_is_rejected(self):
        hist = [60.0] * 40
        names = {"A": {"iv30": 5.37}, "B": {"iv30": None, "iv30_placeholder": 5.37}, "C": {"iv30": 5.37},
                 "D": {"iv30": 5.11}, "E": {"iv30": 55.0}}
        hists = {k: hist for k in names}
        self.assertEqual(of.cross_adapted(names, hists), ["A", "C"])
        names["C"]["iv30"] = 5.38
        self.assertEqual(of.cross_adapted(names, hists), [], "two names only: kept")

    def test_m6_the_stored_ring_run_is_never_accepted(self):
        ring = [2.0, 7.12, 4.33, 2.57, 2.15, 5.13, 6.5, 2.29, 4.07, 3.35, 4.51, 3.01, 3.71, 7.93]
        hist = [40.0] * 40
        acc = []
        for v in ring:
            # even if every one of those chains had been valid
            self.assertTrue(of.placeholder_iv(hist, v, acc, True), v)
            acc.append((v, True))

    def test_m6_raw_tail_and_history_keep_rejected_values(self):
        h = of.update_iv_hist(None, "2026-12-01", {"A": 50.0}, rejected={"B": [2.29, False]})
        h = of.update_iv_hist(h, "2026-12-02", {"A": 51.0, "B": 49.0})
        self.assertEqual(h["rejected"], {"B": {"2026-12-01": [2.29, False]}})
        self.assertEqual(of.raw_tail(h, "B", "2026-12-03"), [(2.29, False), (49.0, True)])
        self.assertEqual(of.raw_tail(h, "A", "2026-12-02"), [(50.0, True)])
        h2 = of.update_iv_hist(h, "2026-12-03", {"A": 1.0}, cap=2)
        self.assertEqual(h2["rejected"], {}, "pruned with the window")
        row = of.summarize_name("AXTI", self._chain(0.0229), hist=[110.0] * 30)
        self.assertIn("iv30_chain_ok", row)

    def test_m6_chain_ok(self):
        c = self._chain(0.5)
        self.assertFalse(of.chain_ok(c), "no two-sided quote")
        c["expiries"]["2026-12-31"]["calls"][0].update(bid=1.0, ask=1.2)
        self.assertTrue(of.chain_ok(c))
        for leg in c["expiries"].values():
            for k in ("calls", "puts"):
                for x in leg[k]:
                    x["oi"] = 0
        self.assertFalse(of.chain_ok(c), "no open interest")

    # ---- third review M5: short-history names, judged across the session ----
    def test_m5_recurring_solver_value_on_a_short_history_name(self):
        hists = {"L%d" % i: [40.0 + i] * 30 for i in range(25)}
        names = {"L%d" % i: {"iv30": 40.0 + i} for i in range(25)}
        for t in ("L0", "L1"):
            names[t] = {"iv30": None, "iv30_placeholder": 2.46}
        names["GFS"], hists["GFS"] = {"iv30": 2.46}, [60.0] * 17
        names["NEW"], hists["NEW"] = {"iv30": 4.8}, [85.0] * 15          # a lone low value
        names["LOWVOL"], hists["LOWVOL"] = {"iv30": 2.46}, [2.5] * 30    # long history: not this rule's
        self.assertEqual(of.cross_placeholders(names, hists), ["GFS"])
        names["L0"] = {"iv30": 40.0}
        self.assertEqual(of.cross_placeholders(names, hists), ["GFS"], "LOWVOL makes the third 2.46")
        names["LOWVOL"] = {"iv30": 2.5}
        self.assertEqual(of.cross_placeholders(names, hists), [], "only two names carry 2.46 now")

    def test_m5_reject_row_matches_summarize_name(self):
        hist = [110.0] * 5
        row = of.summarize_name("GFS", self._chain(0.0246), hist=hist)
        self.assertEqual(row["iv30"], 2.46)
        of.reject_row(row, hist)
        self.assertEqual((row["iv30"], row["iv60"], row["kink"], row["iv30_placeholder"], row["iv_rank"]),
                         (None, None, None, 2.46, None))

    def test_m5_m6_the_committed_history_matches_the_final_rule(self):
        p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "options_iv_hist.json")
        doc = of.load_json(p)
        rej = doc.get("rejected") or {}
        self.assertEqual(sum(1 for v in rej.values() for s in v if s <= "2026-12-04"), 82)
        self.assertEqual(sorted(s for s in rej.get("GFS", {})), ["2026-11-30"])
        for t, d in rej.items():
            arr = doc["names"].get(t) or []
            arr = [None] * (len(doc["sessions"]) - len(arr)) + arr
            for s in d:
                self.assertIsNone(arr[doc["sessions"].index(s)], (t, s))

    def test_the_stored_history_carries_no_reading_the_rule_rejects(self):
        """The committed history, replayed in order, has nothing left for the rule to reject."""
        p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "options_iv_hist.json")
        doc = of.load_json(p)
        bad = []
        for tk, arr in (doc.get("names") or {}).items():
            for i, v in enumerate(arr):
                if of.placeholder_iv(arr[:i], v):
                    bad.append((tk, doc["sessions"][i], v))
        self.assertEqual(bad, [])

    def test_run_live_refuses_overwrite_on_blanked_chains_and_tracks_fetch_errors(self):
        import argparse
        import tempfile
        from unittest import mock

        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, "options_flow.json")
            iv_out = os.path.join(d, "options_iv_hist.json")
            oi_out = os.path.join(d, "options_oi_state.json")
            tks = os.path.join(d, "tickers.txt")
            latest = os.path.join(d, "latest.json")
            earn = os.path.join(d, "earnings.json")
            sentinel = '{"sentinel":"keep"}'
            for p in (out, iv_out, oi_out):
                with io.open(p, "w", encoding="utf-8") as fh:
                    fh.write(sentinel)
            with io.open(tks, "w", encoding="utf-8") as fh:
                fh.write("AAA\nBBB\nNOOPT\n")
            with io.open(latest, "w", encoding="utf-8") as fh:
                json.dump({"as_of": "2026-12-03"}, fh)
            with io.open(earn, "w", encoding="utf-8") as fh:
                json.dump({}, fh)

            def blanked_fetch(tk, *_a, **_kw):
                if tk == "NOOPT":
                    raise of.NoOptions("no expiries")
                return {
                    "as_of": "2026-12-03", "spot": 100.0,
                    "expiries": {
                        "2027-01-15": {"calls": [{"k": 100.0, "iv": 1e-5, "v": 10, "oi": 0}],
                                       "puts": [{"k": 100.0, "iv": 1e-5, "v": 10, "oi": 0}]},
                        "2027-02-19": {"calls": [{"k": 100.0, "iv": 1e-5, "v": 10, "oi": 0}],
                                       "puts": [{"k": 100.0, "iv": 1e-5, "v": 10, "oi": 0}]},
                    },
                }

            args = argparse.Namespace(
                tickers=None, tickers_file=tks, out=out, iv_out=iv_out, oi_out=oi_out,
                earnings=earn, latest=latest, dry_run=False,
            )
            with mock.patch.object(of, "fetch_chain", side_effect=blanked_fetch):
                rc = of.run_live(args)
            self.assertEqual(rc, 1)
            for p in (out, iv_out, oi_out):
                with io.open(p, "r", encoding="utf-8") as fh:
                    self.assertEqual(fh.read(), sentinel)

            # Verify NoOptions pops from universe while transient fetch errors reduce coverage
            seen_err = {"BBB": 0}
            def partial_fetch(tk, *_a, **_kw):
                if tk == "NOOPT":
                    raise of.NoOptions("no expiries")
                if tk == "BBB":
                    raise RuntimeError("transient 502")
                return {
                    "as_of": "2026-12-03", "spot": 100.0,
                    "expiries": {
                        "2027-01-15": {"calls": [{"k": 100.0, "iv": 0.35, "v": 10, "oi": 500}],
                                       "puts": [{"k": 100.0, "iv": 0.35, "v": 10, "oi": 500}]},
                        "2027-02-19": {"calls": [{"k": 100.0, "iv": 0.36, "v": 10, "oi": 500}],
                                       "puts": [{"k": 100.0, "iv": 0.36, "v": 10, "oi": 500}]},
                    },
                }
            with mock.patch.object(of, "fetch_chain", side_effect=partial_fetch), \
                 mock.patch.object(of.time, "sleep"):
                rc2 = of.run_live(args)
            # 1 of 2 optionable names succeeded (50% < 80%), while NOOPT was popped cleanly
            self.assertEqual(rc2, 1)
            written = of.load_json(out)
            self.assertEqual(written["universe_n"], 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
