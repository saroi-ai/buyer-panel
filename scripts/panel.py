#!/usr/bin/env python3
"""Buyer panel: bookkeeping for a panel of simulated buyers. Standard library only.

    python3 panel.py screen  --map map.json --version v1.md [--model sonnet] [--dir panel]   # wide first pass
    python3 panel.py init    --profile profile.json [--n 20] [--seed 7] [--dir panel]
    python3 panel.py run     --version v1.md [--model sonnet] [--concurrency 4] [--dir panel]
    python3 panel.py briefs  --version v1.md [--dir panel]     # fallback: one brief per buyer, for sub-agents
    python3 panel.py save    --version v1 --id B03 < answer.json [--dir panel]
    python3 panel.py check   --version v1 [--dir panel]
    python3 panel.py tally   --version v1 [--dir panel]
    python3 panel.py compare --a v1 --b v2 [--dir panel]
    python3 panel.py handoff [--dir panel]
    python3 panel.py status  [--dir panel]                      # keep improving, or test with real buyers now
    python3 panel.py stage   --name first_look [--dir panel]   # run record: timing, rating, version
    python3 panel.py rate    --score 1-5 [--note "..."] [--dir panel]
    python3 panel.py summary DIR [DIR ...]                      # compare runs by skill version

Every buyer answers alone (a separate headless `claude -p` call with no tools, no files and no memory, or a
separate sub-agent). The script never answers for a buyer: every number it prints is counted from the answer
files. Simulated buyers find objections and wording problems. They are not customers, they say yes more than
real people do, and they are weak on HOW people pay. Confirm anything that matters with real buyers.
"""

import argparse
import concurrent.futures as cf
import json
import os
import random
import re
import statistics
import subprocess
import sys
import tempfile
import time
from collections import Counter

BRANCHES = ("nobody_pays", "rivals_charge", "has_price")
ANSWERS = ("yes", "no")
TRY_FREE = ("yes", "no", "not_offered")
PAY_MODELS = ("per_use", "monthly_subscription", "monthly_block", "named_person_monthly", "hourly",
              "one_time_project", "percent_of_results", "yearly_contract", "none")
CADENCES = ("one_time", "monthly", "seasonal", "yearly", "none")
FIELDS = ("pays_today", "answer", "try_free", "reason", "objection", "would_change_mind", "pay_model", "pay_model_why",
          "cadence", "who_signs", "longest_commitment", "too_cheap", "bargain", "getting_expensive", "too_expensive",
          "pay_more_if")
PRICES = ("too_cheap", "bargain", "getting_expensive", "too_expensive")
NAMES = ["Maya", "Jordan", "Priya", "Marcus", "Sofia", "Ethan", "Aisha", "Liam", "Chloe", "Daniel", "Nadia",
         "Owen", "Grace", "Ravi", "Emma", "Kenji", "Zoe", "Luca", "Hana", "Noah", "Fatima", "Caleb", "Isla",
         "Mateo", "Leah", "Omar", "Ava", "Theo", "Mei", "Jonah", "Sara", "Diego", "Ruby", "Kofi", "Nora",
         "Felix", "Amara", "Ben", "Lina", "Sam", "Aria", "Julian", "Keisha", "Marco", "Ines", "Tariq",
         "Elena", "Hugo", "Yara", "Callum", "Rosa", "Idris", "Freya", "Andre", "Leila", "Mason", "Talia",
         "Rohan", "Esme", "Victor"]
CALL_TIMEOUT_S = 300


class PanelError(Exception):
    pass


# ── files ───────────────────────────────────────────────────────────────────────
def _read(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except FileNotFoundError:
        raise PanelError("no such file: %s" % path)


def _write(path, obj):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, indent=1, ensure_ascii=False)
        fh.write("\n")


def _write_text(path, text):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text + "\n")


def _vname(version):
    """'versions/fixed.md' -> 'fixed'."""
    return os.path.splitext(os.path.basename(version))[0]


# ── profile and cards ───────────────────────────────────────────────────────────
def validate_profile(p):
    for k in ("offer", "buyer", "decision", "branch", "price_unit", "segments", "attitudes"):
        if p.get(k) in (None, "", []):
            raise PanelError("profile.json needs '%s'" % k)
    if p["branch"] not in BRANCHES:
        raise PanelError("branch must be one of %s" % ", ".join(BRANCHES))
    if p["branch"] == "rivals_charge":
        r = p.get("rival") or {}
        if not (r.get("name") and r.get("price")):
            raise PanelError("branch rivals_charge needs rival.name and rival.price (a real, sourced price)")
    if p["branch"] == "has_price" and not p.get("price"):
        raise PanelError("branch has_price needs 'price'")
    for s in p["segments"]:
        if not s.get("name") or not s.get("pays_today"):
            raise PanelError("every segment needs a name and pays_today (how this buyer pays for the job today)")
    for a in p["attitudes"]:
        if not a.get("name"):
            raise PanelError("every attitude needs a name")


def _quota(items, n):
    """Split n across items by 'share', exactly (largest remainder)."""
    total = sum(float(it.get("share", 1)) for it in items) or 1.0
    raw = [n * float(it.get("share", 1)) / total for it in items]
    counts = [int(r) for r in raw]
    for i in sorted(range(len(items)), key=lambda i: raw[i] - counts[i], reverse=True)[: n - sum(counts)]:
        counts[i] += 1
    return counts


