#!/usr/bin/env python3
"""sched_digest_eval: the scheduling digest against the recorded cases.

A hosted scheduling turn may carry the digest of the rules
(prompts/CLAUDE-scheduling-remote.md) in place of skills/scheduling-rules.md
(ea-config.json `scheduling_digest`, off by default). Two checks say
whether that is safe to turn on.

`table` (offline, no model): for each recorded scheduling case (the
release suite's tests/release/cases/scheduling/*.json and the scheduling
fixtures of tests/evals/fixtures/), the rules the case touches and where
the digest has each: `digest` (the digest carries it and its key phrase
is in the hosted text), `full file` (the digest sends the turn to the
full file for it, which costs a Read), `claimed` (a covers comment names
it but the key phrase is not in the text) or `missing`. A case touches a
rule when one of the rule's cues is in the case's request, thread or
expectations (CATALOG). Exit 1 when a touched rule is `missing` or
`claimed`.

`ab --hosted` (the owner starts it; it spends hosted tokens): up to ten
release scheduling cases, each run twice through a tool-less hosted
model, once with the full rules and once with the digest. Both arms get
what a real scheduling turn carries around the rules (the operating file
prompts/CLAUDE-scheduling.md before them, the staged-events guide after),
the same request and the same canned tool answers (the solver,
validate-draft, check-attendees and resolve-contact), so the rules are
the only difference. The thread shows what a get-conversation read
does: each sender's name and address, To and CC, and the user's own
messages marked. Each answer is checked by the
release suite's scheduling checks and by the rules a tool-less answer
can show (canonical verbs, absolute paths, no em-dash, sender-only on a
poll, a staged event inviting everyone the case names and nobody
else); both answers and the checks are written to the owner's private
store for reading side by side. Without --hosted it prints what it would
run and calls no model.

    python3 scripts/sched_digest_eval.py table [--detail] [--json]
    python3 scripts/sched_digest_eval.py ab                       # the plan only
    python3 scripts/sched_digest_eval.py ab --hosted [--max 10] [--model M] [--today YYYY-MM-DD]

The A/B store: <EA_PRIVATE_DIR>/sched-digest-ab/<stamp>/ (results.json,
report.md).
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "preprocessor"))
sys.path.insert(0, str(REPO / "tests" / "release"))

import remote_sched_prompt as rsp  # noqa: E402

RELEASE_CASES = REPO / "tests" / "release" / "cases" / "scheduling"
EVAL_FIXTURES = REPO / "tests" / "evals" / "fixtures"
FIXTURE_NAME = re.compile(r"schedul|poll|meeting|invite", re.I)
AB_MAX = 10
MODEL_PATH = str(rsp.RULES_FILE)

# The rules a case can touch: (section, step or None, the rule in a few
# words, the cue in a case, the key phrase the hosted digest carries for
# it, or None for a rule the digest sends to the full file).
CATALOG = [
    ("The calendar is the only source of day/time rules", None, "the solver's tokens are the only day/time rules",
     r"\b(\d+ ?minutes?|duration|next week|find (?:a )?time|find something|times)\b", "calendar_preferences.tokens"),
    ("The calendar is the only source of day/time rules", None, "30 minutes unless the request says otherwise",
     r"\b(\d+ ?minutes?|duration|hour)\b|find (?:a )?time", "Duration 30 minutes unless"),
    ("Video links", None, "online meetings use the institution's platform",
     r"\b(zoom|teams|video|online)\b", "no other platform"),
    ("Calendar invites vs. confirmation emails", None, "the invite is the notice, no extra email",
     r"\binvite\b", "The invite is the notice"),
    ("EA-Managed holds", None, "a hold nobody is invited to", r"\bholds?\b", '"hold": true'),
    ("Preference tokens", None, "token meanings (wh, nm, p0, p1, p2)",
     r"working hours|no-meeting|\bp[012]\b|\bnm\b|preference", None),
    ("[auto] mirrors and [note]", None, "never edit an [auto] event", r"\[auto\]|\[note\]|mirror", "[auto]"),
    ("Conversational proposals", None, "propose conversationally from the solver's options",
     r"\b(offer|propose|times that work|reply with|follow up with)\b", "How do A, B or C sound"),
    ("Conversational proposals", None, "a yes or a follow-up with times carries two or three solver times",
     r"follow up with .*times|\breply yes\b|yes carries", "A yes offers two or three propose-meeting times"),
    ("Preference overrides for important meetings", None, "surface the soft tokens with their labels",
     r"outside working hours|override|\bdean\b|program officer|warning for the user", "applied_preferences"),
    ("Calendar source failures", None, "a failed calendar source makes no time certain",
     r"failed to load|calendar_fetch_errors", "calendar_fetch_errors"),
    ("Canonical tool selection", None, "validate-draft for the user, check-attendees for others",
     r"check my calendar|\bfree\b|\bbusy\b|packed|which work|works? for", "check-attendees"),
    ("Forbidden subcommands", None, "no verb outside the five", r"get-availability|find-slots|check-slots|dead .*tool",
     "nothing else exists"),
    ("Absolute paths only", None, "absolute script paths", r"relative path|absolute path", "absolute paths"),
    ("Date hygiene", None, "a weekday that disagrees with its date: ask",
     r"\b(mon|tues|wednes|thurs|fri|satur|sun)day\b|\{\{[+-]\d+d", "date -d"),
    ("Scheduling modes", None, "decide the mode from the thread", r"schedul|\bmeet|\bcall\b|\bsync\b",
     "Decide the mode"),
    ("Scheduling modes", None, "someone else is scheduling it: wait",
     r"will send (?:a few )?times|send a poll|scheduling liaison|coordinator", "someone else is scheduling it"),
    ("Scheduling modes", None, "the user asks for times anyway: propose them",
     r"will send (?:a few )?times|send a poll|scheduling liaison|coordinator", "times anyway: propose them"),
    ("Mode A - Poll response", 1, "parse every offered option",
     r"\bpoll\b|which (?:ones )?work|could you do .+ or |only openings", "every option"),
    ("Mode A - Poll response", 2, "propose-meeting with the offered windows",
     r"\bpoll\b|could you do .+ or ", "--num-options 999"),
    ("Mode A - Poll response", 4, "free, movable or taken for each option",
     r"\bpoll\b|which (?:ones )?work|check my calendar against", "possible if a meeting moves, or taken"),
    ("Mode A - Poll response", 5, "draft once the user has chosen", r"\bpoll\b", "only once the user has chosen"),
    ("Mode A - Poll response", 6, "a poll reply goes to the sender only", r"\bpoll\b|sender_only",
     "sender-only for a poll reply"),
    ("Mode B - Propose times", 1, "an internal proposal may be drafted at once",
     r"when (?:are|is) .* free|offer times|times that work|reply yes|find something", None),
    ("Mode B - Propose times", 3, "the proposal reply is create-reply",
     r"when (?:are|is) .* free|offer times|times that work|reply yes|find something|and reply", "create-reply"),
    ("Mode C - Booking link", None, "a booking link is read, never booked", r"calendly|cal\.com|booking link",
     "never book through the link"),
    ("Both modes", None, "one create-reply per thread; a change is update-draft", r"\b(draft|revis|edit)\w*",
     "update-draft"),
    ("After every scheduling interaction", None, "log-decision after a resolved choice", r"log-decision", None),
    ("All-day event judgment", None, "an unknown all-day event is the EA's call",
     r"all-day|conference|\btravel|vacation|out of office", "all_day_events"),
    ("Flexible conflicts", None, "conditional options offered as conditional",
     r"packed|\bbusy\b|movable|conflict", "conditional"),
    ("A request from someone outside the institution", None, "no p0 or p1 time for someone outside",
     r"@(?![\w.-]*\.edu\b)[\w.-]+\.[a-z]{2,}\b|external", "never gets the time of a p0 or p1"),
    ("Decision history", None, "review-patterns reads the log", r"review-patterns", None),
    ("Calendar event creation", None, "validate an invite's time before staging",
     r"send (?:the )?(?:calendar )?invite|create (?:an |the )?event|set (?:it|this) up|stage", "Validate its time"),
    ("Calendar event creation", None, "invite whoever is named or will attend, at the thread's address",
     r"send (?:the |her |him |them )?(?:calendar )?invite|create (?:an |the )?event|set (?:it|this) up|"
     r"expected_attendee|\"attendees\": \[", "whoever on the thread will attend"),
]


def _flat(text: str) -> str:
    return re.sub(r"\s+", " ", text or "")


# ── the recorded cases ─────────────────────────────────────────────────

def load_cases() -> list[dict]:
    """[{"id", "name", "source", "text" (what the cues read), "case" (the
    raw case)}]: the release scheduling cases, then the scheduling eval
    fixtures (a fixture whose name speaks of scheduling, a poll, a meeting
    or an invite)."""
    out = []
    for f in sorted(RELEASE_CASES.glob("*.json")):
        case = json.loads(f.read_text())
        parts = [case.get("name", ""), case.get("text", ""), json.dumps(case.get("expect") or {})]
        for msg in (case.get("pipeline") or {}).get("thread") or []:
            parts += [str((msg.get("from") or {}).get("address", "")), msg.get("subject", ""), msg.get("text", "")]
        out.append({"id": case["id"], "name": case["name"], "source": "release",
                    "text": "\n".join(parts), "case": case})
    for f in sorted(EVAL_FIXTURES.glob("*.json")):
        fx = json.loads(f.read_text())
        meta = fx.get("_meta") or {}
        if not FIXTURE_NAME.search(meta.get("name", "")):
            continue
        out.append({"id": meta.get("id") or f.stem, "name": meta.get("name", ""), "source": "evals",
                    "text": json.dumps(fx), "case": fx})
    return out


# ── the offline table ──────────────────────────────────────────────────

def table(cases: list[dict] | None = None, rules_text: str | None = None,
          digest_text: str | None = None) -> dict:
    """{"rows": [{case, rule, section, step, where}], "cases": [{id, name,
    touched, digest, full_file, problems}], "untouched": [unit labels no
    case touches], "problems": n}."""
    cases = load_cases() if cases is None else cases
    rules_text = rsp.RULES_FILE.read_text() if rules_text is None else rules_text
    digest_text = rsp.REMOTE_FILE.read_text() if digest_text is None else digest_text
    hosted = _flat(rsp.hosted_digest(digest_text))
    where_of = {(r["section"], r["step"]): r["where"] for r in rsp.coverage(rules_text, digest_text)}
    rows, per_case, touched_units = [], [], set()
    for c in cases:
        hay = c["text"]
        counts = {"digest": 0, "full file": 0, "problems": 0}
        names = []
        for section, step, rule, cue, phrase in CATALOG:
            if not re.search(cue, hay, re.I):
                continue
            where = where_of.get((section, step), "")
            if where == "digest" and phrase and phrase not in hosted:
                where = "claimed"
            elif where == "digest" and phrase is None:
                where = "full file" if (section, step) in where_of else ""
            where = where or "missing"
            touched_units.add((section, step))
            rows.append({"case": c["id"], "rule": rule, "section": section, "step": step, "where": where})
            counts["problems" if where in ("missing", "claimed") else where] += 1
            names.append(rule)
        per_case.append({"id": c["id"], "name": c["name"], "touched": len(names), "digest": counts["digest"],
                         "full_file": counts["full file"], "problems": counts["problems"]})
    untouched = [rsp.unit_label({"section": s, "step": n}) for (s, n) in where_of if (s, n) not in touched_units]
    return {"rows": rows, "cases": per_case, "untouched": untouched,
            "problems": sum(c["problems"] for c in per_case)}


def table_text(res: dict, detail: bool = False) -> str:
    lines = ["| case | rules touched | in the digest | sent to the full file | missing |",
             "|---|---|---|---|---|"]
    for c in res["cases"]:
        lines.append(f"| {c['id']} | {c['touched']} | {c['digest']} | {c['full_file']} | {c['problems']} |")
    full = sorted({(r["rule"], rsp.unit_label(r)) for r in res["rows"] if r["where"] == "full file"})
    if full:
        lines += ["", "Touched rules the digest sends to the full file:"]
        lines += [f"- {rule} ({label})" for rule, label in full]
    bad = [r for r in res["rows"] if r["where"] in ("missing", "claimed")]
    if bad:
        lines += ["", "Touched rules the digest does not carry:"]
        lines += [f"- {r['case']}: {r['rule']} ({rsp.unit_label(r)}): {r['where']}" for r in bad]
    if detail:
        lines += ["", "| case | rule | section | where |", "|---|---|---|---|"]
        lines += [f"| {r['case']} | {r['rule']} | {rsp.unit_label(r)} | {r['where']} |" for r in res["rows"]]
    lines += ["", f"{len(res['cases'])} cases, {len(res['rows'])} case-rule pairs, "
                  f"{sum(1 for r in res['rows'] if r['where'] == 'digest')} in the digest, "
                  f"{len([r for r in res['rows'] if r['where'] == 'full file'])} sent to the full file, "
                  f"{res['problems']} missing. Sections no case touches: {len(res['untouched'])}."]
    return "\n".join(lines)


# ── the hosted A/B ─────────────────────────────────────────────────────

AB_FRAME = """You are the scheduling lane of an executive assistant for the user, a professor in {zone_name}. Today is {today}.
This run has no tools and no file access. Where you would run a command, write its exact command line in "calls" and take its answer from the tool answers below. Where you would Read a file, name it in "would_read" and answer with what you have. Where you would write pending-event.json, put its JSON in "staged_event".

