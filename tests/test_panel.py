import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import panel  # noqa: E402

PROFILE = {
    "offer": "a test offer", "buyer": "small agency owners", "decision": "which email to send",
    "branch": "rivals_charge", "rival": {"name": "Acme VA", "price": "$10 an hour", "model": "hourly"},
    "price_unit": "USD per quote",
    "segments": [{"name": "Short-staffed", "share": 0.6, "pays_today": "salaried CSR"},
                 {"name": "Happy", "share": 0.4, "pays_today": "offshore VA, hourly"}],
    "attitudes": [{"name": "Skeptic", "share": 0.5}, {"name": "Cost-cutter", "share": 0.5}],
    "verbatims": [{"text": "I redo half the VA's work", "source": "https://example.com/1"}],
    "contexts": ["cold email"],
}


def answer(**over):
    a = {"pays_today": "a CSR", "answer": "no", "try_free": "no", "reason": "r", "objection": "o", "would_change_mind": "w",
         "pay_model": "none", "pay_model_why": "", "cadence": "none", "who_signs": "none",
         "longest_commitment": "none", "too_cheap": None, "bargain": None, "getting_expensive": None,
         "too_expensive": None, "pay_more_if": "none"}
    a.update(over)
    return a


def fake_runner(answers):
    """Return a runner that answers buyers in order with the given answers, like `claude -p` would."""
    it = iter(answers)

    def run(cmd, stdin):
        assert "--tools" in cmd and cmd[cmd.index("--tools") + 1] == ""  # isolation: no tools
        assert "--safe-mode" in cmd
        return 0, json.dumps({"structured_output": next(it), "total_cost_usd": 0.01}), ""
    return run


class Deal(unittest.TestCase):
    def test_same_seed_same_cards(self):
        self.assertEqual(panel.deal(PROFILE, 20, 3), panel.deal(PROFILE, 20, 3))
        self.assertNotEqual(panel.deal(PROFILE, 20, 3), panel.deal(PROFILE, 20, 4))

    def test_shares_are_exact(self):
        cards = panel.deal(PROFILE, 20, 1)
        self.assertEqual(sum(c["segment"] == "Short-staffed" for c in cards), 12)
        self.assertTrue(all(c["said"] == "I redo half the VA's work" for c in cards))

    def test_rivals_branch_needs_a_price(self):
        p = dict(PROFILE, rival={"name": "Acme"})
        with self.assertRaises(panel.PanelError):
            panel.deal(p)

    def test_segment_needs_pays_today(self):
        p = dict(PROFILE, segments=[{"name": "x", "share": 1}])
        with self.assertRaises(panel.PanelError):
            panel.deal(p)


class Ladder(unittest.TestCase):
    def test_first_question_follows_branch(self):
        self.assertIn("switch", panel.first_question(PROFILE))
        self.assertIn("$10 an hour", panel.first_question(PROFILE))
        self.assertIn("At $12", panel.first_question(dict(PROFILE, branch="has_price", price="$12")))
        self.assertIn("pay anything", panel.first_question(dict(PROFILE, branch="nobody_pays")))

    def test_buyer_sees_how_they_pay_today_and_a_real_quote(self):
        c = panel.deal(PROFILE, 1, 1)[0]
        w = panel.who(c, PROFILE)
        self.assertIn(c["pays_today"], w)
        self.assertIn("I redo half", w)

    def test_answer_validation(self):
        self.assertIsNone(panel.answer_problem(answer()))
        self.assertIsNotNone(panel.answer_problem(answer(answer="maybe")))
        self.assertIsNotNone(panel.answer_problem(answer(try_free="perhaps")))
        self.assertIsNotNone(panel.answer_problem(answer(pay_model="barter")))
        self.assertIsNotNone(panel.answer_problem(answer(bargain="12")))
        self.assertIsNotNone(panel.answer_problem({"answer": "no"}))