def deal(profile, n=20, seed=7):
    """Same profile + n + seed = the same cards, every time."""
    validate_profile(profile)
    if n < 1:
        raise PanelError("--n must be at least 1")
    rng = random.Random(seed)
    segs, atts = [], []
    for s, k in zip(profile["segments"], _quota(profile["segments"], n)):
        segs += [s] * k
    for a, k in zip(profile["attitudes"], _quota(profile["attitudes"], n)):
        atts += [a] * k
    rng.shuffle(segs)
    rng.shuffle(atts)
    names = NAMES[:]
    rng.shuffle(names)
    names = (names * (n // len(names) + 1))[:n]
    verbatims = profile.get("verbatims") or []
    contexts = profile.get("contexts") or []
    cards = []
    for i in range(n):
        v = verbatims[i % len(verbatims)] if verbatims else None
        cards.append({
            "id": "B%02d" % (i + 1),
            "name": names[i],
            "segment": segs[i]["name"],
            "segment_detail": segs[i].get("detail", ""),
            "pays_today": segs[i]["pays_today"],
            "attitude": atts[i]["name"],
            "attitude_how": atts[i].get("how", ""),
            "said": v["text"] if v else "",
            "said_source": v.get("source", "") if v else "",
            "context": contexts[rng.randrange(len(contexts))] if contexts else "",
        })
    return cards


def init(d, profile_path, n=20, seed=7):
    profile = _read(profile_path)
    cards = deal(profile, n, seed)
    _write(os.path.join(d, "panel.json"), {"n": n, "seed": seed, "profile": profile})
    _write(os.path.join(d, "cards.json"), cards)
    return cards


def load(d):
    state = _read(os.path.join(d, "panel.json"))
    return state, _read(os.path.join(d, "cards.json"))


# ── the money ladder ────────────────────────────────────────────────────────────
def first_question(profile):
    b = profile["branch"]
    if b == "nobody_pays":
        return "Would you pay anything for this? If yes, what would it replace in what you do or pay for today?"
    if b == "rivals_charge":
        r = profile["rival"]
        return ("You can already buy this kind of help from %s at %s%s. Would you switch to the offer above "
                "instead? Say what would make you switch." % (r["name"], r["price"],
                                                              " (%s)" % r["model"] if r.get("model") else ""))
    return "At %s, would you buy it?" % profile["price"]


def schema():
    s = {"type": "string"}
    num = {"type": ["number", "null"]}
    props = {k: s for k in FIELDS}
    props.update({"answer": {"type": "string", "enum": list(ANSWERS)},
                  "try_free": {"type": "string", "enum": list(TRY_FREE)},
                  "pay_model": {"type": "string", "enum": list(PAY_MODELS)},
                  "cadence": {"type": "string", "enum": list(CADENCES)},
                  **{k: num for k in PRICES}})
    return {"type": "object", "properties": props, "required": list(FIELDS), "additionalProperties": False}


SYSTEM = """You are one real buyer, seeing an offer for the first time. Stay in character.

Who you are:
{who}

How to answer:
- Most people buy nothing they see. Saying no or ignoring it is the normal outcome; say yes only if you, with your money and your week, would pay.
- Nobody who made this will read your answer. Do not be polite, encouraging or constructive for their sake.
- Judge only what is written. Missing information counts against the offer. Do not invent facts about it.
- Answer about how YOU would really pay, given how you pay for this job today. Do not pick the option that sounds most sensible on paper.
- The quote from someone like you is background on how people like you talk. Do not repeat it or its numbers; answer from your own situation."""


def who(card, profile):
    lines = [("%s. %s. %s" % (card["name"], card["segment"], card["segment_detail"])).strip(" ."),
             "How you handle and pay for this job today: %s" % card["pays_today"],
             "How you buy: %s. %s" % (card["attitude"], card["attitude_how"])]
    if card["said"]:
        lines.append('Something a person like you wrote online, in their own words: "%s"' % card["said"])
    if card["context"]:
        lines.append("Where you see this offer: %s" % card["context"])
    lines.append("You are one of these people: %s" % profile["buyer"])
    return "\n".join(lines)


def question(profile, offer_text):
    unit = profile["price_unit"]
    return """Here is the offer:

<offer>
{offer}
</offer>

Answer in this order. Each step decides the next. There is no "maybe": if you would not pay this month with your own money, the answer is no.
If you answer no AND would not take a free trial, answer steps 4-7 and 9 with "none". If you would pay, or would take the free trial, answer them as the person deciding whether to pay after it. Everyone answers step 8.
1. pays_today: what you spend today on this job, to whom, and how you pay it (salary, hourly, per use, monthly, nothing...).
2. answer: {q} yes or no: would you pay for it this month? try_free: if the offer has a free trial or free batch, would you take it (yes or no)? If it has none, not_offered.
3. reason: why, in one or two sentences, in your own voice. objection: the doubt that weighs most about THIS offer. would_change_mind: the one thing that would flip your answer, or empty.
4. pay_model: how you would actually want to pay: {models}. pay_model_why: why, one line.
5. cadence: one_time, monthly, seasonal, yearly or none.
6. who_signs: who decides and from which budget.
7. longest_commitment: the longest contract or commitment you would accept.
8. Prices, in {unit}, even if you would not buy (null only if you truly cannot say): too_cheap: so cheap you would doubt the quality. bargain: a good deal for what you get. getting_expensive: you would think hard before paying it. too_expensive: you would not pay it however good it is.
9. pay_more_if: what would make you pay more, one line.""".format(
        offer=offer_text.strip(), q=first_question(profile), models=", ".join(PAY_MODELS), unit=unit)


# ── answers ─────────────────────────────────────────────────────────────────────
def answer_problem(a, card_id=None):
    """None if the answer is valid, else a short reason."""
    if not isinstance(a, dict):
        return "not a JSON object"
    missing = [k for k in FIELDS if k not in a]
    if missing:
        return "missing " + ", ".join(missing)
    if a["answer"] not in ANSWERS:
        return "answer must be yes or no"
    if a["try_free"] not in TRY_FREE:
        return "bad try_free"
    if a["pay_model"] not in PAY_MODELS:
        return "bad pay_model"
    if a["cadence"] not in CADENCES:
        return "bad cadence"
    for k in PRICES:
        if a[k] is not None and not isinstance(a[k], (int, float)):
            return "%s must be a number or null" % k
    if card_id and a.get("id") not in (None, card_id):
        return "id mismatch"
    return None


def _answer_path(d, version, cid):
    return os.path.join(d, "answers", version, cid + ".json")


def _ok(d, version, cid):
    try:
        return answer_problem(_read(_answer_path(d, version, cid)), cid) is None
    except (PanelError, json.JSONDecodeError):
        return False


def save(d, version, cid, text):
    try:
        a = json.loads(text.strip().strip("`").removeprefix("json").strip())
    except json.JSONDecodeError as e:
        raise PanelError("not JSON: %s" % e)
    p = answer_problem(a, cid)
    if p:
        raise PanelError("refused: %s" % p)
    a["id"] = cid
    _write(_answer_path(d, version, cid), a)


def _call(cmd, stdin):
    with tempfile.TemporaryDirectory() as cwd:  # neutral folder: no project files leak into the buyer
        done = subprocess.run(cmd, input=stdin, capture_output=True, text=True, cwd=cwd, timeout=CALL_TIMEOUT_S)
    return done.returncode, done.stdout, done.stderr



def billing_note():
    """Say before a run who pays for the buyer calls: an API key in the environment bills per token."""
    if os.environ.get("ANTHROPIC_API_KEY"):
        return ("Billing: ANTHROPIC_API_KEY is set, so these buyer calls bill your API account per token. "
                "Unset it to run on your Claude plan instead.")
    return "Billing: your Claude plan (no API key set)."

def ask_one(card, profile, offer_text, model, runner=_call):
    cmd = ["claude", "-p", "--safe-mode", "--model", model, "--no-session-persistence", "--tools", "",
           "--output-format", "json", "--json-schema", json.dumps(schema()),
           "--system-prompt", SYSTEM.format(who=who(card, profile))]
    try:
        code, out, err = runner(cmd, question(profile, offer_text))
    except (OSError, subprocess.TimeoutExpired) as e:
        return None, "%s: %s" % (type(e).__name__, e), 0.0
    if code != 0:
        return None, "exit %d: %s" % (code, (err or out).strip()[-200:]), 0.0
    try:
        payload = json.loads(out)
    except json.JSONDecodeError:
        return None, "non-JSON output: %s" % out.strip()[:200], 0.0
    cost = float(payload.get("total_cost_usd") or 0.0)
    a = payload.get("structured_output")
    p = answer_problem(a)
    if p:
        return None, "bad answer: %s" % p, cost
    a["id"] = card["id"]
    return a, None, cost


# ── each rewrite carries its reasons, and reads like a person wrote it ─────────────
WHY_FIELDS = ("Changed:", "Because:")
# Phrases that make an offer read like it was written by an AI. Flagged, never blocking.
AI_TELLS = (("\u2014", "a long dash"), ("\u2013", "a dash"), (" -- ", "a double-hyphen dash"),
            ("not just", "\"not just\""), ("not only", "\"not only\""), ("it's not about", "\"it's not about\""),
            ("here's the thing", "\"here's the thing\""), ("game-changer", "\"game-changer\""),
            ("game changer", "\"game changer\""), ("seamless", "\"seamless\""), ("unlock", "\"unlock\""),
            ("leverage", "\"leverage\""), ("revolutioniz", "\"revolutionize\""), ("elevate", "\"elevate\""),
            ("empower", "\"empower\""), ("supercharge", "\"supercharge\""), ("effortless", "\"effortless\""),
            ("cutting-edge", "\"cutting-edge\""), ("in today's", "\"in today's...\""), ("delve", "\"delve\""))


def copy_warnings(text):
    """AI-sounding phrases in an offer. Buyers read these as a template, so rewrite them in plain words."""
    low = text.lower()
    out = [label for pat, label in AI_TELLS if pat in low]
    if re.search(r"\b(isn't|is not|aren't|not)\b[^.\n]{1,40}[.,;]\s*(it's|it is|they're)\b", low):
        out.append("a \"not X, it's Y\" line")
    return out


def why_path(version_path):
    return os.path.splitext(version_path)[0] + ".why.md"


def read_why(d, version_path):
    """The reasons behind a rewrite, from <version>.why.md next to it. Required for every version after the
    first, so the founder (and anyone reading later) can see what changed and which objection it answers."""
    v = _vname(version_path)
    others = [f[:-5] for f in os.listdir(os.path.join(d, "versions"))] if os.path.isdir(os.path.join(d, "versions")) else []
    first = not [o for o in others if o != v]
    p = why_path(version_path)
    if not os.path.exists(p):
        if first:
            return ""
        raise PanelError("%s needs its reasons in %s: what changed (Changed:), which objection it answers and how "
                         "many buyers raised it, with a quote (Because:), and whether it is a new offer the founder "
                         "must agree to deliver (New offer: yes/no)" % (v, p))
    with open(p, encoding="utf-8") as fh:
        why = fh.read().strip()
    missing = [f for f in WHY_FIELDS if f.lower() not in why.lower()]
    if missing:
        raise PanelError("%s is missing %s" % (p, ", ".join(missing)))
    return why


def _save_version(d, version_path):
    v = _vname(version_path)
    with open(version_path, encoding="utf-8") as fh:
        offer_text = fh.read()
    why = read_why(d, version_path)
    _write(os.path.join(d, "versions", v + ".json"), {"text": offer_text, "why": why})
    return v, offer_text


def run(d, version_path, model="sonnet", concurrency=4, runner=_call):
    state, cards = load(d)
    v, offer_text = _save_version(d, version_path)
    todo = [c for c in cards if not _ok(d, v, c["id"])]
    failed, cost = [], 0.0
    with cf.ThreadPoolExecutor(max(1, concurrency)) as ex:
        futs = {ex.submit(ask_one, c, state["profile"], offer_text, model, runner): c for c in todo}
        for f in cf.as_completed(futs):
            c = futs[f]
            a, err, c_cost = f.result()
            cost += c_cost
            if a:
                _write(_answer_path(d, v, c["id"]), a)
            else:
                failed.append((c["id"], err))
    return len(todo), failed, cost


def briefs(d, version_path):
    """Fallback when `claude -p` is not available: one brief per buyer for a separate sub-agent."""
    state, cards = load(d)
    v, offer_text = _save_version(d, version_path)
    out = []
    for c in cards:
        if _ok(d, v, c["id"]):
            continue
        path = os.path.join(d, "briefs", v, c["id"] + ".md")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(SYSTEM.format(who=who(c, state["profile"])) + "\n\n" + question(state["profile"], offer_text))
            fh.write("\n\nWrite ONLY a JSON object with exactly these keys: %s, plus \"id\": \"%s\". "
                     "Save it with your file-writing tool to %s. No markdown fence.\n"
                     % (", ".join(FIELDS), c["id"], os.path.abspath(_answer_path(d, v, c["id"]))))
        out.append((c["id"], os.path.abspath(path)))
    return out


def check(d, version):
    _, cards = load(d)
    return [c["id"] for c in cards if not _ok(d, version, c["id"])]


# ── results ─────────────────────────────────────────────────────────────────────
def collect(d, version):
    _, cards = load(d)
    rows = []
    for c in cards:
        if _ok(d, version, c["id"]):
            rows.append((c, _read(_answer_path(d, version, c["id"]))))
    return cards, rows


def echoes(text, quote, n=4):
    """True if `text` repeats the quote the buyer was shown: a shared run of n words, or a shared number."""
    import re as _re
    if not text or not quote:
        return False
    tw = _re.findall(r"[a-z0-9$%]+", text.lower())
    qw = _re.findall(r"[a-z0-9$%]+", quote.lower())
    nums = {w for w in qw if any(ch.isdigit() for ch in w)}
    if nums & set(tw):
        return True
    grams = {tuple(qw[i:i + n]) for i in range(len(qw) - n + 1)}
    return any(tuple(tw[i:i + n]) in grams for i in range(len(tw) - n + 1))


def _median(xs):
    xs = [x for x in xs if isinstance(x, (int, float))]
    return statistics.median(xs) if xs else None


def price_range(answers):
    """The four-question price test, simplified: the low end is where as many buyers find a price getting
    expensive as find it too cheap; the high end is where as many find it too expensive as a bargain.
    Rough with 20 buyers: a range to check, not a price to set."""
    full = [a for a in answers if all(isinstance(a[k], (int, float)) for k in PRICES)]
    if len(full) < 5:
        return None
    n = float(len(full))
    points = sorted({a[k] for a in full for k in PRICES})

    def first(cond):
        return next((p for p in points if cond(p)), None)
    low = first(lambda p: sum(a["getting_expensive"] <= p for a in full) / n >= sum(a["too_cheap"] >= p for a in full) / n)
    high = first(lambda p: sum(a["too_expensive"] <= p for a in full) / n >= sum(a["bargain"] >= p for a in full) / n)
    return {"low": low, "high": high, "buyers": len(full)}


def summarize(d, version):
    state, _ = load(d)
    cards, rows = collect(d, version)
    count = Counter(a["answer"] for _, a in rows)
    # a trial counts as offered only when most buyers saw one; a few may say yes to a trial that isn't there
    offered = sum(a["try_free"] != "not_offered" for _, a in rows) * 2 > len(rows)
    triers = [(c, a) for c, a in rows if offered and a["try_free"] == "yes"]
    payers = [(c, a) for c, a in rows if a["answer"] == "yes" or (offered and a["try_free"] == "yes")]  # the ladder's audience

    def split(key):
        out = {}
        for c, a in rows:
            g = out.setdefault(c[key], Counter())
            g[a["answer"]] += 1
        return {k: dict(v) for k, v in out.items()}

    return {
        "version": version, "n": len(cards), "answered": len(rows), "missing": len(cards) - len(rows),
        "branch": state["profile"]["branch"], "first_question": first_question(state["profile"]),
        "yes": count["yes"], "no": count["no"], "try_free": len(triers), "ladder_n": len(payers),
        "try_free_offered": offered,
        "by_segment": split("segment"), "by_attitude": split("attitude"),
        "pay_model": dict(Counter(a["pay_model"] for _, a in payers)),
        "cadence": dict(Counter(a["cadence"] for _, a in payers)),
        "prices": {k: _median(a[k] for _, a in rows) for k in PRICES},
        "price_range": price_range([a for _, a in rows]),
        "price_answers": sum(all(isinstance(a[k], (int, float)) for k in PRICES) for _, a in rows),
        "price_unit": state["profile"]["price_unit"],
        "pays_today": [a["pays_today"] for _, a in rows],
        "reasons_no": [(c["id"], a["reason"]) for c, a in rows if a["answer"] == "no"],
        "reasons_yes": [(c["id"], a["reason"]) for c, a in rows if a["answer"] == "yes"],
        "objections": [(c["id"], a["objection"]) for c, a in rows if a["objection"]],
        "flips": [a["would_change_mind"] for _, a in rows if a["would_change_mind"]],
        "who_signs": [a["who_signs"] for _, a in payers],
        "commitment": [a["longest_commitment"] for _, a in payers],
        "pay_more_if": [a["pay_more_if"] for _, a in payers if a["pay_more_if"] not in ("", "none")],
        "echoes": sum(echoes(" ".join([a["reason"], a["objection"], a["would_change_mind"]]), c.get("said", ""))
                      for c, a in rows),
    }


def _table(head, rows):
    return ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)] + ["| " + " | ".join(map(str, r)) + " |" for r in rows]