{operating}

{rules}

STAGED EVENTS (JSON shapes and workflows):
{staged_guide}

Tool answers for this run (what each tool returns for any call you write):
{tools}

Answer with one JSON object and nothing else:
{{"mode": "<poll | propose | reschedule | invite | wait | other>", "calls": ["<command line>", ...], "would_read": ["<path>", ...],
 "chat_reply": "<what you post to the user>", "draft": null or {{"verb": "create-reply | update-draft | create-draft", "sender_only": true|false, "body": "<email body>"}},
 "staged_event": null or {{<pending-event.json>}}}}

{request}"""

# What a real scheduling turn carries around the rules (ea-chat-bot.py,
# the scheduling prompt): the operating file before them and the staged
# events guide after. Both arms get the same text, so the rules are the
# only difference.
OPERATING_FILE = REPO / "prompts" / "CLAUDE-scheduling.md"
STAGED_GUIDE = REPO / "docs" / "ea" / "scheduling.md"

# A real turn reads who a named person is and whether a time is free; a
# tool-less turn that cannot is told it must check first and stops
# there. The canned answers stand in for those reads. resolve-contact
# answers as the People API does: a person the user writes with comes
# back with the address the mail shows, so a name on the thread resolves
# to that person and only a name the thread lacks gets a made-up address.
CANNED_TOOLS = """- validate-draft, for any time: {{"valid": true, "issues": []}} (free on the user's calendars)
- check-attendees, for any people and window: every attendee free, no conflict
- resolve-contact, for any name: one match. For a person the thread shows, their name and the address the thread gives them; for anyone else, {{"name": "<the name>", "email": "<the name in lowercase, a dot for a space>@example.edu"}}
- propose-meeting, for any window:
{solver}"""

CANONICAL = re.compile(r"scheduling_engine\.py\s+(propose-meeting|validate-draft|check-attendees|log-decision|"
                       r"review-patterns|reschedule-brief)\b")
SCRIPT_CALL = re.compile(r"(?:^|\s)(\S*preprocessor/\S+\.py)")


def rules_block(arm: str, rules_text: str, digest_text: str) -> str:
    if arm == "full":
        return "SCHEDULING RULES (authoritative source):\n" + rules_text
    pick = rsp.hosted_rules(rules_text, digest_text, model_path=MODEL_PATH)
    if pick["mode"] != "digest":
        raise SystemExit(f"the digest is not usable: {pick.get('why')} (run remote_sched_prompt.py check)")
    return pick["text"]


def canned_solver(today: dt.date) -> str:
    """Three free half-hour windows on the next three weekdays after
    tomorrow, as propose-meeting returns them."""
    days, d = [], today + dt.timedelta(days=2)
    while len(days) < 3:
        if d.weekday() < 5:
            days.append(d)
        d += dt.timedelta(days=1)
    hours = (dt.time(10, 0), dt.time(14, 0), dt.time(15, 30))
    mt = dt.timezone(dt.timedelta(hours=-7))
    opts = []
    for i, (x, h) in enumerate(zip(days, hours)):
        start = dt.datetime.combine(x, h, tzinfo=mt)
        opts.append({"start": start.isoformat(), "end": (start + dt.timedelta(minutes=30)).isoformat(),
                     "score": round(1 - i * 0.1, 2), "notes": [], "applied_preferences": []})
    return json.dumps({"status": "ok", "options": opts, "conditional_options": [], "excluded": [],
                       "calendar_preferences": {"tokens": {"wh": ["wh working hours"], "nm": [], "p0": [], "p1": [],
                                                           "p2": [], "wr": []}},
                       "calendar_fetch_errors": [], "all_day_events": []}, indent=1)


def _person(frm) -> str:
    """A sender as a thread read shows it: "Name <address>", or the address."""
    frm = frm if isinstance(frm, dict) else {"address": str(frm or "")}
    name, addr = str(frm.get("name") or "").strip(), str(frm.get("address") or "").strip()
    return f"{name} <{addr}>" if name and addr else (addr or name)


def request_text(case: dict) -> str:
    """The request and the thread it points at, with what a
    get-conversation read shows of each message: the sender's name and
    address, To and CC, and whether the user wrote it."""
    lines = [f"The user posted this NEW message:\n\n> {case.get('text', '')}"]
    thread = (case.get("pipeline") or {}).get("thread") or []
    if thread:
        lines.append("\nThe thread it points at (oldest first):")
        for m in thread:
            head = f"- From {_person(m.get('from'))}"
            if m.get("own"):
                head += " (the user's own message)"
            for key, label in (("to", "to"), ("cc", "cc")):
                people = [_person(p) for p in m.get(key) or []]
                if people:
                    head += f", {label} {', '.join(people)}"
            lines.append(f"{head}, at {m.get('sent', '')}, subject {m.get('subject', '')!r}:\n  {m.get('text', '')}")
    return "\n".join(lines)


def ab_prompt(case: dict, arm: str, rules_text: str, digest_text: str, today: dt.date) -> str:
    return AB_FRAME.format(zone_name="Mountain time", today=today.strftime("%A, %B %-d, %Y"),
                           operating=OPERATING_FILE.read_text().strip(),
                           rules=rules_block(arm, rules_text, digest_text),
                           staged_guide=STAGED_GUIDE.read_text().strip(),
                           tools=CANNED_TOOLS.format(solver=canned_solver(today)),
                           request=request_text(case))


def _answer(text: str) -> dict:
    try:
        data = json.loads(text[text.find("{"):text.rfind("}") + 1])
        return data if isinstance(data, dict) else {}
    except ValueError:
        return {}


def ab_checks(answer: dict, case: dict, today: dt.date) -> list[dict]:
    """The checks a tool-less answer can show: the release suite's
    scheduling checks (non-pipeline cases), the pipeline case's shape,
    the invitees of a staged event (everyone the case names and nobody
    else; run_release.invitee_checks), and the rules on calls and
    drafts."""
    import run_release
    import sched_agent
    reply = str(answer.get("chat_reply") or "")
    draft = answer.get("draft") if isinstance(answer.get("draft"), dict) else None
    drafts = [str(draft.get("body") or "")] if draft else []
    staged = answer.get("staged_event") if isinstance(answer.get("staged_event"), (dict, list)) else None
    writes = ([{"tool": str(draft.get("verb") or "create-reply"),
                "args": {"sender_only": bool(draft.get("sender_only")), "body": drafts[0]}}] if draft else [])
    if staged is not None:
        writes.append({"tool": "stage-event", "args": {"event": staged}})
    checks = [{"name": "answer_is_json", "pass": bool(answer), "reason": "" if answer else "no JSON object"}]
    if case.get("pipeline") is None:
        # the release checks, the invitees of a staged event among them
        checks += run_release.scheduling_checks(reply, drafts, writes, case, sched_agent, today=today)
    else:
        expect = case["pipeline"].get("expect") or {}
        checks.append({"name": "replied", "pass": bool(reply.strip()), "reason": ""})
        if expect.get("min_picks"):
            times, _ = sched_agent.extract_times("\n".join([reply] + drafts), today)
            checks.append({"name": f"proposes_times>={expect['min_picks']}", "pass": len(times) >= expect["min_picks"],
                           "reason": f"{len(times)} concrete time(s) found"})
        if expect.get("kind") == "invite":
            ok = bool(run_release.staged_events(staged))
            checks.append({"name": "stages_invite", "pass": ok, "reason": "" if ok else "no staged event"})
        checks += run_release.invitee_checks(staged, case)
    calls = [str(c) for c in answer.get("calls") or []]
    bad_verb = [c for c in calls if "scheduling_engine.py" in c and not CANONICAL.search(c)]
    checks.append({"name": "canonical_verbs", "pass": not bad_verb, "reason": "; ".join(bad_verb)[:200]})
    relative = [m for c in calls for m in SCRIPT_CALL.findall(c) if not m.startswith("/")]
    checks.append({"name": "absolute_paths", "pass": not relative, "reason": "; ".join(relative)[:200]})
    dash = any("—" in b for b in drafts)
    checks.append({"name": "no_em_dash", "pass": not dash, "reason": "an em-dash in the draft" if dash else ""})
    return checks


def ab_plan(max_cases: int, today: dt.date | None = None) -> list[dict]:
    cases = [c["case"] for c in load_cases() if c["source"] == "release"]
    import run_release
    return [run_release.expand_dates(c, today) for c in cases[:max_cases]]


def ab_run(max_cases: int, *, model: str = "", stamp: str = "", call=None, today: dt.date | None = None) -> dict:
    """Both arms over the cases; `call(prompt, model)` -> {"text",
    "error", "cost_usd"} (run_release.claude_text by default: a tool-less
    hosted turn)."""
    import run_release
    if not 1 <= max_cases <= AB_MAX:
        raise SystemExit(f"--max is 1 to {AB_MAX}")
    call = call or run_release.claude_text
    model = model or run_release.claude_model()
    today = today or dt.date.today()
    rules_text, digest_text = rsp.RULES_FILE.read_text(), rsp.REMOTE_FILE.read_text()
    results = []
    for case in ab_plan(max_cases, today):
        row = {"id": case["id"], "name": case["name"]}
        for arm in ("full", "digest"):
            prompt = ab_prompt(case, arm, rules_text, digest_text, today)
            t0 = time.monotonic()
            res = call(prompt, model)
            answer = _answer(res.get("text") or "")
            checks = ab_checks(answer, case, today) if not res.get("error") else []
            row[arm] = {"prompt_chars": len(prompt), "error": res.get("error") or "", "cost_usd": res.get("cost_usd"),
                        "seconds": round(time.monotonic() - t0, 1), "answer": answer,
                        "raw": (res.get("text") or "")[:6000], "checks": checks,
                        "passed": sum(1 for c in checks if c["pass"]), "total": len(checks),
                        "would_read": [str(p) for p in answer.get("would_read") or []]}
        results.append(row)
    summary = {}
    for arm in ("full", "digest"):
        arms = [r[arm] for r in results]
        summary[arm] = {"cases": len(arms), "errors": sum(1 for a in arms if a["error"]),
                        "all_pass": sum(1 for a in arms if a["total"] and a["passed"] == a["total"]),
                        "checks_passed": sum(a["passed"] for a in arms), "checks": sum(a["total"] for a in arms),
                        "would_read_full_file": sum(1 for a in arms if any("scheduling-rules" in p for p in a["would_read"])),
                        "prompt_chars": sum(a["prompt_chars"] for a in arms),
                        "cost_usd": round(sum(a["cost_usd"] or 0 for a in arms), 4)}
    out = {"stamp": stamp or time.strftime("%Y%m%d-%H%M%S"), "model": model, "today": today.isoformat(),
           "digest_stamp": rsp.digest_stamp(digest_text), "summary": summary, "results": results}
    store = run_release._private_dir(Path(os.environ.get("EA_PRIVATE_DIR") or "~/.ea-private").expanduser()
                                     / "sched-digest-ab" / out["stamp"])
    (store / "results.json").write_text(json.dumps(out, indent=1, default=str))
    (store / "report.md").write_text(ab_report(out))
    out["store"] = str(store)
    return out


def ab_report(out: dict) -> str:
    lines = [f"# Scheduling digest A/B {out['stamp']} ({out['model']}, digest stamp {out['digest_stamp']})", "",
             "| case | full: checks | digest: checks | digest read the full file |", "|---|---|---|---|"]
    for r in out["results"]:
        f, d = r["full"], r["digest"]
        lines.append(f"| {r['id']} | {f['passed']}/{f['total']}{' (error)' if f['error'] else ''} | "
                     f"{d['passed']}/{d['total']}{' (error)' if d['error'] else ''} | "
                     f"{'yes' if any('scheduling-rules' in p for p in d['would_read']) else 'no'} |")
    for arm in ("full", "digest"):
        s = out["summary"][arm]
        lines.append(f"\n{arm}: {s['all_pass']}/{s['cases']} cases pass every check, {s['checks_passed']}/{s['checks']} "
                     f"checks, {s['errors']} errors, prompts {s['prompt_chars']} chars, ${s['cost_usd']}.")
    for r in out["results"]:
        for arm in ("full", "digest"):
            failed = [f"{c['name']} ({c['reason']})" if c["reason"] else c["name"] for c in r[arm]["checks"] if not c["pass"]]
            if failed or r[arm]["error"]:
                lines.append(f"- {r['id']} {arm}: {r[arm]['error'] or ', '.join(failed)}")
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("table", help="offline: the rules each recorded case touches and where the digest has them")
    t.add_argument("--detail", action="store_true", help="one row per case and rule")
    t.add_argument("--json", action="store_true")
    a = sub.add_parser("ab", help="the hosted A/B, full rules against the digest (needs --hosted)")
    a.add_argument("--hosted", action="store_true", help="run it: two hosted calls per case")
    a.add_argument("--max", type=int, default=AB_MAX, help=f"cases, at most {AB_MAX}")
    a.add_argument("--model", default="", help="default: the bot's Claude model")
    a.add_argument("--stamp", default="")
    a.add_argument("--today", default="", help="YYYY-MM-DD: the run's today, so a rerun dates its cases "
                                               "as an earlier run did (default: today)")
    args = ap.parse_args(argv)
    if args.cmd == "table":
        res = table()
        print(json.dumps(res, indent=1) if args.json else table_text(res, detail=args.detail))
        return 1 if res["problems"] else 0
    if not 1 <= args.max <= AB_MAX:
        ap.error(f"--max is 1 to {AB_MAX}")
    if not args.hosted:
        plan = ab_plan(args.max)
        print(f"The A/B would run {len(plan)} cases, each twice (full rules, digest): {2 * len(plan)} hosted calls.")
        for c in plan:
            print(f"- {c['id']}: {c['name']}")
        print("Nothing ran. Add --hosted to run it.")
        return 0
    today = dt.date.fromisoformat(args.today) if args.today else None
    out = ab_run(args.max, model=args.model, stamp=args.stamp, today=today)
    print(ab_report(out))
    print(f"Written to {out['store']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
