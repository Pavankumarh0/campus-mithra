"""Student feedback next to the official knowledge base.

Students report issues on the website or app (Student voice): poor placements,
broken labs, hostel or management problems. The website keeps who wrote each
one for administrators only; the kiosk gets just the words, from
/api/kiosk/v1/feedback (the kiosk's device key), and only feedback an
administrator has not hidden.

When a question touches a topic students have reported on ("how are the
placements?"), the reports are added to the answer's context as their own
section, [student_feedback], and the answer gives the college's official
information first and then, separately, what students have reported
(llm.PROMPT rule 9). They never become official facts.
"""
import logging
import os
import re
import threading
import time
from datetime import datetime

import httpx

log = logging.getLogger("feedback")

SOURCE = "student_feedback"
REFRESH_S = 120
MAX_ITEMS = 5

SITE = lambda: os.getenv("PUBLIC_SITE_URL", "https://campus-mithra.vercel.app").rstrip("/")

# What a question is about -> the feedback categories it should bring in.
TOPICS = {
    "placements": r"placements?|placed|jobs?|recruit\w*|compan(?:y|ies)|packages?|salar\w*|lpa|ctc|campus drives?|internships?|career",
    "academics": r"teach\w*|faculty|lecturers?|professors?|class(?:es)?|exams?|syllabus|academics?|studies|results?|marks",
    "facilities": r"facilit\w*|labs?|laborator\w*|library|wi-?fi|internet|infrastructure|classrooms?|computers?|toilets?|washrooms?|"
                  r"drinking water|sports|gym|ground|building",
    "hostel": r"hostels?|warden|rooms?|mess",
    "canteen": r"canteen|food|mess|cafeteria",
    "transport": r"bus(?:es)?|transport|parking",
    "management": r"management|administration|admin office|principal|office staff|hod|support|grievance",
    "fees": r"fees?|refund|scholarship|charges?|donation",
    "safety": r"ragging|safety|security|harass\w*|cctv",
}
_TOPIC_RE = {k: re.compile(rf"\b(?:{v})\b", re.I) for k, v in TOPICS.items()}
# "Is this college good?", "what do students say", "reviews": every topic.
_GENERAL = re.compile(r"\b(reviews?|feedback|complaints?|problems?|issues?|students? (?:say|think|report\w*|feel)|"
                      r"(?:is|how is) (?:the |this |bapuji |biet )?(?:college|campus|institute) (?:good|bad|worth|any good)|"
                      r"pros and cons|honest(?:ly)?|real(?:ity)?|experience)\b", re.I)

_items: list[dict] = []
_loaded_at = 0.0
_lock = threading.Lock()


def enabled() -> bool:
    return bool(os.getenv("CAMPUS_KIOSK_KEY", "").strip()) and os.getenv("STUDENT_FEEDBACK", "1") != "0"


def _refresh() -> None:
    global _items, _loaded_at
    try:
        r = httpx.get(f"{SITE()}/api/kiosk/v1/feedback", timeout=8.0,
                      headers={"Authorization": f"Bearer {os.environ['CAMPUS_KIOSK_KEY'].strip()}"})
        r.raise_for_status()
        rows = r.json().get("feedback") or []
        _items = [{"category": str(x.get("category", "other")), "text": re.sub(r"\s+", " ", str(x.get("text", ""))).strip()[:600],
                   "date": str(x.get("createdAt", ""))[:10]} for x in rows if x.get("text")]
        log.info("student feedback: %d published reports", len(_items))
    except Exception as e:
        log.warning("student feedback unavailable (%s); keeping the last %d", e, len(_items))
    _loaded_at = time.time()


def items() -> list[dict]:
    """Published feedback, refreshed every REFRESH_S (the last copy if the site is down)."""
    if not enabled():
        return []
    with _lock:
        if time.time() - _loaded_at > REFRESH_S:
            _refresh()
        return list(_items)


def topics(question: str) -> set[str]:
    found = {k for k, rx in _TOPIC_RE.items() if rx.search(question)}
    if not found and _GENERAL.search(question):
        found = set(TOPICS) | {"other"}
    return found


def section(question: str) -> dict | None:
    """The [student_feedback] context section for this question, or None."""
    want = topics(question)
    if not want:
        return None
    picked = [x for x in items() if x["category"] in want][:MAX_ITEMS]   # newest first
    if not picked:
        return None
    lines = []
    for x in picked:
        try:
            when = datetime.fromisoformat(x["date"]).strftime("%b %Y")
        except ValueError:
            when = "recently"
        lines.append(f"- ({x['category']}, reported {when}) {x['text']}")
    return {"source": SOURCE,
            "title": f"What students have reported ({len(picked)} student report{'s' if len(picked) != 1 else ''}; "
                     "student feedback, NOT official college information)",
            "text": "\n".join(lines)}
