"""Documents shown to the kiosk camera: admission forms, fee receipts, notices,
certificates.

    read_document(jpeg, question) -> what it is, its text (OCR) and key facts
    explain(doc, question, hits)  -> an answer that checks the document against
                                     the college's own information (the KB)

The vision model does the OCR and the understanding. Sensitive numbers
(Aadhaar, bank account, card, phone) are masked before anything is shown,
spoken or kept. The photo itself is kept only on this PC, in the visitor's
chat folder (save_photo), and old chats are deleted (prune).
"""
import base64
import json
import logging
import os
import re
import shutil
import time
from pathlib import Path

import httpx

log = logging.getLogger("vision")

CHATS = Path(__file__).resolve().parent / "chats"
KEEP_DAYS = float(os.getenv("CHAT_KEEP_DAYS", "7"))

READ = """You are the eyes of Campus Mithra, the help kiosk of BIET (Bapuji Institute of Engineering and Technology), Davanagere.
A visitor holds a document up to the kiosk camera and asks: "{question}"

Read the document like OCR, then understand it. Return JSON only:
{{"readable": true or false,
  "kind": "<what it is: fee receipt, admission form, admission letter, marks card, certificate, college notice, ID card, hall ticket, challan, letter, other>",
  "title": "<its heading or issuer, short>",
  "text": "<the readable text, line by line, at most 1200 characters>",
  "facts": ["<each important detail: amounts, dates, due dates, receipt or reference numbers, course, branch, semester, year, quota, names of offices>"],
  "summary": "<one sentence: what the document says>",
  "problem": "<if unreadable: what is wrong (blurred, too far, cut off, glare, too dark), else empty>"}}
If there is no document in the picture (a face, a room, a blank page), set readable to false and say so in problem.
Never guess text you cannot read. Mask sensitive numbers: Aadhaar, bank account, card and phone numbers show only the last 4 digits (XXXX-1234)."""

EXPLAIN = """You are Campus Mithra, the friendly voice assistant at BIET Davanagere. A visitor showed this document to the kiosk camera.

DOCUMENT ({kind}): {summary}
DOCUMENT TEXT:
{text}
KEY DETAILS: {facts}

COLLEGE INFORMATION (the knowledge base; each section starts with its file name):
{context}

VISITOR ASKS: "{question}"

Answer in plain spoken English, at most 4 short sentences (under 80 words), no markdown:
1. Say what the document is and what it says that matters for their question.
2. Compare it with the COLLEGE INFORMATION where they overlap (fees, dates, programmes, offices, rules): say whether it matches, and point out anything that differs or is missing.
3. Tell them what to do next and where on campus, only from the COLLEGE INFORMATION.
Use only the document and the COLLEGE INFORMATION. Never invent amounts, dates, rules or contacts. If the college information does not cover it, say to ask at the Administration Block.
Never read out sensitive numbers in full.
Return JSON only: {{"answer": "<the reply>", "sources": ["<file names of the college information you used>"], "checks": ["<short: what matched or differed>"]}}"""

_SENSITIVE = re.compile(r"\b(\d[\d -]{8,}\d)\b")


def _mask(text: str) -> str:
    """Long digit runs (Aadhaar, account, card, phone): only the last 4 digits."""
    def keep4(m):
        digits = re.sub(r"\D", "", m.group(1))
        return "XXXX-" + digits[-4:] if len(digits) >= 9 else m.group(1)
    return _SENSITIVE.sub(keep4, text or "")


def enabled() -> bool:
    return bool(os.getenv("OPENAI_API_KEY", "").strip())


async def _openai(content, max_tokens: int = 900) -> dict:
    body = {"model": os.getenv("OPENAI_VISION_MODEL", os.getenv("OPENAI_MODEL", "gpt-4.1-mini")),
            "temperature": 0, "max_tokens": max_tokens, "response_format": {"type": "json_object"},
            "messages": [{"role": "user", "content": content}]}
    async with httpx.AsyncClient(timeout=float(os.getenv("OPENAI_TIMEOUT", "40"))) as c:
        r = await c.post("https://api.openai.com/v1/chat/completions", json=body,
                         headers={"Authorization": f"Bearer {os.environ['OPENAI_API_KEY'].strip()}"})
    if r.status_code != 200:
        raise RuntimeError(f"vision model: HTTP {r.status_code} {r.text[:160]}")
    m = re.search(r"\{.*\}", r.json()["choices"][0]["message"]["content"], re.S)
    return json.loads(m.group(0)) if m else {}


async def read_document(jpeg: bytes, question: str) -> dict:
    data = base64.b64encode(jpeg).decode()
    raw = await _openai([
        {"type": "text", "text": READ.format(question=question.replace('"', "'"))},
        {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{data}", "detail": "high"}},
    ])
    return {
        "readable": bool(raw.get("readable")),
        "kind": str(raw.get("kind") or "document")[:40],
        "title": _mask(str(raw.get("title") or ""))[:80],
        "text": _mask(str(raw.get("text") or ""))[:1200],
        "facts": [_mask(str(f))[:120] for f in (raw.get("facts") or [])[:10]],
        "summary": _mask(str(raw.get("summary") or ""))[:240],
        "problem": str(raw.get("problem") or "")[:160],
    }


async def explain(doc: dict, question: str, hits: list[dict]) -> dict:
    context = "\n\n".join(f"[{h['source']}] {h['title']}\n{h['text']}" for h in hits)[:9000]
    raw = await _openai(EXPLAIN.format(kind=doc["kind"], summary=doc["summary"], text=doc["text"],
                                       facts="; ".join(doc["facts"]), context=context or "(nothing found)",
                                       question=question.replace('"', "'")), max_tokens=500)
    known = {h["source"] for h in hits}
    return {"answer": _mask(str(raw.get("answer") or "")).strip(),
            "sources": [s for s in (raw.get("sources") or []) if s in known][:2],
            "checks": [_mask(str(c))[:140] for c in (raw.get("checks") or [])[:4]]}


def save_photo(session: str, jpeg: bytes, doc: dict | None = None, answer: str = "") -> str:
    """The photo kept in the visitor's chat: server/chats/<session>/<time>.jpg
    (with what was read from it alongside). Only on this PC."""
    safe = re.sub(r"[^A-Za-z0-9_-]", "_", session or "kiosk")[:60]
    folder = CHATS / safe
    folder.mkdir(parents=True, exist_ok=True)
    stem = time.strftime("%Y%m%d-%H%M%S")
    path = folder / f"{stem}.jpg"
    path.write_bytes(jpeg)
    if doc is not None:
        (folder / f"{stem}.json").write_text(json.dumps({"document": doc, "answer": answer}, ensure_ascii=False, indent=1),
                                             encoding="utf-8")
    return str(path.relative_to(CHATS.parent))


def prune() -> int:
    """Chats older than CHAT_KEEP_DAYS are deleted, photos and all."""
    if not CHATS.exists():
        return 0
    cutoff, n = time.time() - KEEP_DAYS * 86400, 0
    for folder in CHATS.iterdir():
        if folder.is_dir() and folder.stat().st_mtime < cutoff:
            shutil.rmtree(folder, ignore_errors=True)
            n += 1
    return n
