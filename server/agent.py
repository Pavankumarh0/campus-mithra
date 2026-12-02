"""AI Planner: Mithra as an agent that carries out a visit, not a Q&A box.

A visitor says everything they want to get done ("I want to meet the
principal, check admission details and visit the CSE department"). Each turn:

  1. understand   - the whole request, against what is already planned
  2. break down   - into separate tasks, kept for the session
  3. check        - the college information for every task (the knowledge base)
  4. sequence     - one journey: what to do at each stop, in order
  5. personalise  - what to bring and who to ask, for these tasks
  6. hand over    - a QR code with the journey, to continue on the phone

The session remembers the tasks and the journey, so follow-ups work ("add the
library", "drop the hostel", "do CSE first", "what should I bring?"), and it
asks before anything sensitive: money, personal records, acting on someone's
behalf, throwing the plan away or ending the session.

Nothing is stored beyond the session (in memory, a few minutes); the journey
travels inside its QR link (planner.share_link).
"""
import asyncio
import json
import logging
import os
import re
import time

import httpx

import llm
import planner

log = logging.getLogger("agent")

SESSION_TTL = 15 * 60          # a visitor who walked away; the next one starts fresh
MAX_TASKS = 6
SESSIONS: dict[str, dict] = {}

# Sensitive: money, someone's personal records, or acting on someone's behalf.
# Decided here, not by the model, so "meet the principal" is never held up.
SENSITIVE = re.compile(
    r"\b(pay(?:ing|ment)?|fees? payment|refund|deposit|money|cash|upi|card|"
    r"marks|marks ?card|attendance|results? of|records?|personal|phone numbers?|address of|"
    r"book(?:ing)? (?:an? )?(?:appointment|meeting|slot|room)|appointment|reserve|"
    r"inform|notify|call|message|send (?:a )?(?:mail|email|message)|tell (?:the )?\w+ that)\b", re.I)
# Questions the journey itself answers; other questions get the usual checked answer.
PLAN_Q = re.compile(r"\b(bring|carry|first|next|last|stop|step|repeat|again|plan|journey|order|how many|"
                    r"where (?:do|should) i (?:go|start)|start(?:ing)? (?:point|from)|my tasks?|list)\b", re.I)

YES = re.compile(r"^\W*(yes|yeah|yep|yup|ok(?:ay)?|sure|confirm(?:ed)?|go ahead|do it|please do|correct|right|"
                 r"fine|alright|of course|haan?|houdu|hoon)\b", re.I)
NO = re.compile(r"^\W*(no|nope|nah|don'?t|do not|cancel|never ?mind|not now|wait|keep it|"
                r"nahi|illa|beda)\b", re.I)

INTERPRET = """You are the planning brain of Campus Mithra, the voice kiosk of BIET (Bapuji Institute of Engineering and Technology), Davanagere.
A visitor (a parent, student or guest) speaks to you; the text comes from speech recognition and may have small errors.
You keep the list of TASKS the visitor wants to get done on campus during this visit.

CURRENT TASKS:
{tasks}

CURRENT JOURNEY:
{journey}

RECENT CONVERSATION:
{history}

VISITOR NOW SAYS: "{text}"

Return JSON only:
{{"intent": "plan" | "add" | "remove" | "change" | "question" | "reset" | "finish" | "other",
  "tasks": [{{"task": "<what to get done, imperative, under 9 words, e.g. Meet the principal>"}}],
  "reply": "<only for question or other: at most 2 short spoken sentences, else empty>",
  "clarify": "<only if the request is too vague to plan: one short question back, else empty>"}}

intent:
- plan: they list things to do and nothing is planned yet, or they give a completely new list
- add: more tasks on top of the current ones
- remove: drop some of the current tasks
- change: modify a task, swap one for another, or change the order ("do CSE first")
- question: a question about the journey or a step ("where is the first stop", "what should I bring", "repeat")
- reset: throw the plan away and start again
- finish: they are done, leaving, or say goodbye
- other: greetings, thanks, or anything unclear
"tasks" is ALWAYS the complete list after this request (for question/finish/other: the current list unchanged).
Keep unchanged tasks word for word. Split combined requests into separate tasks. Never add tasks the visitor did not ask for.
Keep the visitor's order unless they ask to change it. At most {max_tasks} tasks.
Tasks are things the visitor does in person (meeting someone, visiting a place, asking about something): write them as such.
For "question", answer in "reply" ONLY from the CURRENT JOURNEY; if it does not have the answer, leave "reply" empty."""