class EndToEnd(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.d = os.path.join(self.tmp, "bp")
        pp = os.path.join(self.tmp, "profile.json")
        json.dump(PROFILE, open(pp, "w"))
        panel.init(self.d, pp, n=4, seed=1)
        self.v1 = os.path.join(self.tmp, "v1.md")
        self.v2 = os.path.join(self.tmp, "v2.md")
        open(self.v1, "w").write("Offer one")
        open(self.v2, "w").write("Offer two")

    def test_run_tally_compare_handoff(self):
        a1 = [answer(), answer(), answer(try_free="yes", pay_model="hourly", cadence="monthly", bargain=10,
                                        too_expensive=20), answer()]
        todo, failed, cost = panel.run(self.d, self.v1, runner=fake_runner(a1), concurrency=1)
        self.assertEqual((todo, failed), (4, []))
        s, md = panel.tally(self.d, "v1")
        self.assertEqual((s["yes"], s["try_free"], s["no"]), (0, 1, 4))
        self.assertEqual(s["pay_model"], {"hourly": 1})
        self.assertIn("0 of 4 would pay this month", md)
        self.assertIn("1 would take the free trial", md)
        a2 = [answer(answer="yes", pay_model="per_use", cadence="monthly", bargain=12, too_expensive=30)] * 2 + [answer()] * 2
        with self.assertRaises(panel.PanelError):  # a rewrite needs its reasons
            panel.run(self.d, self.v2, runner=fake_runner(a2), concurrency=1)
        open(os.path.join(self.tmp, "v2.why.md"), "w").write(
            'Changed: added a free first month\nBecause: 3 of 4 said they cannot test it first. "No way to try it."\nNew offer: yes')
        panel.run(self.d, self.v2, runner=fake_runner(a2), concurrency=1)
        panel.tally(self.d, "v2")
        st = panel.status(self.d)
        self.assertEqual((st["decision"], st["yes"]), ("keep_going", [0, 2]))
        self.assertIn("at least 3 versions", st["say"])
        self.assertIn("v2: added a free first month", panel.status_md(st))
        self.assertTrue(panel.echoes("my 40-email test", "I sent 40 cold emails"))
        c = panel.compare_md(panel.summarize(self.d, "v1"), panel.summarize(self.d, "v2"), self.d)
        self.assertIn("| yes | 0 | 2 | +2 |", c)
        self.assertIn("What changed in v2, and why", c)
        self.assertIn("cannot test it first", c)
        h = panel.handoff(self.d)
        self.assertEqual(set(h["versions"]), {"v1", "v2"})
        self.assertIn("free first month", h["versions"]["v2"]["why"])
        self.assertEqual(set(h["results"]), {"v1", "v2"})

    def test_why_needs_both_fields_and_status_runs_three_rounds(self):
        panel.run(self.d, self.v1, runner=fake_runner([answer()] * 4), concurrency=1)
        open(os.path.join(self.tmp, "v2.why.md"), "w").write("Changed: shorter")
        with self.assertRaises(panel.PanelError) as e:
            panel.run(self.d, self.v2, runner=fake_runner([answer()] * 4), concurrency=1)
        self.assertIn("Because:", str(e.exception))

    def test_copy_warnings_flag_ai_phrasing(self):
        w = panel.copy_warnings("We don't just do books \u2014 we unlock growth. It's not about cost, it's about time.")
        self.assertTrue(any("dash" in x for x in w))
        self.assertIn('"unlock"', w)
        self.assertIn('a "not X, it\'s Y" line', w)
        self.assertEqual(panel.copy_warnings("Your books closed by the 10th, in your own QuickBooks. $400 a location."), [])

    def test_trial_ignored_when_most_buyers_saw_none(self):
        a1 = [answer(try_free="yes", answer="no")] + [answer(try_free="not_offered")] * 3
        panel.run(self.d, self.v1, runner=fake_runner(a1), concurrency=1)
        s, md = panel.tally(self.d, "v1")
        self.assertEqual((s["try_free"], s["ladder_n"], s["try_free_offered"]), (0, 0, False))
        self.assertNotIn("free trial", md.split("\n")[2])

    def test_a_failed_buyer_is_reported_not_invented(self):
        def broken(cmd, stdin):
            return 1, "", "not logged in"
        todo, failed, _ = panel.run(self.d, self.v1, runner=broken)
        self.assertEqual(len(failed), 4)
        self.assertEqual(panel.check(self.d, "v1"), ["B01", "B02", "B03", "B04"])
        s = panel.summarize(self.d, "v1")
        self.assertEqual((s["answered"], s["missing"]), (0, 4))

    def test_bad_structured_answer_is_refused(self):
        todo, failed, _ = panel.run(self.d, self.v1, runner=fake_runner([{"answer": "no"}] * 4), concurrency=1)
        self.assertEqual(len(failed), 4)

    def test_save_refuses_bad_json_and_accepts_fenced_json(self):
        with self.assertRaises(panel.PanelError):
            panel.save(self.d, "v1", "B01", "not json")
        panel.save(self.d, "v1", "B01", "```json\n" + json.dumps(answer()) + "\n```")
        self.assertEqual(panel.check(self.d, "v1"), ["B02", "B03", "B04"])

    def test_briefs_point_at_absolute_answer_paths(self):
        out = panel.briefs(self.d, self.v1)
        self.assertEqual(len(out), 4)
        text = open(out[0][1]).read()
        self.assertIn(os.path.abspath(os.path.join(self.d, "answers", "v1", "B01.json")), text)


def map_rows(n):
    m = {k: "words" for k in panel.MEASURES}
    return {"profiles": [{"name": "Profile %d" % i, "size": "5 staff", "role": "owner", "need": "n", "pays_today": "p",
                          "budget": "$100", "where": "forums", "built_from": "https://example.com", "measures": m,
                          "cluster": "Dental / general / 2-10", "companies": 5, "examples": ["Acme Dental"]}
                         for i in range(n)]}


class Screen(unittest.TestCase):
    def test_map_needs_enough_profiles(self):
        with self.assertRaises(panel.PanelError):
            panel.validate_map(map_rows(4))
        self.assertEqual(len(panel.validate_map(map_rows(12))), 12)
        with self.assertRaises(panel.PanelError):
            panel.validate_map(map_rows(21))

    def test_map_needs_measures(self):
        m = map_rows(12)
        del m["profiles"][3]["measures"]["reach"]
        with self.assertRaises(panel.PanelError):
            panel.validate_map(m)

    def test_screen_asks_each_profile_alone_and_sorts(self):
        tmp = tempfile.mkdtemp()
        mp, vp = os.path.join(tmp, "map.json"), os.path.join(tmp, "v1.md")
        json.dump(map_rows(12), open(mp, "w"))
        open(vp, "w").write("Offer")
        lands = iter(["no", "yes", "no"] * 4)
        seen = []

        def run(cmd, stdin):
            assert cmd[cmd.index("--tools") + 1] == "" and "--safe-mode" in cmd
            seen.append(cmd[cmd.index("--system-prompt") + 1])
            return 0, json.dumps({"structured_output": {"lands": next(lands), "why": "w", "would_need": "x"}}), ""
        res, failed, md = panel.screen(os.path.join(tmp, "bp"), mp, vp, runner=run, concurrency=1)
        self.assertEqual((len(res), failed), (12, []))
        self.assertEqual(len(set(seen)), 12)
        self.assertEqual(res[0]["lands"], "yes")
        self.assertIn("**4 of 12 would act this week** (8 no)", md)
        self.assertNotIn("['|", md)



class PriceTest(unittest.TestCase):
    def test_range_from_four_questions(self):
        rows = [answer(too_cheap=5, bargain=10, getting_expensive=20, too_expensive=30)] * 6
        r = panel.price_range(rows)
        self.assertEqual((r["low"], r["high"], r["buyers"]), (10, 20, 6))
        self.assertIsNone(panel.price_range(rows[:3]))
        self.assertIn("too_expensive", panel.question(PROFILE, "offer"))


class RunRecord(unittest.TestCase):
    def test_version_timing_rating_summary(self):
        d = tempfile.mkdtemp()
        panel.stage(d, "start", now=0)
        panel.stage(d, "tally_v1", now=60 * 30)
        panel.rate(d, 5)
        rec = panel.run_record(d)
        self.assertEqual(rec["version"], panel.skill_version())
        self.assertIn("| %s | 1 | - | 30.0 | 5.0 |" % panel.skill_version(), panel.summary([d]))
        with self.assertRaises(panel.PanelError):
            panel.rate(d, 0)

    def test_map_without_buyer_list_counts_is_fine(self):
        m = map_rows(12)
        for r in m["profiles"]:
            del r["companies"], r["examples"], r["cluster"]
        self.assertEqual(len(panel.validate_map(m)), 12)


if __name__ == "__main__":
    unittest.main()
