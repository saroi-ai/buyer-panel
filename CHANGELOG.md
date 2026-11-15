# Changelog

Install an older version with `git clone --branch v0.2.0 https://github.com/saroi-ai/buyer-panel`.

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
