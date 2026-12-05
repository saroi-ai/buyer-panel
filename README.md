# buyer-panel

A Claude Code skill that tests an idea, product or service on 20 simulated buyers before you spend money on it.

**Start:** install it (below), open a new Claude Code session, type `/buyer-panel`, and give it your idea,
or a product or service you have or are thinking of launching. It asks a few questions; first results come in
about 10 minutes.

## How it works

1. **You describe your idea**: what it is, who it's for, and what you want to decide.
2. **It researches first**: how buyers handle this today, what rivals charge, and what buyers say in their
   own words, with links.
3. **It maps 12 to 20 kinds of buyers** (or uses your groups from `/buyer-list`) and quickly tries your offer
   on each.
4. **You pick 2 to 4 groups.** It builds 20 simulated buyers from them.
5. **Each buyer reads your offer alone** and says whether they'd pay or switch, how, how much, who signs, and
   if not, why not.
6. **It rewrites the offer** to answer the biggest objection, writes down why, and tests it on the same 20
   buyers. It repeats this at least 3 times, so you see what each change did.
7. **It tells you which version did best**, which buyers to try for real, and what simulated buyers can't
   tell you.

## What makes it different from other "fake customer" prompts

- **Research first.** It finds how your buyers handle and pay for the job today, what rivals charge (from
  their pricing pages), and what buyers say in their own words, with links.
- **The whole market first.** It takes buyer groups from [`/buyer-list`](https://github.com/saroi-ai/buyer-list) (200+ real companies, checked and
  grouped) or a deep research report, maps 12 to 20 buyer profiles, screens each with your offer and
  recommends the 2 to 4 worth testing in depth. You pick.
- **Buyers built from that research**, each shown a real quote, with a fixed share of people who are happy
  with what they have.
- **Each buyer answers alone**: a separate headless Claude call with no tools, no files, no memory of the
  others.
- **A money ladder, not one question.** It asks whether they would switch from the rival they pay today
  (or pay at all, or pay your price), then how they'd pay, how often, how much, who signs, and the longest
  commitment, with no "maybe" allowed.
- **Rewrite, re-test, repeat.** At least 3 rounds on the same buyers, so the difference is the change and
  the next objection shows up. Every rewrite comes with its reasons: what changed, which objection it
  answers, and the buyer's own words.
- **Written like a person.** It flags phrases that make an offer read like AI wrote it, before buyers see it.
- **Honest about limits**: tested against real campaign results, it says plainly what simulated buyers get wrong.

Best for services and software sold to businesses, comparing pitches before a cold campaign, pricing a
service, and working out why emails don't get replies.

## Example

A test run on a made-up business (bookkeeping for dental clinics, $400 a month per location), against a
real rival at $369, four rounds on the same 20 buyers:

| version | what changed, and why | would pay | top objection after it |
|---|---|---|---|
| v1 | the founder's two-line email | 0 of 20 | no scope, no reason to trust it |
| v2 | said what's included and who controls the money | 1 of 20 | no way to try it, nothing dental-specific |
| v3 | free first month, the dental work named | 5 of 20 | assumed an office manager does the books; dropped the combined report |
| v4 | fits whoever does the books, combined report back, exact access spelled out | 7 of 20 | who handles deposits; no references from other dentists |

After v4 it stopped and said to test the 3-5 location groups with real buyers. Each rewrite came with a
reasons file quoting the buyers it answered. The free month moved 18 of 20 to "would try it", which
simulated buyers say easily, so the skill weighs it against the would-pay number.

The buyers are simulated. The useful part is the objections, which a founder can fix before sending anything.

## Install

```bash
npx skills add saroi-ai/buyer-panel
```

Or without npm: `git clone https://github.com/saroi-ai/buyer-panel ~/.claude/skills/buyer-panel`

Then in Claude Code type `/buyer-panel`. It asks for an idea, or a product or service you have or are thinking of launching (a website or one
line), who it is for, your price if you have one, and what you will decide with the answer.

Needs Python 3.9+ and the `claude` CLI logged in. On a Claude subscription the panel uses your plan; with
an API key, 20 buyers on Sonnet cost about $0.20.

## What it's good and bad at

`examples/profile.example.json` shows the panel shape (made-up business).

When we checked panels against real campaign results, they found the right objections but were far too
positive on the yes rate and on pay-per-use pricing. That is why the skill treats yes rates as a ceiling,
compares versions with each other, and treats the money ladder as questions to check, not answers.

## Next step

Simulated buyers can't replace real ones. [Saroi Jobs](https://www.saroi.ai/jobs?from=buyer-panel) checks
the weakest answer against real data: what buyers said publicly in the last 30 days, what rivals charge and
the ads they keep running, and work emails to try the winning version on real buyers.

## Quality across versions

Each run writes `buyer-panel/run.json` on your machine: skill version, timing, results and your rating.
Nothing is sent anywhere. `python3 scripts/panel.py summary <run folders>` compares runs by version.

## Tests

```bash
python3 tests/test_panel.py
```
