#!/usr/bin/env python3
"""Buyer panel: bookkeeping for a panel of simulated buyers. Standard library only.

    python3 panel.py companies --list companies.csv [--min 200] [--dir panel]  # check the long list
    python3 panel.py clusters  --list companies.csv [--dir panel]               # group the fits
    python3 panel.py screen  --map map.json --version v1.md [--model sonnet] [--dir panel]   # wide first pass
    python3 panel.py init    --profile profile.json [--n 20] [--seed 7] [--dir panel]
    python3 panel.py run     --version v1.md [--model sonnet] [--concurrency 4] [--dir panel]
    python3 panel.py briefs  --version v1.md [--dir panel]     # fallback: one brief per buyer, for sub-agents
    python3 panel.py save    --version v1 --id B03 < answer.json [--dir panel]
    python3 panel.py check   --version v1 [--dir panel]
    python3 panel.py tally   --version v1 [--dir panel]
    python3 panel.py compare --a v1 --b v2 [--dir panel]
    python3 panel.py handoff [--dir panel]

Every buyer answers alone (a separate headless `claude -p` call with no tools, no files and no memory, or a
separate sub-agent). The script never answers for a buyer: every number it prints is counted from the answer
files. Simulated buyers find objections and wording problems. They are not customers, they say yes more than
real people do, and they are weak on HOW people pay. Confirm anything that matters with real buyers.
"""

import argparse
import concurrent.futures as cf
import csv
import re
import json
import os
import random
import statistics
import subprocess
import sys
import tempfile
from collections import Counter

BRANCHES = ("nobody_pays", "rivals_charge", "has_price")
ANSWERS = ("yes", "no")
TRY_FREE = ("yes", "no", "not_offered")
PAY_MODELS = ("per_use", "monthly_subscription", "monthly_block", "named_person_monthly", "hourly",
              "one_time_project", "percent_of_results", "yearly_contract", "none")
CADENCES = ("one_time", "monthly", "seasonal", "yearly", "none")
FIELDS = ("pays_today", "answer", "try_free", "reason", "objection", "would_change_mind", "pay_model", "pay_model_why",
          "cadence", "who_signs", "longest_commitment", "fair_price", "walk_away_price", "pay_more_if")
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
                  "fair_price": num, "walk_away_price": num})
    return {"type": "object", "properties": props, "required": list(FIELDS), "additionalProperties": False}


SYSTEM = """You are one real buyer, seeing an offer for the first time. Stay in character.

Who you are:
{who}

How to answer:
- Most people buy nothing they see. Saying no or ignoring it is the normal outcome; say yes only if you, with your money and your week, would pay.
- Nobody who made this will read your answer. Do not be polite, encouraging or constructive for their sake.
- Judge only what is written. Missing information counts against the offer. Do not invent facts about it.
- Answer about how YOU would really pay, given how you pay for this job today. Do not pick the option that sounds most sensible on paper."""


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
If you answer no AND would not take a free trial, answer steps 4-9 with "none" or null. If you would pay, or would take the free trial, answer steps 4-9 as the person deciding whether to pay after it.
1. pays_today: what you spend today on this job, to whom, and how you pay it (salary, hourly, per use, monthly, nothing...).
2. answer: {q} yes or no: would you pay for it this month? try_free: if the offer has a free trial or free batch, would you take it (yes or no)? If it has none, not_offered.
3. reason: why, in one or two sentences, in your own voice. objection: the doubt that weighs most about THIS offer. would_change_mind: the one thing that would flip your answer, or empty.
4. pay_model: how you would actually want to pay: {models}. pay_model_why: why, one line.
5. cadence: one_time, monthly, seasonal, yearly or none.
6. who_signs: who decides and from which budget.
7. longest_commitment: the longest contract or commitment you would accept.
8. fair_price and walk_away_price: numbers, in {unit}. Null if you would not pay.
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
    for k in ("fair_price", "walk_away_price"):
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


def run(d, version_path, model="sonnet", concurrency=4, runner=_call):
    state, cards = load(d)
    v = _vname(version_path)
    with open(version_path, encoding="utf-8") as fh:
        offer_text = fh.read()
    _write(os.path.join(d, "versions", v + ".json"), {"text": offer_text})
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
    v = _vname(version_path)
    with open(version_path, encoding="utf-8") as fh:
        offer_text = fh.read()
    _write(os.path.join(d, "versions", v + ".json"), {"text": offer_text})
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


def _median(xs):
    xs = [x for x in xs if isinstance(x, (int, float))]
    return statistics.median(xs) if xs else None