JOURNEY = """You plan one campus visit at Bapuji Institute of Engineering and Technology (BIET), Davanagere, for a visitor at the kiosk near the Front Gate.
The visitor's TASKS:
{tasks}

Make ONE journey that completes every task:
- Put steps in the order they must happen (for example document verification before fee payment); otherwise keep the visitor's order unless walking back and forth would be needed.
- One step per task (a task with two parts may be two steps), so the visitor sees every task.
- Steps at the same place come one after another, so no place is visited twice.
- Say exactly what to do in each step and what to carry.
Use ONLY the facts in CONTEXT, including the college's rules. Never invent fees, dates, timings, room numbers, phone numbers or names.
A task that names a department or place from the list below happens at that place (for example "visit the CSE department" -> "Department of Computer Science").
When CONTEXT does not say where to go, use "Administration Block" and say to ask at the office.
The kiosk cannot pay, book or contact anyone: for such tasks only say where and how the visitor does it in person.
Places on campus you may name: {places}.

Return JSON only:
{{"title": "<the visit, under 7 words>",
  "summary": "<one short spoken sentence: how many stops and the first one>",
  "steps": [{{"do": "<what to do there, under 14 words>", "where": "<one place>", "bring": "<documents or items, or empty>", "tasks": [<task numbers>]}}],
  "rules": ["<a college rule that applies, under 14 words>"],
  "contact": "<one office, phone or email from CONTEXT, or empty>"}}
At most 8 steps and 2 rules. Every task number must appear in some step.

CONTEXT:
{context}"""


# --- the session ------------------------------------------------------------------

def _session(sid: str) -> dict:
    now = time.time()
    for k in [k for k, s in SESSIONS.items() if now - s["seen"] > SESSION_TTL]:
        del SESSIONS[k]
    s = SESSIONS.get(sid)
    if s is None:
        s = SESSIONS[sid] = {"tasks": [], "plan": None, "link": "", "pending": None, "history": [], "sources": []}
    s["seen"] = now
    return s


def reset(sid: str) -> None:
    SESSIONS.pop(sid, None)


def snapshot(sid: str) -> dict:
    s = SESSIONS.get(sid)
    return {"tasks": [t["task"] for t in s["tasks"]], "plan": s["plan"]} if s else {"tasks": [], "plan": None}


# --- language model -----------------------------------------------------------------

def _json_from(text: str) -> dict:
    m = re.search(r"\{.*\}", text or "", re.S)
    return json.loads(m.group(0)) if m else {}


async def _ask_json(prompt: str) -> dict:
    """OpenAI (JSON mode) when there is a key, else the server's own model."""
    key = os.getenv("OPENAI_API_KEY", "").strip()
    if key:
        body = {"model": os.getenv("OPENAI_MODEL", "gpt-4.1-mini"), "temperature": 0.1,
                "response_format": {"type": "json_object"},
                "messages": [{"role": "user", "content": prompt}]}
        try:
            async with httpx.AsyncClient(timeout=float(os.getenv("OPENAI_TIMEOUT", "25"))) as c:
                r = await c.post("https://api.openai.com/v1/chat/completions", json=body,
                                 headers={"Authorization": f"Bearer {key}"})
            if r.status_code == 200:
                return _json_from(r.json()["choices"][0]["message"]["content"])
            log.warning("OpenAI agent: HTTP %s %s", r.status_code, r.text[:160])
        except Exception as e:
            log.warning("OpenAI agent failed: %s", e)
    try:
        return _json_from(await llm.generate(prompt))
    except Exception as e:
        log.warning("agent model failed: %s", e)
        return {}


# --- helpers ------------------------------------------------------------------------

def _norm(t: str) -> str:
    return re.sub(r"[^a-z0-9 ]", "", t.lower()).strip()


def _clip(text, n):
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    return text if len(text) <= n else text[: n - 1].rsplit(" ", 1)[0] + "..."


