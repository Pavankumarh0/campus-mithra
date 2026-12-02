"""Task plans: "how do I get a hostel room?" -> numbered steps, where to go and
what to bring, from the knowledge base and the college's rules.

OpenAI writes the plan (OPENAI_API_KEY in .env); without a key, plans are off
and the kiosk answers as before. Plans and answers travel inside their link
(share_link): the website's /plan page decodes them, so nothing is stored.
"""
import base64
import json
import logging
import os
import re
import zlib

import httpx

log = logging.getLogger("planner")

SITE = lambda: os.getenv("PUBLIC_SITE_URL", "https://campus-mithra.vercel.app").rstrip("/")
# The kiosk QR holds this much (version 14, low error correction): firmware drawQr.
MAX_LINK = 458

_TASK = re.compile(
    r"\b(how (?:do|can|should|to) (?:i|we|one)|how to|steps?|process|procedure|plan|what should i do|"
    r"what do i (?:need|do)|i (?:want|need|have) to|i'?d like to|help me|guide me|apply for|"
    r"get (?:a|an|my) |first day|join(?:ing)?|register|enrol)\b", re.I)
_DIRECTIONS = re.compile(r"\b(?:way|route|directions?|reach|go) to\b|\bwhere is\b|\bhow (?:do|can) i (?:get|go) to\b", re.I)

PROMPT = """You plan campus visits for parents and students at Bapuji Institute of Engineering and Technology (BIET), Davanagere.
The visitor says what they want to get done (one task or several: admission, fees, hostel, meeting an HOD, placements...).
Make ONE journey that completes all of them:
- Put steps in the order they must happen (for example document verification before fee payment).
- One step per thing to do; steps at the same place come one after another, so no place is visited twice.
- Otherwise order stops to avoid walking back and forth, starting from the Front Gate.
- For each stop say exactly which documents or items to carry.
Use ONLY the facts in CONTEXT, including the college's rules. Never invent fees, dates, room numbers, phone numbers or rules.
When CONTEXT does not say where to go or what is needed, write "Ask at the Administration Block" instead of guessing.
Places on campus you may name: {places}.
If nothing asked is about BIET, or CONTEXT gives nothing useful, return {{"steps": []}}.

Return JSON only:
{{"title": "<the visit, under 8 words>",
  "summary": "<two short spoken sentences: how many stops, and the first one>",
  "steps": [{{"do": "<what to do there, under 14 words>", "where": "<one place>", "bring": "<documents or items, or empty>"}}],
  "rules": ["<a college rule that applies, under 14 words>"],
  "contact": "<one office, phone or email from CONTEXT, or empty>"}}
At most 8 steps and 3 rules.

CONTEXT:
{context}

VISITOR WANTS: {question}"""

PLACES = ("Front Gate, Back Gate, Administration Block, Central Library, SS Mallikarjun Cultural Centre (auditorium), "
          "Canteen, Department of Computer Science, CSE (Data Science) department, Textile Technology Department, "
          "Cricket Ground, Football Ground, Tennis Court, boys hostel, Amrutha ladies hostel")


def enabled() -> bool:
    return bool(os.getenv("OPENAI_API_KEY", "").strip())


def is_task(question: str) -> bool:
    return bool(_TASK.search(question)) and not _DIRECTIONS.search(question)


def _clip(text, n):
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    return text if len(text) <= n else text[: n - 1].rsplit(" ", 1)[0] + "…"


async def make_plan(question: str, hits: list[dict]) -> dict | None:
    """The plan, or None when there is no key, no useful context, or OpenAI fails."""
    if not enabled():
        return None
    context = "\n\n".join(f"[{h['source']}] {h['title']}\n{h['text']}" for h in hits)[:14000]
    body = {"model": os.getenv("OPENAI_MODEL", "gpt-4.1-mini"), "temperature": 0.2,
            "response_format": {"type": "json_object"},
            "messages": [{"role": "user", "content": PROMPT.format(places=PLACES, context=context, question=question)}]}
    try:
        async with httpx.AsyncClient(timeout=float(os.getenv("OPENAI_TIMEOUT", "25"))) as c:
            r = await c.post("https://api.openai.com/v1/chat/completions", json=body,
                             headers={"Authorization": f"Bearer {os.environ['OPENAI_API_KEY'].strip()}"})
        if r.status_code != 200:
            log.warning("OpenAI planner: HTTP %s %s", r.status_code, r.text[:200])
            return None
        raw = json.loads(r.json()["choices"][0]["message"]["content"])
    except Exception as e:
        log.warning("OpenAI planner failed: %s", e)
        return None
    steps = [{"do": _clip(s.get("do"), 110), "where": _clip(s.get("where"), 60), "bring": _clip(s.get("bring"), 90)}
             for s in raw.get("steps", [])[:8] if isinstance(s, dict) and s.get("do")]
    if not steps:
        return None
    return {"title": _clip(raw.get("title") or question, 60), "summary": _clip(raw.get("summary"), 240), "steps": steps,
            "rules": [_clip(x, 110) for x in raw.get("rules", [])[:3] if x], "contact": _clip(raw.get("contact"), 90)}


