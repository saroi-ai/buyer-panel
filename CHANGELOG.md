# Changelog

## 0.10.0 — 2026-12-04
- The rewrite loop runs at least 3 versions on its own (at most 4) before saying "test with real buyers". The
  founder can stop it; it asks only before adding a claim about past results.
- Every version after the first needs `<version>.why.md`: what changed, which objection it answers with a count
  and a buyer quote, and whether it is a new offer. `run` refuses a rewrite without it. `compare`, `status` and
  `handoff` show the reasons.
- `run` flags offer text that reads like AI wrote it (long dashes, "not X, it's Y", "unlock", "seamless"...).
- SKILL.md: plain-writing rules for every version; reports show the version, why it changed, then the result.
- Reads buyer-list 0.5.0's hand-off: who decides signs in the money ladder, what they use today is the rival.
- Short chat messages: each opens with the answer in one sentence, at most one small table and a few bullets.
  Full tables and every round go to `buyer-panel/screen.md` and `buyer-panel/report.md`. The final message
  shows the winning version in full and asks the founder to agree to any new offers it added.

## 0.9.2 — 2026-12-03
- Found in a stranger-style test run before going public.
- Step 6 in order: run v2 and `status` first; the 30 fresh Opus buyers are an optional check at the end, on the version you recommend, with its cost said up front.
- `run` says who pays before it starts (your Claude plan, or your API key if `ANTHROPIC_API_KEY` is set); on a plan the cost line reads "at API prices, not billed".
- A free trial counts only when most buyers saw one, so a panel with no trial no longer reports "0 would take the free trial".
- Research keeps buyer quotes apart from vendor copy and warns when there are fewer than 4 buyer quotes.
- Says when a whole buyer group answers the same way that it is one view, not separate votes.
- README and SKILL link to buyer-list and say how to install it; "1 buyer" in the money ladder heading.

## 0.9.1 — 2026-12-03
- Next step points to Saroi Jobs (real-data jobs with a link on every fact) instead of Saroi Demand.

Install an older version with `git clone --branch v0.2.0 https://github.com/saroi-ai/buyer-panel`.

## 0.9.0 — 2026-11-15
- Before recommending an offer, check would-pay on 30 fresh buyers with another model and report both numbers.

## 0.8.0 — 2026-11-15
- The goal is to find what works for the buyers, not polish the current offer: invent new offers from each round's feedback, test them head-to-head with pitch-test, then check would-pay here.
- Warns that offers with nothing up front look strong with simulated buyers because yes costs them nothing.

## 0.7.0 — 2026-11-15
- `status`: keep improving the pitch until two rewrites stop moving would-pay, then names the buyer groups to test with real buyers.
- Warns when buyers repeat the quote they were shown, and tells buyers not to repeat it.
- The run is timed from before the first message.

## 0.6.0 — 2026-11-15
- Found in the first real run: the screen let buyers say "maybe" and all 12 profiles did, so
  it could not rank them. The screen is now yes/no ("would you act this week?"); with forced yes/no 3 of 12
  said yes. When every profile answers the same, the screen says it can't rank them.
- Fixed: the screen's table printed as raw Python.

## 0.5.0 — 2026-11-15
- Four-question price test for every buyer (too cheap, bargain, getting expensive, too expensive),
  with medians and an acceptable range. Replaces the single fair / walk-away price.
- Hooks, message angles and asks are tested head-to-head in the new `pitch-test` skill.

## 0.4.0 — 2026-11-15
- Buyer groups come from `/buyer-list` (deep research, 200+ companies, checked and grouped) or a deep
  research report; the panel no longer builds the company list itself.
- First look within about 10 minutes, before anything slow.
- Run record per run (`run.json`: version, stage times, screen and panel results, founder rating) and
  `summary` to compare versions.

## 0.3.0 — 2026-11-14
- Profiles from a 200+ company long list judged by sub-agents and clustered by industry, niche and size.

## 0.2.0 — 2026-11-14
- A 12-20 profile market map and a quick screen of each profile before the deep panel.

## 0.1.0 — 2026-11-14
- 2-4 buyer groups from research, 20 isolated buyers, money ladder, fix and re-test.