def _split_tasks(text: str) -> list[dict]:
    """No model available: "A, B and then C" -> three tasks."""
    text = re.sub(r"^\s*(?:i\s+(?:want|need|would like|have)\s+to|i'?d like to|please|can you help me)\s+", "", text, flags=re.I)
    parts = re.split(r",|;|\band then\b|\bthen\b|\band also\b|\balso\b|\band\b", text, flags=re.I)
    return [{"task": _clip(p.strip(" .").capitalize(), 60), "sensitive": bool(SENSITIVE.search(p))}
            for p in parts if len(p.strip()) > 3][:MAX_TASKS]


def _listing(tasks: list[dict]) -> str:
    return "; ".join(f"{i}. {t['task']}" for i, t in enumerate(tasks, 1))


def _journey_text(plan: dict | None) -> str:
    if not plan:
        return "(none yet)"
    return "\n".join(f"Stop {i}: {s['do']} at {s['where']}" + (f"; bring {s['bring']}" if s["bring"] else "")
                     for i, s in enumerate(plan["steps"], 1))


def _remember(s: dict, visitor: str, mithra: str) -> None:
    s["history"] = (s["history"] + [f"Visitor: {visitor}", f"Mithra: {mithra}"])[-8:]


def _result(s: dict, reply: str, *, stage: str, awaiting: str = "", qr_auto: bool = False, sources=()) -> dict:
    out = {"reply": _clip(reply, 560), "stage": stage, "awaiting": awaiting,
           "tasks": [t["task"] for t in s["tasks"]], "plan": s["plan"],
           "sources": list(sources) or s["sources"]}
    if s["link"]:
        out.update(qr_url=s["link"], qr_label=f"Your plan: {s['plan']['title']}" if s["plan"] else "Your plan",
                   qr_auto=qr_auto)
    return out


# --- the planning steps ---------------------------------------------------------------

async def _check_and_plan(s: dict, retriever) -> tuple[dict | None, list[str]]:
    """Step 3 to 6: the college information for every task, then one journey and its link."""
    hits, seen, best = [], set(), []
    for t in s["tasks"]:
        found, _ = await asyncio.to_thread(retriever.search, t["task"], 4)
        if found and found[0]["source"] not in best:
            best.append(found[0]["source"])        # the file that answers this task best
        for h in found:
            key = (h["source"], h["title"])
            if key not in seen:
                seen.add(key)
                hits.append(h)
    context = "\n\n".join(f"[{h['source']}] {h['title']}\n{h['text']}" for h in hits)[:16000]
    numbered = "\n".join(f"{i}. {t['task']}" for i, t in enumerate(s["tasks"], 1))
    raw = await _ask_json(JOURNEY.format(tasks=numbered, places=planner.PLACES, context=context))
    steps = [{"do": _clip(x.get("do"), 110), "where": _clip(x.get("where"), 60), "bring": _clip(x.get("bring"), 90)}
             for x in (raw.get("steps") or [])[:8] if isinstance(x, dict) and x.get("do")]
    # The kiosk is at the Front Gate: "report at the kiosk" is not a stop. Then
    # one stop per place: the model sometimes lists the same building twice.
    tasks_text = " ".join(t["task"].lower() for t in s["tasks"])
    steps = [x for x in steps if not (_norm(x["where"]) in ("front gate", "kiosk") and "gate" not in tasks_text)]
    # Every task stays its own step (the phone shows each one, ticked off one by
    # one); steps at the same place are put together, so each place is one stop.
    order: list[str] = []
    for x in steps:
        if _norm(x["where"]) not in order:
            order.append(_norm(x["where"]))
    steps = sorted(steps, key=lambda x: order.index(_norm(x["where"])))
    if not steps:
        return None, []
    n_stops, n_steps = len(order), len(steps)
    summary = (f"{n_steps} step{'s' if n_steps != 1 else ''} at {n_stops} stop{'s' if n_stops != 1 else ''}, "
               f"starting at {steps[0]['where'] or 'the Administration Block'}.")
    plan = {"title": _clip(raw.get("title") or "Your campus visit", 50), "summary": summary,
            "steps": steps, "rules": [_clip(x, 110) for x in (raw.get("rules") or [])[:2] if x],
            "contact": _clip(raw.get("contact"), 90)}
    return plan, best[:3]                            # the files the journey was checked against