def spoken(plan: dict) -> str:
    """What the kiosk says and shows: the summary and the numbered steps."""
    lines = [plan["summary"]] + [f"{i}. {s['do']}" + (f" ({s['where']})" if s["where"] else "")
                                 for i, s in enumerate(plan["steps"], 1)]
    return " ".join(lines) + " Scan the QR code to take this plan on your phone."


def _encode(obj: dict) -> str:
    z = zlib.compressobj(9, zlib.DEFLATED, -15)          # raw deflate: DecompressionStream("deflate-raw")
    data = z.compress(json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode()) + z.flush()
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


_saved: dict[str, str] = {}      # data -> short link, so a repeated plan is saved once


def _save(data: str) -> str | None:
    """https://<site>/plan?s=<id> for the whole plan, saved through the kiosk API
    (apps/campus_web/src/app/api/kiosk/v1/share). None when it cannot be saved."""
    if data in _saved:
        return _saved[data]
    key = os.getenv("CAMPUS_KIOSK_KEY", "").strip()
    if not key:
        return None
    try:
        r = httpx.post(f"{SITE()}/api/kiosk/v1/share", json={"data": data}, timeout=6.0,
                       headers={"Authorization": f"Bearer {key}"})
        if r.status_code != 201:
            log.warning("saving the plan for its QR: HTTP %s %s", r.status_code, r.text[:160])
            return None
        link = f"{SITE()}{r.json()['path']}"
    except Exception as e:
        log.warning("saving the plan for its QR failed: %s", e)
        return None
    if len(_saved) > 200:
        _saved.clear()
    _saved[data] = link
    return link


def share_link(kind: str, title: str, text: str = "", plan: dict | None = None, sources=()) -> str:
    """https://<site>/plan#<data> that fits the kiosk QR, shortening the text until it does.
    kind: "p" plan, "a" answer."""
    base = f"{SITE()}/plan#"
    obj = {"v": 1, "k": kind, "t": title}
    if plan:
        obj.update(s=plan["summary"], st=[[x["do"], x["where"], x["bring"]] for x in plan["steps"]],
                   r=plan["rules"], c=plan["contact"])
    else:
        obj.update(a=text, src=list(sources)[:2])
    # A plan, or anything too long for the QR, is saved on the website whole:
    # the QR then holds only /plan?s=<id> (small, quick to scan). Without the
    # website, the link carries the plan itself, shortened to fit.
    full = _encode(obj)
    if plan or len(base) + len(full) > MAX_LINK:
        saved = _save(full)
        if saved:
            return saved
    for _ in range(40):
        link = base + _encode(obj)
        if len(link) <= MAX_LINK:
            return link
        # trim the least important part first
        if obj.get("r"):
            obj["r"] = obj["r"][:-1]
        elif obj.get("src"):
            obj["src"] = []
        elif obj.get("st") and any(s[2] for s in obj["st"]):
            for s in obj["st"]:
                s[2] = ""
        elif obj.get("st") and len(obj["st"]) > 3:
            obj["st"] = obj["st"][:-1]
        elif obj.get("s") and len(obj["s"]) > 60:
            obj["s"] = _clip(obj["s"], int(len(obj["s"]) * 0.7))
        elif obj.get("a") and len(obj["a"]) > 60:
            obj["a"] = _clip(obj["a"], int(len(obj["a"]) * 0.8))
        elif obj.get("st"):
            obj["st"] = [[_clip(s[0], 50), _clip(s[1], 24), ""] for s in obj["st"]]
        else:
            obj["t"] = _clip(obj["t"], 30)
    return base + _encode({"v": 1, "k": kind, "t": _clip(title, 40)})