def tally_md(s):
    n = s["answered"]
    head = "**%d of %d would pay this month** (%d no)" % (s["yes"], n, s["no"])
    if s["try_free_offered"]:
        head += " · %d would take the free trial" % s["try_free"]
    out = ["# Buyer panel: %s" % s["version"], "",
           head + (" · %d did not answer" % s["missing"] if s["missing"] else "") + ".",
           "", "Question asked: %s" % s["first_question"], "",
           "Simulated buyers, not customers. They say yes more than real people and lean toward the lowest-commitment "
           "way to pay. Read this for objections and wording; confirm money questions with real buyers.", ""]
    if s.get("echoes", 0) >= max(2, n // 10):
        out += ["Warning: %d of %d answers repeat the quote the buyer was shown. Their reasons may echo the quote "
                "rather than their own view; weigh them less." % (s["echoes"], n), ""]
    out += ["## By segment", ""] + _table(["segment", "would pay", "no"], [
        (k, v.get("yes", 0), v.get("no", 0)) for k, v in s["by_segment"].items()]) + [""]
    out += ["## By attitude", ""] + _table(["attitude", "would pay", "no"], [
        (k, v.get("yes", 0), v.get("no", 0)) for k, v in s["by_attitude"].items()]) + [""]
    out += ["## How they pay for this today", ""] + ["- %s" % x for x in s["pays_today"]] + [""]
    out += ["## Why they say no", ""] + (['- %s: "%s"' % r for r in s["reasons_no"]] or ["(nobody)"]) + [""]
    out += ["## Objections to this version", ""] + ['- %s: "%s"' % r for r in s["objections"]] + [""]
    out += ["## What would flip a no", ""] + ["- %s" % x for x in s["flips"]] + [""]
    pr, r = s["prices"], s["price_range"]
    out += ["## Price (all buyers, %s)" % s["price_unit"], "",
            "Median too cheap %s · bargain %s · getting expensive %s · too expensive %s" % (
                pr["too_cheap"], pr["bargain"], pr["getting_expensive"], pr["too_expensive"]), ""]
    out += [("Acceptable range: about %s to %s (from %d buyers; a range to check with real buyers, not a price "
             "to set)" % (r["low"], r["high"], r["buyers"])) if r else "Too few price answers for a range.", ""]
    if s["ladder_n"]:
        out += ["## The money ladder (%d %s who would pay or try it)" % (s["ladder_n"], "buyer" if s["ladder_n"] == 1 else "buyers"), ""]
        out += _table(["how they'd pay", "buyers"], sorted(s["pay_model"].items(), key=lambda x: -x[1])) + [""]
        out += _table(["how often", "buyers"], sorted(s["cadence"].items(), key=lambda x: -x[1])) + [""]
        out += ["Who signs:"] + ["- %s" % x for x in s["who_signs"]] + [""]
        out += ["Longest commitment they'd accept:"] + ["- %s" % x for x in s["commitment"]] + [""]
        out += ["Would pay more if:"] + ["- %s" % x for x in s["pay_more_if"]] + [""]
    return "\n".join(out)


def tally(d, version):
    s = summarize(d, version)
    _write(os.path.join(d, "results", version + ".json"), s)
    md = tally_md(s)
    with open(os.path.join(d, "results", version + ".md"), "w", encoding="utf-8") as fh:
        fh.write(md + "\n")
    return s, md


def _why_of(d, version):
    p = os.path.join(d, "versions", version + ".json") if d else ""
    return (_read(p).get("why") or "") if p and os.path.exists(p) else ""


def compare_md(a, b, d=None):
    def row(k):
        return (k, a[k], b[k], "%+d" % (b[k] - a[k]))
    out = ["# %s vs %s (same buyers)" % (a["version"], b["version"]), ""]
    why = _why_of(d, b["version"])
    if why:
        out += ["## What changed in %s, and why" % b["version"], "", why, ""]
    out += _table(["", a["version"], b["version"], "change"], [row("yes"), row("try_free"), row("no")]) + [""]
    models = sorted(set(a["pay_model"]) | set(b["pay_model"]))
    if models:
        out += _table(["how they'd pay", a["version"], b["version"]],
                      [(m, a["pay_model"].get(m, 0), b["pay_model"].get(m, 0)) for m in models]) + [""]
    ra, rb = a["price_range"] or {}, b["price_range"] or {}
    out += ["Price range: %s-%s → %s-%s (%s)" % (ra.get("low"), ra.get("high"), rb.get("low"), rb.get("high"), b["price_unit"]), ""]
    out += ["## Objections to %s (the next layer)" % b["version"], ""] + ['- %s: "%s"' % r for r in b["objections"]]
    return "\n".join(out)


def handoff(d):
    """What the founder carries to the next step: everything the panel built, in one file."""
    state, cards = load(d)
    results = {}
    rdir = os.path.join(d, "results")
    for f in sorted(os.listdir(rdir)) if os.path.isdir(rdir) else []:
        if f.endswith(".json"):
            results[f[:-5]] = _read(os.path.join(rdir, f))
    versions = {}
    vdir = os.path.join(d, "versions")
    for f in sorted(os.listdir(vdir)) if os.path.isdir(vdir) else []:
        vj = _read(os.path.join(vdir, f))
        versions[f[:-5]] = {"text": vj["text"], "why": vj.get("why", "")}
    out = {"source": "buyer-panel skill", "profile": state["profile"], "seed": state["seed"], "n": state["n"],
           "versions": versions, "results": results}
    _write(os.path.join(d, "handoff.json"), out)
    return out



# ── the loop: keep improving the pitch until it stops moving, then say which buyers to test for real ──
def versions_run(d):
    rdir = os.path.join(d, "results")
    names = [f[:-5] for f in os.listdir(rdir) if f.endswith(".json") and not f.startswith("screen-")] if os.path.isdir(rdir) else []
    vdir = os.path.join(d, "versions")
    order = {f[:-5]: os.path.getmtime(os.path.join(vdir, f)) for f in os.listdir(vdir)} if os.path.isdir(vdir) else {}
    return sorted(names, key=lambda v: order.get(v, 0))


def status(d):
    vs = versions_run(d)
    if not vs:
        return {"decision": "start", "say": "No version tallied yet."}
    ss = [_read(os.path.join(d, "results", v + ".json")) for v in vs]
    yes = [s["yes"] for s in ss]
    segs = {}
    for s in ss:
        for g, c in s["by_segment"].items():
            segs.setdefault(g, []).append(c.get("yes", 0))
    last = ss[-1]
    if len(ss) >= 3 and yes[-1] - yes[-2] < 2 and yes[-2] - yes[-3] < 2:
        decision, say = "test_real", "Two rewrites in a row moved would-pay by less than 2. Simulated buyers have told you what they can; test with real buyers."
    elif len(ss) >= 4:
        decision, say = "test_real", "Four versions tested. Stop rewriting; test the best version with real buyers."
    else:
        decision, say = "keep_going", ("Fix the top objection to %s and run the next version now (at least 3 versions "
                                       "before stopping). Ask the founder only before adding a claim about past results; "
                                       "mark new offers so they can agree to them." % vs[-1])
    ranked = sorted(last["by_segment"].items(), key=lambda kv: -kv[1].get("yes", 0))
    changed = {v: next((l.split(":", 1)[1].strip() for l in _why_of(d, v).splitlines()
                        if l.lower().startswith("changed:")), "") for v in vs}
    return {"decision": decision, "say": say, "versions": vs, "yes": yes, "by_segment": segs, "changed": changed,
            "best_groups": [g for g, c in ranked[:2] if c.get("yes", 0) > 0]}


def status_md(st):
    if st["decision"] == "start":
        return st["say"]
    rows = [(g,) + tuple(v) for g, v in st["by_segment"].items()]
    out = ["## %s" % st["decision"].replace("_", " "), "",
           "Would pay, by version: " + " → ".join("%s %d" % kv for kv in zip(st["versions"], st["yes"])), ""]
    out += _table(["buyer group"] + st["versions"], rows)
    ch = [(v, st.get("changed", {}).get(v)) for v in st["versions"]]
    if any(c for _, c in ch):
        out += ["", "What each version changed:"] + ["- %s: %s" % (v, c or "the starting version") for v, c in ch]
    out += ["", st["say"]]
    if st["best_groups"]:
        out += ["", "Buyer groups to test first with real buyers: " + "; ".join(st["best_groups"]) +
                ". Confidence: Low (simulated only)."]
    return "\n".join(out)

# ── run record: version, timing, results, rating (local only) ───────────────────
HERE = os.path.dirname(os.path.abspath(__file__))


def skill_version():
    try:
        with open(os.path.join(HERE, "..", "VERSION"), encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:
        return "unknown"


def run_record(d):
    p = os.path.join(d, "run.json")
    if os.path.exists(p):
        return _read(p)
    return {"skill": "buyer-panel", "version": skill_version(), "stages": {}, "metrics": {}, "rating": None}


def save_record(d, rec):
    _write(os.path.join(d, "run.json"), rec)


def stage(d, name, now=None):
    rec = run_record(d)
    rec["stages"].setdefault(name, int(now if now is not None else time.time()))
    save_record(d, rec)
    return rec


def rate(d, score, note=""):
    if score not in (1, 2, 3, 4, 5):
        raise PanelError("--score must be 1 to 5")
    rec = run_record(d)
    rec["rating"] = {"score": score, "note": note}
    save_record(d, rec)
    return rec


def summary(dirs):
    runs = [_read(os.path.join(x, "run.json")) for x in dirs if os.path.exists(os.path.join(x, "run.json"))]
    by = {}
    for r in runs:
        by.setdefault(r.get("version"), []).append(r)
    rows = []
    for v, rs in sorted(by.items(), key=lambda kv: str(kv[0])):
        mins = [round((max(r["stages"].values()) - min(r["stages"].values())) / 60) for r in rs if len(r["stages"]) >= 2]
        scores = [r["rating"]["score"] for r in rs if r.get("rating")]
        profiles = [r["metrics"].get("profiles") for r in rs if r["metrics"].get("profiles")]
        rows.append([v, len(rs), round(sum(profiles) / len(profiles), 1) if profiles else "-",
                     round(sum(mins) / len(mins), 1) if mins else "-", round(sum(scores) / len(scores), 1) if scores else "-"])
    return _table(["version", "runs", "profiles screened", "minutes", "rating"], rows)


# ── market map and screen: many buyer profiles, one quick isolated question each ──
MEASURES = ("clear_problem", "budget", "market_size", "reach", "crowded")
MAP_FIELDS = ("name", "size", "role", "need", "pays_today", "budget", "where", "built_from")
LANDS = ("yes", "no")
MAP_MIN, MAP_MAX = 12, 20


def validate_map(m, minimum=MAP_MIN):
    rows = (m or {}).get("profiles")
    if not isinstance(rows, list) or not (minimum <= len(rows) <= MAP_MAX):
        raise PanelError("map needs %d to %d profiles, got %s" % (minimum, MAP_MAX, len(rows) if isinstance(rows, list) else 0))
    for i, r in enumerate(rows, 1):
        miss = [f for f in MAP_FIELDS if not str(r.get(f) or "").strip()]
        miss += ["measures." + k for k in MEASURES if not str((r.get("measures") or {}).get(k) or "").strip()]
        if "companies" in r and (not isinstance(r["companies"], int) or r["companies"] < 1):
            miss.append("companies must be a count from buyer-list")
        if miss:
            raise PanelError("profile %d (%s) is missing: %s" % (i, r.get("name", "?"), ", ".join(miss)))
    names = [r["name"] for r in rows]
    if len(set(names)) != len(names):
        raise PanelError("profile names must be unique")
    return [dict(r, id="P%02d" % i) for i, r in enumerate(rows, 1)]


def screen_schema():
    return {"type": "object", "additionalProperties": False, "required": ["lands", "why", "would_need"],
            "properties": {"lands": {"type": "string", "enum": list(LANDS)},
                           "why": {"type": "string"}, "would_need": {"type": "string"}}}


SCREEN_SYSTEM = """You are one real buyer of this type, seeing an offer for the first time: {who}
Most offers don't land with most buyers. You are busy and fine without new vendors. Answer only as this buyer."""


def screen_question(offer_text):
    return ("The offer:\n\n%s\n\nWould you reply, sign up or book a call this week? There is no maybe: if you "
            "would not act this week, the answer is no. Answer lands (yes or no), why in under 20 words in your "
            "own voice, and would_need: the one thing that would have to be true for you to say yes." % offer_text.strip())


def screen_problem(a):
    if not isinstance(a, dict):
        return "not an object"
    if a.get("lands") not in LANDS:
        return "lands must be yes or no"
    if not str(a.get("why") or "").strip():
        return "missing why"
    return None


def screen(d, map_path, version_path, model="sonnet", concurrency=4, runner=_call, minimum=MAP_MIN):
    rows = validate_map(_read(map_path), minimum)
    v = _vname(version_path)
    with open(version_path, encoding="utf-8") as fh:
        offer_text = fh.read()
    _write(os.path.join(d, "map.json"), {"profiles": rows})

    def one(r):
        who_txt = "%s. %s; %s decides. Needs: %s. Pays today: %s." % (r["name"], r["size"], r["role"], r["need"], r["pays_today"])
        cmd = ["claude", "-p", "--safe-mode", "--model", model, "--no-session-persistence", "--tools", "",
               "--output-format", "json", "--json-schema", json.dumps(screen_schema()),
               "--system-prompt", SCREEN_SYSTEM.format(who=who_txt)]
        try:
            code, out, err = runner(cmd, screen_question(offer_text))
        except (OSError, subprocess.TimeoutExpired) as e:
            return r, None, "%s: %s" % (type(e).__name__, e)
        if code != 0:
            return r, None, "exit %d: %s" % (code, (err or out).strip()[-200:])
        try:
            a = json.loads(out).get("structured_output")
        except json.JSONDecodeError:
            return r, None, "non-JSON output"
        p = screen_problem(a)
        return (r, a, None) if not p else (r, None, "bad answer: " + p)

    results, failed = [], []
    with cf.ThreadPoolExecutor(max(1, concurrency)) as ex:
        for r, a, err in ex.map(one, rows):
            if a:
                results.append(dict(a, id=r["id"], name=r["name"]))
            else:
                failed.append((r["id"], err))
    order = {"yes": 0, "no": 1}
    results.sort(key=lambda x: (order[x["lands"]], x["id"]))
    by_id = {r["id"]: r for r in rows}
    head = ["id", "profile", "companies", "lands", "why", "would need"] + [k.replace("_", " ") for k in MEASURES]
    body = [[x["id"], x["name"], by_id[x["id"]].get("companies", "-"), x["lands"], x["why"], x["would_need"]] + [by_id[x["id"]]["measures"][k] for k in MEASURES]
            for x in results]
    c = Counter(x["lands"] for x in results)
    needs = Counter(x["would_need"].strip().lower()[:60] for x in results)
    md = "## Screen: %s, %d buyer profiles (simulated)\n\n**%d of %d would act this week** (%d no)%s\n\n%s" % (
        v, len(rows), c["yes"], len(results), c["no"],
        (" · %d failed: %s" % (len(failed), ", ".join(i for i, _ in failed))) if failed else "",
        "\n".join(_table(head, body)))
    if results and c["yes"] in (0, len(results)):
        md += ("\n\nEvery profile answered the same way, so the screen can't rank them. Rank by the measures and "
               "the 'would need' answers instead, and fix the shared objection before the deep panel.")
    _write(os.path.join(d, "results", "screen-%s.json" % v), {"results": results, "failed": failed})
    with open(os.path.join(d, "results", "screen-%s.md" % v), "w", encoding="utf-8") as fh:
        fh.write(md + "\n")
    return results, failed, md


# ── CLI ─────────────────────────────────────────────────────────────────────────
def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dir", default="panel")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    p = sub.add_parser("stage"); p.add_argument("--name", required=True)
    p = sub.add_parser("rate"); p.add_argument("--score", type=int, required=True); p.add_argument("--note", default="")
    p = sub.add_parser("summary"); p.add_argument("dirs", nargs="+")
    p = sub.add_parser("screen"); p.add_argument("--map", required=True); p.add_argument("--version", required=True); p.add_argument("--model", default="sonnet"); p.add_argument("--concurrency", type=int, default=4); p.add_argument("--min", type=int, default=MAP_MIN)
    p = sub.add_parser("init"); p.add_argument("--profile", required=True); p.add_argument("--n", type=int, default=20); p.add_argument("--seed", type=int, default=7)
    p = sub.add_parser("run"); p.add_argument("--version", required=True); p.add_argument("--model", default="sonnet"); p.add_argument("--concurrency", type=int, default=4)
    p = sub.add_parser("briefs"); p.add_argument("--version", required=True)
    p = sub.add_parser("save"); p.add_argument("--version", required=True); p.add_argument("--id", required=True)
    p = sub.add_parser("check"); p.add_argument("--version", required=True)
    p = sub.add_parser("tally"); p.add_argument("--version", required=True)
    p = sub.add_parser("compare"); p.add_argument("--a", required=True); p.add_argument("--b", required=True)
    sub.add_parser("handoff")
    args = ap.parse_args(argv)
    d = args.dir
    try:
        if args.cmd == "status":
            print(status_md(status(d)))
        elif args.cmd == "stage":
            stage(d, args.name)
            rec = run_record(d); st = rec["stages"]; print("noted %s (%d min since start)" % (args.name, (max(st.values()) - min(st.values())) // 60))
        elif args.cmd == "rate":
            rate(d, args.score, args.note)
            print("rated %d" % args.score)
        elif args.cmd == "summary":
            print(summary(args.dirs))
        elif args.cmd == "screen":
            results, failed, md = screen(d, args.map, args.version, args.model, args.concurrency, minimum=args.min)
            rec = stage(d, "screened")
            rec["metrics"]["profiles"] = len(results) + len(failed)
            rec["metrics"]["screen"] = dict(Counter(x["lands"] for x in results))
            save_record(d, rec)
            print(md)
            for cid, err in failed:
                print("  %s: %s" % (cid, err))
        elif args.cmd == "init":
            cards = init(d, args.profile, args.n, args.seed)
            print("dealt %d buyers (seed %d) into %s. Next: run --version <file>" % (len(cards), args.seed, d))
        elif args.cmd == "run":
            print(billing_note())
            with open(args.version, encoding="utf-8") as fh:
                warn = copy_warnings(fh.read())
            if warn:
                print("Reads like AI wrote it (%s). Buyers notice; consider rewriting in plain words." % ", ".join(warn))
            todo, failed, cost = run(d, args.version, args.model, args.concurrency)
            paid = bool(os.environ.get("ANTHROPIC_API_KEY"))
            print("%d buyers asked, %d failed%s" % (todo, len(failed), (
                (", cost $%.2f" % cost) if paid else (", about $%.2f at API prices (on your plan, not billed)" % cost))
                if cost else ""))
            for cid, err in failed:
                print("  %s: %s" % (cid, err))
            if failed and all("exit" in e or "OSError" in e or "FileNotFound" in e for _, e in failed):
                print("If every call failed, `claude` may be logged out or missing: run `claude` then /login, or use `briefs`.")
        elif args.cmd == "briefs":
            for cid, path in briefs(d, args.version):
                print("%s=%s" % (cid, path))
        elif args.cmd == "save":
            save(d, args.version, args.id, sys.stdin.read())
            print("saved %s" % args.id)
        elif args.cmd == "check":
            bad = check(d, args.version)
            print("all answers present and valid" if not bad else "missing or broken: " + " ".join(bad))
        elif args.cmd == "tally":
            s, md = tally(d, args.version)
            rec = stage(d, "tally_" + args.version)
            rec["metrics"]["panel_" + args.version] = {"answered": s["answered"], "yes": s["yes"], "try_free": s["try_free"], "no": s["no"]}
            save_record(d, rec)
            print(md)
        elif args.cmd == "compare":
            a, b = summarize(d, args.a), summarize(d, args.b)
            md = compare_md(a, b, d)
            with open(os.path.join(d, "results", "%s-vs-%s.md" % (args.a, args.b)), "w", encoding="utf-8") as fh:
                fh.write(md + "\n")
            print(md)
        elif args.cmd == "handoff":
            handoff(d)
            print("wrote %s" % os.path.join(d, "handoff.json"))
    except PanelError as e:
        print("error: %s" % e, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