async def _replan(s: dict, retriever, lead: str, first: bool = False) -> dict:
    plan, sources = await _check_and_plan(s, retriever)
    if plan is None:
        s["plan"], s["link"] = None, ""
        reply = (f"{lead} I couldn't find college information to plan that. "
                 "Please ask at the Administration Block, or tell me differently.")
        return _result(s, reply, stage="unplanned")
    s["plan"], s["sources"] = plan, sources
    s["link"] = planner.share_link("p", plan["title"], plan=plan)
    groups: list[dict] = []                         # one per stop, as the phone shows them
    for st in plan["steps"]:
        if groups and _norm(groups[-1]["where"]) == _norm(st["where"]):
            groups[-1]["do"].append(st["do"].rstrip("."))
        else:
            groups.append({"where": st["where"], "do": [st["do"].rstrip(".")]})
    stops = " ".join(f"{i}. {g['where']}: {'; '.join(g['do'])}." for i, g in enumerate(groups, 1))
    n = len(groups)
    checked = "I checked the college information and planned" if first else "New plan:"
    reply = (f"{lead} {checked} {n} stop{'s' if n != 1 else ''}. {stops} Scan the QR code to continue on your phone."
             + (" You can add, remove or change anything." if first else ""))
    return _result(s, reply, stage="planned", qr_auto=True, sources=sources)


def _confirm_text(kind: str, s: dict, tasks: list[dict]) -> str:
    if kind == "reset":
        return f"You have {len(s['tasks'])} tasks planned. Shall I clear them and start over? Say yes or no."
    if kind == "finish":
        return "Shall I end your planning session? I'll forget your tasks here; your plan stays on your phone if you scanned it. Yes or no?"
    new = [t["task"] for t in tasks if t.get("sensitive") and _norm(t["task"]) not in {_norm(x["task"]) for x in s["tasks"]}]
    what = " and ".join(new) or "This"
    words = " ".join(new).lower()
    if re.search(r"pay|fee|refund|deposit|money|cash|upi|card", words):
        why = "involves money"
    elif re.search(r"marks|attendance|result|record|personal|phone|address", words):
        why = "involves personal records"
    else:
        why = "means acting on someone's behalf"
    return (f"{what} {why}. I can't do that myself, but I can show you where and how to do it in person. "
            "Shall I add it to your journey? Yes or no?")


async def _apply(s: dict, kind: str, tasks: list[dict], retriever) -> dict:
    """Carry out an action the visitor asked for (and confirmed, if it needed it)."""
    if kind == "reset":
        s.update(tasks=[], plan=None, link="", sources=[])
        return _result(s, "Done, I cleared your plan. Tell me everything you want to do today.", stage="empty")
    if kind == "finish":
        s.update(tasks=[], plan=None, link="", sources=[], history=[])
        return _result(s, "Thank you for visiting BIET! Have a wonderful day.", stage="ended")
    old = {_norm(t["task"]) for t in s["tasks"]}
    new = {_norm(t["task"]) for t in tasks}
    added = [t["task"] for t in tasks if _norm(t["task"]) not in old]
    removed = [t["task"] for t in s["tasks"] if _norm(t["task"]) not in new]
    first = not s["tasks"]
    s["tasks"] = tasks[:MAX_TASKS]
    if not s["tasks"]:
        s.update(plan=None, link="")
        return _result(s, "Your task list is empty now. Tell me what you'd like to do.", stage="empty")
    n = len(s["tasks"])
    if first or kind == "plan":
        lead = f"Got it, {n} task{'s' if n != 1 else ''}: {_listing(s['tasks'])}."
        return await _replan(s, retriever, lead, first=True)
    bits = []
    if added:
        bits.append("added " + " and ".join(a[:1].lower() + a[1:] for a in added))
    if removed:
        bits.append("removed " + " and ".join(r[:1].lower() + r[1:] for r in removed))
    lead = "Okay, I " + ", and ".join(bits) + "." if bits else "Okay, I changed it."
    return await _replan(s, retriever, lead)


# --- one turn --------------------------------------------------------------------------