def summarize(d, version):
    state, _ = load(d)
    cards, rows = collect(d, version)
    count = Counter(a["answer"] for _, a in rows)
    triers = [(c, a) for c, a in rows if a["try_free"] == "yes"]
    payers = [(c, a) for c, a in rows if a["answer"] == "yes" or a["try_free"] == "yes"]  # the ladder's audience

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
        "try_free_offered": sum(a["try_free"] != "not_offered" for _, a in rows),
        "by_segment": split("segment"), "by_attitude": split("attitude"),
        "pay_model": dict(Counter(a["pay_model"] for _, a in payers)),
        "cadence": dict(Counter(a["cadence"] for _, a in payers)),
        "fair_price_median": _median(a["fair_price"] for _, a in payers),
        "walk_away_median": _median(a["walk_away_price"] for _, a in payers),
        "price_unit": state["profile"]["price_unit"],
        "pays_today": [a["pays_today"] for _, a in rows],
        "reasons_no": [(c["id"], a["reason"]) for c, a in rows if a["answer"] == "no"],
        "reasons_yes": [(c["id"], a["reason"]) for c, a in rows if a["answer"] == "yes"],
        "objections": [(c["id"], a["objection"]) for c, a in rows if a["objection"]],
        "flips": [a["would_change_mind"] for _, a in rows if a["would_change_mind"]],
        "who_signs": [a["who_signs"] for _, a in payers],
        "commitment": [a["longest_commitment"] for _, a in payers],
        "pay_more_if": [a["pay_more_if"] for _, a in payers if a["pay_more_if"] not in ("", "none")],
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
    out += ["## By segment", ""] + _table(["segment", "would pay", "no"], [
        (k, v.get("yes", 0), v.get("no", 0)) for k, v in s["by_segment"].items()]) + [""]
    out += ["## By attitude", ""] + _table(["attitude", "would pay", "no"], [
        (k, v.get("yes", 0), v.get("no", 0)) for k, v in s["by_attitude"].items()]) + [""]
    out += ["## How they pay for this today", ""] + ["- %s" % x for x in s["pays_today"]] + [""]
    out += ["## Why they say no", ""] + (['- %s: "%s"' % r for r in s["reasons_no"]] or ["(nobody)"]) + [""]
    out += ["## Objections to this version", ""] + ['- %s: "%s"' % r for r in s["objections"]] + [""]
    out += ["## What would flip a no", ""] + ["- %s" % x for x in s["flips"]] + [""]
    if s["ladder_n"]:
        out += ["## The money ladder (%d buyers who would pay or try it)" % s["ladder_n"], ""]
        out += _table(["how they'd pay", "buyers"], sorted(s["pay_model"].items(), key=lambda x: -x[1])) + [""]
        out += _table(["how often", "buyers"], sorted(s["cadence"].items(), key=lambda x: -x[1])) + [""]
        out += ["Median fair price: %s · median walk-away: %s (%s)" % (
            s["fair_price_median"], s["walk_away_median"], s["price_unit"]), ""]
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


def compare_md(a, b):
    def row(k):
        return (k, a[k], b[k], "%+d" % (b[k] - a[k]))
    out = ["# %s vs %s (same buyers)" % (a["version"], b["version"]), ""]
    out += _table(["", a["version"], b["version"], "change"], [row("yes"), row("try_free"), row("no")]) + [""]
    models = sorted(set(a["pay_model"]) | set(b["pay_model"]))
    if models:
        out += _table(["how they'd pay", a["version"], b["version"]],
                      [(m, a["pay_model"].get(m, 0), b["pay_model"].get(m, 0)) for m in models]) + [""]
    out += ["Median fair price: %s → %s (%s)" % (a["fair_price_median"], b["fair_price_median"], b["price_unit"]), ""]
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
        versions[f[:-5]] = _read(os.path.join(vdir, f))["text"]
    out = {"source": "buyer-panel skill", "profile": state["profile"], "seed": state["seed"], "n": state["n"],
           "versions": versions, "results": results}
    _write(os.path.join(d, "handoff.json"), out)
    return out


# ── long list: 200+ real companies, each judged one by one, then grouped ─────────
COMPANY_FIELDS = ("name", "website", "industry", "niche", "size_band", "size_evidence", "decides", "source",
                  "fit", "fit_reason", "evidence_url")
SIZE_BANDS = ("solo", "2-10", "11-50", "51-200", "201-1000", "1000+", "unknown")
FITS = ("fit", "maybe", "no")
LIST_MIN = 200
CLUSTER_MIN = 3  # a group needs at least this many real companies to become a buyer profile


def _domain(url):
    u = re.sub(r"^[a-z]+://", "", str(url or "").strip().lower())
    return u.split("/")[0].removeprefix("www.")


