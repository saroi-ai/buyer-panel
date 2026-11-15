import csv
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
         "longest_commitment": "none", "fair_price": None, "walk_away_price": None, "pay_more_if": "none"}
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
        self.assertIsNotNone(panel.answer_problem(answer(fair_price="12")))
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
        a1 = [answer(), answer(), answer(try_free="yes", pay_model="hourly", cadence="monthly", fair_price=10,
                                        walk_away_price=20), answer()]
        todo, failed, cost = panel.run(self.d, self.v1, runner=fake_runner(a1), concurrency=1)
        self.assertEqual((todo, failed), (4, []))
        s, md = panel.tally(self.d, "v1")
        self.assertEqual((s["yes"], s["try_free"], s["no"]), (0, 1, 4))
        self.assertEqual(s["pay_model"], {"hourly": 1})
        self.assertIn("0 of 4 would pay this month", md)
        self.assertIn("1 would take the free trial", md)
        a2 = [answer(answer="yes", pay_model="per_use", cadence="monthly", fair_price=12, walk_away_price=30)] * 2 + [answer()] * 2
        panel.run(self.d, self.v2, runner=fake_runner(a2), concurrency=1)
        c = panel.compare_md(panel.summarize(self.d, "v1"), panel.summarize(self.d, "v2"))
        self.assertIn("| yes | 0 | 2 | +2 |", c)
        h = panel.handoff(self.d)
        self.assertEqual(set(h["versions"]), {"v1", "v2"})
        self.assertEqual(set(h["results"]), {"v1"})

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
        lands = iter(["no", "yes", "maybe"] * 4)
        seen = []

        def run(cmd, stdin):
            assert cmd[cmd.index("--tools") + 1] == "" and "--safe-mode" in cmd
            seen.append(cmd[cmd.index("--system-prompt") + 1])
            return 0, json.dumps({"structured_output": {"lands": next(lands), "why": "w", "would_need": "x"}}), ""
        res, failed, md = panel.screen(os.path.join(tmp, "bp"), mp, vp, runner=run, concurrency=1)
        self.assertEqual((len(res), failed), (12, []))
        self.assertEqual(len(set(seen)), 12)
        self.assertEqual(res[0]["lands"], "yes")
        self.assertIn("**4 yes, 4 maybe, 4 no**", md)


def write_list(path, rows):
    with open(path, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=panel.COMPANY_FIELDS)
        w.writeheader()
        for r in rows:
            w.writerow(r)


def company(i, industry="Dental", niche="ortho", size="2-10", fit="fit", **over):
    r = {"name": "Co %d" % i, "website": "https://co%d.com" % i, "industry": industry, "niche": niche,
         "size_band": size, "size_evidence": "team page", "decides": "owner", "source": "Google Maps: dentists austin",
         "fit": fit, "fit_reason": "posts job ads for this", "evidence_url": "https://co%d.com/jobs" % i}
    r.update(over)
    return r


class LongList(unittest.TestCase):
    def setUp(self):
        self.path = os.path.join(tempfile.mkdtemp(), "companies.csv")

    def test_needs_200_unless_told_otherwise(self):
        write_list(self.path, [company(i) for i in range(50)])
        with self.assertRaises(panel.PanelError):
            panel.load_companies(self.path)
        self.assertEqual(len(panel.load_companies(self.path, 50)), 50)

    def test_every_fit_needs_evidence_and_no_duplicates(self):
        write_list(self.path, [company(1, evidence_url=""), company(2), company(3, website="https://www.co2.com/about")])
        with self.assertRaises(panel.PanelError) as e:
            panel.load_companies(self.path, 0)
        self.assertIn("evidence_url", str(e.exception))
        self.assertIn("same website", str(e.exception))

    def test_clusters_by_industry_niche_size_and_drop_noes(self):
        rows = [company(i) for i in range(4)] + [company(10 + i, size="51-200") for i in range(2)] + \
               [company(20 + i, fit="no") for i in range(5)]
        write_list(self.path, rows)
        big, small = panel.clusters(panel.load_companies(self.path, 0))
        self.assertEqual([(g["cluster"], g["companies"]) for g in big], [("Dental / ortho / 2-10", 4)])
        self.assertEqual([g["companies"] for g in small], [2])

    def test_map_examples_must_come_from_the_list(self):
        write_list(self.path, [company(1, name="Acme Dental")])
        known = panel.load_companies(self.path, 0)
        panel.validate_map(map_rows(12), companies=known)
        m = map_rows(12)
        m["profiles"][0]["examples"] = ["Made Up Inc"]
        with self.assertRaises(panel.PanelError):
            panel.validate_map(m, companies=known)


if __name__ == "__main__":
    unittest.main()