async def turn(sid: str, text: str, retriever, answer_question) -> dict:
    """The visitor's words (English) -> what Mithra says and does next."""
    s = _session(sid)
    text = (text or "").strip()

    # A question Mithra asked: yes carries it out, no leaves everything as it was.
    if s["pending"]:
        pending, s["pending"] = s["pending"], None
        if YES.match(text):
            out = await _apply(s, pending["kind"], pending["tasks"], retriever)
            _remember(s, text, out["reply"])
            return out
        if NO.match(text) and len(text.split()) <= 4:
            out = _result(s, "Okay, I left your plan as it was." if s["tasks"] else "Okay. Tell me what you'd like to do.",
                          stage="planned" if s["plan"] else "empty")
            _remember(s, text, out["reply"])
            return out
        # anything else: a new instruction, handled below

    raw = await _ask_json(INTERPRET.format(tasks=_listing(s["tasks"]) or "(none yet)", journey=_journey_text(s["plan"]),
                                           history="\n".join(s["history"][-6:]) or "(start of the visit)",
                                           text=text.replace('"', "'"), max_tasks=MAX_TASKS))
    intent = str(raw.get("intent") or "").lower()
    tasks = [{"task": _clip(t.get("task"), 70), "sensitive": bool(SENSITIVE.search(str(t.get("task"))))}
             for t in (raw.get("tasks") or []) if isinstance(t, dict) and str(t.get("task") or "").strip()][:MAX_TASKS]
    if not raw:                                                   # no model: split the sentence ourselves
        intent = "add" if s["tasks"] else "plan"
        tasks = s["tasks"] + _split_tasks(text) if s["tasks"] else _split_tasks(text)
    log.info("agent %s: %s -> %s %s", sid, text, intent, [t["task"] for t in tasks])

    if raw.get("clarify") and intent in ("plan", "add", "change", "other") and not tasks:
        out = _result(s, raw["clarify"], stage="asking")
    elif intent == "reset":
        if s["tasks"]:
            s["pending"] = {"kind": "reset", "tasks": []}
            out = _result(s, _confirm_text("reset", s, []), stage="confirm", awaiting="reset")
        else:
            out = _result(s, "There's nothing planned yet. Tell me everything you want to do today.", stage="empty")
    elif intent == "finish":
        if s["tasks"]:
            s["pending"] = {"kind": "finish", "tasks": []}
            out = _result(s, _confirm_text("finish", s, []), stage="confirm", awaiting="finish")
        else:
            out = await _apply(s, "finish", [], retriever)
    elif intent in ("plan", "add", "remove", "change") and tasks:
        known = {_norm(t["task"]) for t in s["tasks"]}
        if any(t["sensitive"] and _norm(t["task"]) not in known for t in tasks):
            s["pending"] = {"kind": intent, "tasks": tasks}
            out = _result(s, _confirm_text("sensitive", s, tasks), stage="confirm", awaiting="sensitive")
        else:
            out = await _apply(s, intent, tasks, retriever)
    elif intent == "question" and raw.get("reply") and s["plan"] and PLAN_Q.search(text):
        out = _result(s, raw["reply"], stage="planned")              # answered from the journey
    else:
        # a question about the college itself, or small talk: the usual checked answer
        stage = "planned" if s["plan"] else "empty"
        r = await answer_question(text, f"agent-{sid}")
        if r.get("plan") and r.get("qr_url"):
            # "Give me the plan for CSE admissions": the answer IS a plan - it becomes
            # this visitor's plan, QR and all (it was spoken without its QR before).
            s["plan"], s["link"] = r["plan"], r["qr_url"]
            s["tasks"] = s["tasks"] or [{"task": _clip(st["do"], 70), "sensitive": False} for st in r["plan"]["steps"]]
            out = _result(s, r["answer"], stage="planned", qr_auto=True, sources=r.get("sources") or [])
        elif r.get("in_scope"):
            out = _result(s, r["answer"], stage=stage, sources=r.get("sources") or [])
        elif intent in ("plan", "add", "change"):
            out = _result(s, raw.get("clarify") or "Tell me what you'd like to get done, for example meet the principal "
                          "or visit a department, and I'll plan it.", stage="asking")
        else:
            out = _result(s, r["answer"] + " You can also tell me everything you want to do on campus, and I'll plan it.",
                          stage=stage)
    _remember(s, text, out["reply"])
    return out
