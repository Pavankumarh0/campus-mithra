"""Conversation memory, like a normal chatbot: Mithra remembers what this
visitor asked and what it answered, so follow-ups work.

    "What is the CSE fee?"  ...  "And for ECE?"  ->  "What is the ECE fee?"
    "Tell me about the library"  ...  "When does it close?"

Kept in memory per session (the kiosk, a web chat) for the last few turns;
a session that has been quiet for SESSION_TTL starts fresh, so the next
visitor at the kiosk does not inherit the last one's conversation. Nothing is
written to disk.
"""
import json
import logging
import os
import re
import time

import httpx

log = logging.getLogger("memory")

SESSION_TTL = float(os.getenv("CHAT_MEMORY_MINUTES", "10")) * 60
MAX_TURNS = 8
_S: dict[str, dict] = {}

# Words that only make sense with what was said before.
_FOLLOW = re.compile(
    r"\b(it|its|it's|they|them|their|theirs|there|that|this|those|these|he|him|his|she|her|same|"
    r"above|previous|earlier|else|also|too|more|again|instead|other|another|which one|how much|how long|"
    r"what about|how about|and for|and what|then)\b|^\s*(and|or|but|so|also|ok|okay)\b", re.I)

REWRITE = """Rewrite the visitor's LAST message as one standalone question about BIET college, using the conversation to fill in what "it", "that", "there", "and for X" and similar refer to.
Keep the visitor's meaning and wording; do not answer it; do not add anything they did not ask.
If the last message is already standalone, or is small talk, return it unchanged.
Return JSON only: {{"question": "<the standalone question>"}}

CONVERSATION:
{history}

LAST MESSAGE: {text}"""


def _session(sid: str) -> dict:
    now = time.time()
    for k in [k for k, s in _S.items() if now - s["seen"] > SESSION_TTL]:
        del _S[k]
    s = _S.setdefault(sid, {"turns": [], "seen": now})
    s["seen"] = now
    return s


def turns(sid: str) -> list[tuple[str, str]]:
    s = _S.get(sid)
    if not s or time.time() - s["seen"] > SESSION_TTL:
        return []
    return list(s["turns"])


def remember(sid: str, question: str, answer: str) -> None:
    if not sid or not (question or "").strip() or not (answer or "").strip():
        return
    s = _session(sid)
    s["turns"] = (s["turns"] + [(question.strip()[:300], answer.strip()[:500])])[-MAX_TURNS:]


def forget(sid: str) -> None:
    _S.pop(sid, None)


# --- a document the visitor showed the camera (server/vision.py) ---------------
_DOC_WORDS = re.compile(r"\b(document|receipt|form|paper|letter|certificate|notice|card|challan|bill|slip|"
                        r"ticket|amount|due|date|paid|balance|reference|number|written|says?|mentioned)\b", re.I)


def set_document(sid: str, doc: dict) -> None:
    _session(sid)["document"] = doc


def document(sid: str, question: str = "") -> dict | None:
    """The last document shown, when the question is about it ("what is the
    due date on it?", "is this receipt correct?")."""
    s = _S.get(sid)
    doc = s.get("document") if s and time.time() - s["seen"] <= SESSION_TTL else None
    if doc and (not question or needs_context(question) or _DOC_WORDS.search(question)):
        return doc
    return None


def transcript(sid: str, n: int = 4) -> str:
    """The last n turns, for a prompt."""
    return "\n".join(f"Visitor: {q}\nMithra: {a}" for q, a in turns(sid)[-n:])


_ABOUT_CHAT = re.compile(
    r"\b(what (?:did|was) (?:i|my) (?:just |last |first |previous )?(?:ask|say|question)|"
    r"what was my (?:first|last|previous) question|my (?:first|last|previous) question|"
    r"(?:say|repeat) (?:that|it|your answer|the answer)(?: again)?|what did you (?:just )?say|"
    r"come again|pardon|repeat please|what have we (?:talked|discussed))\b", re.I)


def about_chat(sid: str, text: str) -> str | None:
    """Questions about the conversation itself, answered from memory."""
    if not _ABOUT_CHAT.search(text or ""):
        return None
    past = turns(sid)
    if not past:
        return "We haven't talked about anything yet. Ask me anything about BIET."
    t = text.lower()
    if re.search(r"say|repeat|come again|pardon|answer", t) and not re.search(r"\b(i|my)\b", t):
        return past[-1][1]
    if "first" in t:
        return f'Your first question was: "{past[0][0]}"'
    if re.search(r"talked|discussed", t):
        return "So far you asked about: " + "; ".join(q for q, _ in past[-5:]) + "."
    return f'You asked: "{past[-1][0]}"'


def needs_context(text: str) -> bool:
    return bool(_FOLLOW.search(text or "")) or len((text or "").split()) <= 3


async def standalone(sid: str, text: str) -> str:
    """The question with what it refers to filled in from the conversation;
    unchanged when there is nothing to fill in or the model is unavailable."""
    text = (text or "").strip()
    history = turns(sid)
    if not text or not history or not needs_context(text):
        return text
    cached = _S[sid].get("rewrite") if sid in _S else None
    if cached and cached[0] == (text, len(history)):
        return cached[1]                       # the kiosk asks once for its search, once to answer
    prompt = REWRITE.format(history=transcript(sid, 3), text=text.replace('"', "'"))
    key = os.getenv("OPENAI_API_KEY", "").strip()
    try:
        if key:
            body = {"model": os.getenv("OPENAI_MODEL", "gpt-4.1-mini"), "temperature": 0,
                    "response_format": {"type": "json_object"},
                    "messages": [{"role": "user", "content": prompt}]}
            async with httpx.AsyncClient(timeout=8) as c:
                r = await c.post("https://api.openai.com/v1/chat/completions", json=body,
                                 headers={"Authorization": f"Bearer {key}"})
            r.raise_for_status()
            out = json.loads(r.json()["choices"][0]["message"]["content"]).get("question", "")
        else:
            import llm
            m = re.search(r"\{.*\}", await llm.generate(prompt), re.S)
            out = json.loads(m.group(0)).get("question", "") if m else ""
    except Exception as e:
        log.warning("could not rewrite the follow-up (%s); using the last question as context", e)
        out = f"{history[-1][0]} {text}" if len(text.split()) <= 5 else text
    out = re.sub(r"\s+", " ", str(out or "")).strip()
    if out and out.lower() != text.lower():
        log.info("follow-up %r -> %r", text, out)
    out = out[:400] or text
    if sid in _S:
        _S[sid]["rewrite"] = ((text, len(history)), out)
    return out