def load_companies(path, minimum=LIST_MIN):
    try:
        with open(path, encoding="utf-8", newline="") as fh:
            rows = list(csv.DictReader(fh))
    except FileNotFoundError:
        raise PanelError("no such file: %s" % path)
    if rows and set(COMPANY_FIELDS) - set(rows[0]):
        raise PanelError("columns missing: %s" % ", ".join(sorted(set(COMPANY_FIELDS) - set(rows[0]))))
    problems, seen = [], {}
    for i, r in enumerate(rows, 2):
        r = {k: (r.get(k) or "").strip() for k in COMPANY_FIELDS}
        rows[i - 2] = r
        tag = "row %d (%s)" % (i, r["name"] or "?")
        for f in ("name", "website", "industry", "source", "fit_reason"):
            if not r[f]:
                problems.append("%s: no %s" % (tag, f))
        if r["size_band"] not in SIZE_BANDS:
            problems.append("%s: size_band must be one of %s" % (tag, ", ".join(SIZE_BANDS)))
        if r["fit"] not in FITS:
            problems.append("%s: fit must be fit, maybe or no" % tag)
        if r["fit"] in ("fit", "maybe") and not r["evidence_url"]:
            problems.append("%s: a fit or maybe needs evidence_url (the page that shows it)" % tag)
        dom = _domain(r["website"])
        if dom in seen:
            problems.append("%s: same website as row %d" % (tag, seen[dom]))
        seen.setdefault(dom, i)
    if problems:
        raise PanelError("%d problems in the list:\n  " % len(problems) + "\n  ".join(problems[:25]))
    if len(rows) < minimum:
        raise PanelError("the long list has %d companies; it needs at least %d. Find more, or pass --min with the "
                         "reason the market is smaller" % (len(rows), minimum))
    return rows


def companies_md(rows):
    c = Counter(r["fit"] for r in rows)
    by_ind = Counter((r["industry"], r["fit"]) for r in rows)
    inds = sorted({r["industry"] for r in rows}, key=lambda x: -sum(by_ind[(x, f)] for f in FITS))
    body = [[ind, by_ind[(ind, "fit")], by_ind[(ind, "maybe")], by_ind[(ind, "no")]] for ind in inds]
    src = Counter(r["source"].split(":")[0].strip() for r in rows)
    return ("## Long list: %d companies, %d fit, %d maybe, %d no\n\n%s\n\nWhere they came from: %s" % (
        len(rows), c["fit"], c["maybe"], c["no"], _table(["industry", "fit", "maybe", "no"], body),
        ", ".join("%s %d" % kv for kv in src.most_common(8))))


def clusters(rows, minimum=CLUSTER_MIN):
    """Group fits and maybes by industry, niche and size. Groups under `minimum` are listed apart."""
    groups = {}
    for r in rows:
        if r["fit"] == "no":
            continue
        key = (r["industry"], r["niche"] or "general", r["size_band"])
        groups.setdefault(key, []).append(r)
    out = []
    for (ind, niche, size), rs in groups.items():
        out.append({"cluster": "%s / %s / %s" % (ind, niche, size), "industry": ind, "niche": niche, "size_band": size,
                    "companies": len(rs), "fit": sum(r["fit"] == "fit" for r in rs),
                    "maybe": sum(r["fit"] == "maybe" for r in rs),
                    "decides": Counter(r["decides"] for r in rs if r["decides"]).most_common(1)[0][0] if any(r["decides"] for r in rs) else "",
                    "examples": [r["name"] for r in rs[:4]]})
    out.sort(key=lambda g: (-g["fit"], -g["companies"], g["cluster"]))
    big = [g for g in out if g["companies"] >= minimum]
    small = [g for g in out if g["companies"] < minimum]
    return big, small


def clusters_md(big, small, minimum=CLUSTER_MIN):
    head = ["cluster (industry / niche / size)", "companies", "fit", "maybe", "who decides", "examples"]
    rows = [[g["cluster"], g["companies"], g["fit"], g["maybe"], g["decides"], ", ".join(g["examples"])] for g in big]
    md = "## Clusters with %d+ companies: %d\n\n%s" % (minimum, len(big), _table(head, rows))
    if small:
        md += "\n\nSmaller groups (merge into a neighbour or leave out, and say which): " + "; ".join(
            "%s (%d)" % (g["cluster"], g["companies"]) for g in small)
    return md


# ── market map and screen: many buyer profiles, one quick isolated question each ──
MEASURES = ("clear_problem", "budget", "market_size", "reach", "crowded")
MAP_FIELDS = ("name", "cluster", "size", "role", "need", "pays_today", "budget", "where", "built_from")
LANDS = ("yes", "maybe", "no")
MAP_MIN, MAP_MAX = 12, 20


def validate_map(m, minimum=MAP_MIN, companies=None):
    rows = (m or {}).get("profiles")
    if not isinstance(rows, list) or not (minimum <= len(rows) <= MAP_MAX):
        raise PanelError("map needs %d to %d profiles, got %s" % (minimum, MAP_MAX, len(rows) if isinstance(rows, list) else 0))
    for i, r in enumerate(rows, 1):
        miss = [f for f in MAP_FIELDS if not str(r.get(f) or "").strip()]
        miss += ["measures." + k for k in MEASURES if not str((r.get("measures") or {}).get(k) or "").strip()]
        if not isinstance(r.get("companies"), int) or r.get("companies", 0) < 1:
            miss.append("companies (how many on the long list)")
        if not isinstance(r.get("examples"), list) or not r.get("examples"):
            miss.append("examples (real companies from the long list)")
        if miss:
            raise PanelError("profile %d (%s) is missing: %s" % (i, r.get("name", "?"), ", ".join(miss)))
        if companies is not None:
            known = {c["name"].lower() for c in companies}
            stray = [e for e in r["examples"] if str(e).lower() not in known]
            if stray:
                raise PanelError("profile %d (%s): examples not on the long list: %s" % (i, r["name"], ", ".join(stray)))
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
    return ("The offer:\n\n%s\n\nWould this land with you: would you want to hear more, reply or book? "
            "Answer lands (yes, maybe or no), why in under 20 words in your own voice, and would_need: the one "
            "thing that would have to be true for you to say yes." % offer_text.strip())


def screen_problem(a):
    if not isinstance(a, dict):
        return "not an object"
    if a.get("lands") not in LANDS:
        return "lands must be yes, maybe or no"
    if not str(a.get("why") or "").strip():
        return "missing why"
    return None


def screen(d, map_path, version_path, model="sonnet", concurrency=4, runner=_call, minimum=MAP_MIN, list_path=None):
    rows = validate_map(_read(map_path), minimum, load_companies(list_path, 0) if list_path else None)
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
    order = {"yes": 0, "maybe": 1, "no": 2}
    results.sort(key=lambda x: (order[x["lands"]], x["id"]))
    by_id = {r["id"]: r for r in rows}
    head = ["id", "profile", "companies", "lands", "why", "would need"] + [k.replace("_", " ") for k in MEASURES]
    body = [[x["id"], x["name"], by_id[x["id"]]["companies"], x["lands"], x["why"], x["would_need"]] + [by_id[x["id"]]["measures"][k] for k in MEASURES]
            for x in results]
    c = Counter(x["lands"] for x in results)
    md = "## Screen: %s, %d buyer profiles (simulated)\n\n**%d yes, %d maybe, %d no**%s\n\n%s" % (
        v, len(rows), c["yes"], c["maybe"], c["no"],
        (" · %d failed: %s" % (len(failed), ", ".join(i for i, _ in failed))) if failed else "", _table(head, body))
    _write(os.path.join(d, "results", "screen-%s.json" % v), {"results": results, "failed": failed})
    with open(os.path.join(d, "results", "screen-%s.md" % v), "w", encoding="utf-8") as fh:
        fh.write(md + "\n")
    return results, failed, md


# ── CLI ─────────────────────────────────────────────────────────────────────────
def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dir", default="panel")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("companies"); p.add_argument("--list", required=True); p.add_argument("--min", type=int, default=LIST_MIN)
    p = sub.add_parser("clusters"); p.add_argument("--list", required=True); p.add_argument("--cluster-min", type=int, default=CLUSTER_MIN)
    p = sub.add_parser("screen"); p.add_argument("--list", default=None); p.add_argument("--map", required=True); p.add_argument("--version", required=True); p.add_argument("--model", default="sonnet"); p.add_argument("--concurrency", type=int, default=4); p.add_argument("--min", type=int, default=MAP_MIN)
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
        if args.cmd == "companies":
            md = companies_md(load_companies(args.list, args.min))
            _write_text(os.path.join(d, "results", "companies.md"), md)
            print(md)
        elif args.cmd == "clusters":
            big, small = clusters(load_companies(args.list, 0), args.cluster_min)
            md = clusters_md(big, small, args.cluster_min)
            _write(os.path.join(d, "results", "clusters.json"), {"clusters": big, "small": small})
            _write_text(os.path.join(d, "results", "clusters.md"), md)
            print(md)
        elif args.cmd == "screen":
            results, failed, md = screen(d, args.map, args.version, args.model, args.concurrency, minimum=args.min,
                                         list_path=args.list)
            print(md)
            for cid, err in failed:
                print("  %s: %s" % (cid, err))
        elif args.cmd == "init":
            cards = init(d, args.profile, args.n, args.seed)
            print("dealt %d buyers (seed %d) into %s. Next: run --version <file>" % (len(cards), args.seed, d))
        elif args.cmd == "run":
            todo, failed, cost = run(d, args.version, args.model, args.concurrency)
            print("%d buyers asked, %d failed%s" % (todo, len(failed), (", cost $%.2f" % cost) if cost else ""))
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
            print(md)
        elif args.cmd == "compare":
            a, b = summarize(d, args.a), summarize(d, args.b)
            md = compare_md(a, b)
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
