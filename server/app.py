"""Campus Mithra server: landing page, web kiosk, RAG + Gemma Q&A, and the ESP32 endpoints."""
import asyncio, json, logging, os, re, uuid
from collections import OrderedDict
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv
ROOT = Path(__file__).resolve().parent.parent
# override: the file wins over the terminal. VS Code (python.terminal.useEnvFile)
# copies .env into each new terminal, so a terminal opened before an edit would
# otherwise keep the old values, e.g. SARVAM_LANGUAGE=en-IN after a switch to unknown.
load_dotenv(ROOT / ".env", override=True)
load_dotenv(ROOT / "kiosk" / ".env")

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, Response
from pydantic import BaseModel, Field

import agent, facts, feedback, language, llm, memory, planner, smalltalk, speech, vision
from campus_time import campus_today
from rag import Retriever
from grounding import amounts_match_subject, correct_names, grounded_sources, has_conflicting_hours, verify_context_signature

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s: %(message)s")
log = logging.getLogger("mithra")
META = json.loads((ROOT / "kb" / "meta.json").read_text(encoding="utf-8"))
VOICE = os.getenv("TTS_VOICE", "en-IN-NeerjaNeural")
TTS_ON = os.getenv("TTS_ENABLED", "1") == "1"
PLAY_RATE = int(os.getenv("ESP_PLAY_RATE", "8000"))        # 8-bit DAC kiosk
I2S_RATE = int(os.getenv("ESP_I2S_RATE", "16000"))         # I2S amplifier kiosk
SHORT = META["short"]

# Exact spoken fallback when approved sources do not contain a reliable answer.
DONT_KNOW = "I don't know about that."
OFF_TOPIC = DONT_KNOW
NOT_FOUND = DONT_KNOW
# Only reached if Gemma fails AND the retrieved text gives nothing to read out.
BROKEN = "Sorry, I couldn't put that answer together just now. Please ask me again."
UNHEARD = "Sorry, I couldn't hear that clearly. Please try again and speak close to the microphone."
# Distinct from UNHEARD on purpose: UNHEARD means silence was heard, this means
# the speech service failed. Collapsing the two hides an outage behind what looks
# like a quiet microphone.
DEAF = "Sorry, my speech service is not working right now. Please type your question or ask the front desk."
GREET = re.compile(r"^\W*(hi|hello|hey|namaste|good (morning|afternoon|evening))\b[\s\W]*(mithra|there)?\W*$", re.I)
THANKS = re.compile(r"^\W*(thanks|thank you|thank you very much|ok thanks|bye|goodbye)\W*$", re.I)

RET: Retriever | None = None
AUDIO: "OrderedDict[str, dict]" = OrderedDict()
LAST_Q: dict = {}
PCM: "OrderedDict[tuple, asyncio.Task]" = OrderedDict()      # (voice, text) -> the kiosk's speech


def kiosk_speech(item: dict) -> asyncio.Task:
    """Start making (or reuse) the spoken answer for the kiosk speaker."""
    key = (item.get("voice", VOICE), speech.for_speech(item["text"]))
    task = PCM.get(key)
    if task is None or (task.done() and (task.cancelled() or task.exception())):
        task = PCM[key] = asyncio.create_task(speech.synth_pcm16(key[1], key[0], I2S_RATE))
        # Seen here so a failure nobody fetches is not reported as "never retrieved".
        task.add_done_callback(lambda t: t.cancelled() or t.exception())
    PCM.move_to_end(key)
    while len(PCM) > 40:
        PCM.popitem(last=False)
    return task


@asynccontextmanager
async def lifespan(_: FastAPI):
    """Build the retriever before serving, and warm the speech model in the
    background so the first spoken question is not the slow one."""
    global RET
    RET = await asyncio.to_thread(
        Retriever, ROOT / "kb", os.getenv("OLLAMA_URL", "http://localhost:11434"), os.getenv("EMBED_MODEL", ""),
        ROOT / "server" / ".cache", float(os.getenv("EMB_MIN_SCORE", "0.40")), float(os.getenv("TFIDF_MIN_SCORE", "0.08")))
    log.info("Knowledge base: %d chunks", len(RET.chunks))
    log.info("Speech-to-text provider: %s", speech.provider())
    pruned = vision.prune()                       # visitors' document photos are not kept for long
    if pruned:
        log.info("Deleted %d chat folder(s) older than %s days", pruned, vision.KEEP_DAYS)
    # A no-op for Sarvam, which has no local model to load.
    warm = asyncio.create_task(asyncio.to_thread(speech.warmup))
    warm_llm = asyncio.create_task(llm.warmup())
    if TTS_ON:
        kiosk_speech({"text": DONT_KNOW})        # the most repeated answer: always ready
    try:
        yield
    finally:
        warm.cancel()
        warm_llm.cancel()


app = FastAPI(title="Campus Mithra", lifespan=lifespan)


def clean(t: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[*#_`>]", "", t)).strip()


def spoken_source(name: str) -> str:
    """'05_hostel.md' -> 'hostel', '10_canteen_and_food.md' -> 'canteen and food'."""
    return re.sub(r"^\d+[_\-\s]*", "", name.rsplit(".", 1)[0]).replace("_", " ").replace("-", " ").strip()


def pack(q, a, in_scope, sources=(), via="gemma"):
    """Bundle a reply. The answer is spoken with its source named at the end,
    so a visitor hears where the information came from, not just reads it."""
    sources = list(sources)
    speak = a
    if sources and os.getenv("SPEAK_SOURCES", "1") == "1":
        speak += " This is from the " + " and ".join(spoken_source(s) for s in sources[:2]) + " information."
    aid = uuid.uuid4().hex[:12]
    AUDIO[aid] = {"text": speak}
    while len(AUDIO) > 60:
        AUDIO.popitem(last=False)
    return {"question": q, "answer": a, "in_scope": in_scope, "sources": sources, "via": via,
            "audio_id": aid if TTS_ON else None}


_STOP = set("""a an the is are was were be of to in on at for from by with and or what which who
whom how when where why do does did can could will would i me my we our you your it its this that
there here about tell please much many any some have has had get give college campus biet bapuji davanagere davangere""".split())


def _words(text: str) -> set[str]:
    return {w.rstrip("s") for w in re.findall(r"[a-z0-9]+", text.lower()) if w not in _STOP and len(w) > 1}


def extractive_answer(question: str, hits: list[dict]) -> tuple[str, str] | None:
    """Read the most relevant lines straight out of the knowledge base.

    Used only when Gemma itself is unreachable. Every word comes verbatim from the
    college documents, so it can be less fluent than Gemma but never wrong -
    which is better than telling a visitor the information doesn't exist when it
    does. Table rows are rewritten as 'AC double sharing: room rent per year
    Rs. 78,000, ...' so they read aloud sensibly.
    """
    want = _words(question)
    if not want:
        return None
    best = []
    for rank, h in enumerate(hits[:2]):
        header = None
        for line in h["text"].splitlines():
            line = line.strip()
            if not line or re.fullmatch(r"\|?[\s:\-|]+\|?", line):
                continue
            if line.startswith("|"):
                cells = [c.strip() for c in line.strip("|").split("|")]
                if header is None:
                    header = cells
                    continue
                unit = cells[0] + ": " + ", ".join(
                    f"{hd.lower()} {c}" for hd, c in zip(header[1:], cells[1:]) if c)
            else:
                header = None
                unit = re.sub(r"^[-*\d.)\s]+", "", line).replace("**", "")
            for sentence in re.split(r"(?<=[.!?])\s+", unit):
                score = len(want & _words(sentence))
                if score:
                    best.append((score, -rank, sentence.strip(), h["source"]))
    if not best:
        return None
    best.sort(reverse=True)
    top = best[0][0]
    picked = [b for b in best if b[0] >= max(1, top - 1)][:2]
    text = " ".join(p[2].rstrip(".") + "." for p in picked)
    if len(text) > 320:
        text = text[:317].rsplit(" ", 1)[0] + "..."
    return "Here is what I found. " + text, picked[0][3]


async def answer_question(q: str, sid: str = "web", campus_context: list[dict] | None = None) -> dict:
    """The answer, with the conversation remembered like a normal chatbot: a
    follow-up ("and for ECE?", "when does it close?") is first made standalone
    from what was said before, and every turn is kept for the next one."""
    q = (q or "").strip()
    recalled = memory.about_chat(sid, q)
    if recalled:                                        # "what did I ask?", "say that again"
        return pack(q, recalled, True, via="memory")
    full = await memory.standalone(sid, q) if q else q
    # The conversation goes to the model only for a follow-up: a standalone
    # question ("how to go to the canteen") must not borrow the last answer's words.
    history = memory.transcript(sid) if memory.needs_context(q) else ""
    doc = memory.document(sid, q)        # "what is the due date on it?" after showing a receipt
    r = await _answer(full, sid, campus_context, history=history, doc=doc)
    r["question"] = q                                   # what the visitor actually said
    if full != q:
        r["understood_as"] = full
    if q and r.get("answer"):
        memory.remember(sid, q, r["answer"])
    return r


async def _answer(q: str, sid: str = "web", campus_context: list[dict] | None = None, history: str = "",
                  doc: dict | None = None) -> dict:
    q = (q or "").strip()
    if not q:
        return pack(q, UNHEARD, False)
    chat = smalltalk.reply(q)
    if chat:
        return pack(q, chat, True, via="smalltalk")
    if GREET.match(q):
        if campus_context is not None:
            return pack(q, "Namaste! I can help with campus places, clubs, events, and notices.", True)
        return pack(q, META["greeting"], True)
    if THANKS.match(q):
        return pack(q, "You're welcome! Ask me anything else about the campus.", True)
    # What students have reported on this topic (website > Student voice), kept
    # apart from the official knowledge base: see server/feedback.py.
    voice = await asyncio.to_thread(feedback.section, q)
    exact = facts.answer(q)
    if exact and not voice:
        LAST_Q[sid] = q
        return pack(q, exact[0], True, [exact[1]], via="facts")
    hits = []
    if exact:                                       # the official fact, then what students say
        hits.append({"source": exact[1], "title": "Official college information", "text": exact[0]})
    kb_hits = []
    kb_relevant = False
    if campus_context is not None:
        hits = [
            {"source": item.source, "title": clean(item.title)[:160], "text": clean(item.text)[:1200]}
            for item in campus_context if clean(item.title) and clean(item.text)
        ]
    live_relevant = bool(hits)
    rq = q              # follow-ups were already made standalone from the conversation (memory)
    kb_hits, kb_relevant = await asyncio.to_thread(RET.search, rq)
    # The local approved KB complements, rather than bypasses, the authenticated
    # Firestore records supplied by the kiosk PC.
    known_sources = {(h["source"], h["title"]) for h in hits}
    hits.extend(h for h in kb_hits if (h["source"], h["title"]) not in known_sources)
    if doc:
        # The document the visitor showed the camera is evidence for questions about it.
        hits.insert(0, {"source": "your_document", "title": f"The {doc['kind']} you showed",
                        "text": f"{doc['summary']}\n{doc['text']}\nKey details: {'; '.join(doc['facts'])}"[:1500]})
    if voice:
        hits.append(voice)
    relevant = live_relevant or kb_relevant or bool(doc) or bool(voice) or bool(exact)
    if not relevant:
        return pack(q, DONT_KNOW, False, via="unknown")
    if planner.enabled() and planner.is_task(q):
        # "I want to finish admission and see the hostel": one ordered journey, with a QR.
        more, _ = await asyncio.to_thread(RET.search, rq, 10)
        known = {(h["source"], h["title"]) for h in hits}
        plan = await planner.make_plan(q, hits + [h for h in more if (h["source"], h["title"]) not in known])
        if plan:
            LAST_Q[sid] = q
            r = pack(q, planner.spoken(plan), True, via="planner")
            r.update(plan=plan, qr_url=planner.share_link("p", plan["title"], plan=plan),
                     qr_label=f"Your plan: {plan['title']}", qr_auto=True)
            return r
    if has_conflicting_hours(hits):
        log.warning("declined answer because active sources conflict on hours")
        return pack(q, DONT_KNOW, False, via="conflict")
    # The student reports always stay (a long official context must not crowd them out).
    hits = llm.fit_context([h for h in hits if h is not voice]) + ([voice] if voice else [])
    # Each section is labelled with its file, so Gemma can say which ones it used.
    today = campus_today()
    ctx = f"Current date in Asia/Kolkata: {today}.\n\n" + "\n\n".join(
        f"[{h['source']}] {h['title']}\n{h['text']}" for h in hits)
    if history:
        # Only to understand what the visitor means; facts still come from the sections above.
        ctx += ("\n\n[conversation] The conversation so far (not a source of facts; never cite it):\n"
                + history[-1500:])
    retrieved = [h["source"] for h in hits]
    try:
        college = "Campus Mithra" if campus_context is not None else META["name"]
        short = "your campus" if campus_context is not None else SHORT
        raw = await llm.generate(llm.PROMPT.format(college=college, short=short, context=ctx, question=q))
    except Exception as e:
        log.error("LLM error: %s", e)
        found = extractive_answer(q, hits)
        if found:
            log.info("answered from the knowledge base directly (Gemma unavailable)")
            return pack(q, found[0], True, [found[1]], via="kb-direct")
        return pack(q, BROKEN, False, via="error")
    if "NOT_IN_KB" in raw.upper():
        return pack(q, NOT_FOUND, False, via="unknown")

    answer, cited = llm.split_sources(raw)
    answer = correct_names(re.sub(r"\s*\bSource:[^\n]*", "", answer).strip(), hits)
    sources = grounded_sources(answer, hits)
    if sources is None:
        log.info("rejected ungrounded answer; retrieved %s", ", ".join(retrieved))
        return pack(q, DONT_KNOW, False, via="unknown")
    if not amounts_match_subject(q, answer, hits):
        log.info("rejected an amount that is not for what was asked; retrieved %s", ", ".join(retrieved))
        return pack(q, DONT_KNOW, False, via="unknown")
    # Preserve only cited sources that were both retrieved and support the text.
    sources = [s for s in cited if s in sources] or sources
    if voice and re.search(r"\bstudents? (?:have |had )?report", answer, re.I) and feedback.SOURCE not in sources:
        sources.append(feedback.SOURCE)              # shown as its own source: student feedback
    sources = list(dict.fromkeys(sources))
    LAST_Q[sid] = q
    log.info("answered from %s", ", ".join(sources))
    return pack(q, clean(answer), True, sources)


async def localize(r: dict, lang: str, style: str = "mixed") -> dict:
    """The (English) reply in the visitor's language: the answer as spoken
    (native script, code-mixed), answer_display in Latin letters for the kiosk
    TFT, and answer_en. A failed translation leaves the reply in English."""
    r = {**r, "language": "en", "answer_en": r["answer"], "answer_display": r["answer"]}
    if lang == "en" or lang not in language.enabled():
        return r
    try:
        native, roman = await language.from_english(r["answer"], lang, style)
    except Exception as e:
        log.warning("could not translate the answer to %s (%s); replying in English", lang, e)
        return r
    r.update(language=lang, answer=native, answer_display=roman)
    if r.get("audio_id") in AUDIO:
        suffix = language.spoken_suffix(lang, r["sources"]) if os.getenv("SPEAK_SOURCES", "1") == "1" else ""
        AUDIO[r["audio_id"]] = {"text": native + suffix, "voice": language.voice(lang)}
    return r


class CampusContext(BaseModel):
    source: Literal["buildings.md", "locations.md", "clubs.md", "events.md", "announcements.md", "campus_map.md", "knowledge.md"]
    title: str = Field(max_length=160)
    text: str = Field(max_length=1200)


class Ask(BaseModel):
    question: str
    session: str = "web"
    campus_context: list[CampusContext] | None = Field(default=None, max_length=30)
    # Reply language. The question itself is English (see /api/understand);
    # this is not part of the signed campus context.
    language: Literal["en", "kn", "hi"] = "en"
    # "mixed" (Kanglish/Hinglish) or "native": answered the way it was asked.
    style: Literal["mixed", "native"] = "mixed"


class Understand(BaseModel):
    text: str = Field(max_length=1000)


class Speak(BaseModel):
    text: str
    language: Literal["en", "kn", "hi"] = "en"     # the voice to say it in


@app.post("/api/speak")
async def api_speak(body: Speak):
    """Create speech for a trusted, already-composed campus API response."""
    text = clean(body.text)[:1200]
    if not text:
        return {"audio_id": None}
    aid = uuid.uuid4().hex[:12]
    AUDIO[aid] = {"text": text} if body.language == "en" else {"text": text, "voice": language.voice(body.language)}
    while len(AUDIO) > 60:
        AUDIO.popitem(last=False)
    return {"audio_id": aid if TTS_ON else None}


@app.post("/api/ask")
async def api_ask(body: Ask, request: Request):
    verify_campus_context(body, request)
    r = await localize(await answer_question(body.question, body.session, body.campus_context), body.language, body.style)
    if r.get("in_scope") and not r.get("qr_url") and r.get("via") in ("gemma", "facts", "kb-direct"):
        # the answer itself, to take away on a phone (SHOW QR on the kiosk)
        # titled with the full question: "where is it?" -> "Where is the library?"
        r.update(qr_url=planner.share_link("a", r.get("understood_as") or body.question, r.get("answer_en") or r["answer"], sources=r.get("sources") or []),
                 qr_label="This answer on your phone")
    if body.session in ("kiosk", "pc") and r.get("audio_id") in AUDIO:
        kiosk_speech(AUDIO[r["audio_id"]])       # under way before the kiosk asks for it
    return r


class AgentTurn(BaseModel):
    text: str = Field(default="", max_length=1000)
    session: str = Field(default="kiosk-plan", max_length=80)
    language: Literal["en", "kn", "hi"] = "en"
    style: Literal["mixed", "native"] = "mixed"
    reset: bool = False            # a new visitor: forget the last one's tasks


@app.post("/api/agent")
async def api_agent(body: AgentTurn):
    """AI Planner (the kiosk's Features > AI Planner): one turn of a multi-step
    visit plan. The text is English (see /api/understand); the reply comes back
    in the visitor's language. The session keeps the tasks between turns."""
    if body.reset:
        agent.reset(body.session)
    if not body.text.strip():
        return {**agent.snapshot(body.session), "answer": "", "stage": "empty"}
    out = await agent.turn(body.session, body.text, RET, answer_question)
    r = pack(body.text, out["reply"], True, via="agent")      # no "this is from..." on a plan
    r.update({k: v for k, v in out.items() if k != "reply"})
    r = await localize(r, body.language, body.style)
    if r.get("audio_id") in AUDIO:
        kiosk_speech(AUDIO[r["audio_id"]])
    return r


@app.post("/api/vision")
async def api_vision(file: UploadFile = File(...), session: str = Form("kiosk"), question: str = Form(""),
                     language: str = Form("en"), style: str = Form("mixed")):
    """A document held up to the kiosk camera: read it (OCR + understanding),
    check it against the knowledge base, explain it, and keep the photo in the
    visitor's chat so follow-up questions about it work."""
    jpeg = await file.read()
    question = (question or "").strip() or "What is this document and what should I do with it?"
    lang = language if language in ("en", "kn", "hi") else "en"
    style = style if style in ("mixed", "native") else "mixed"
    if not jpeg or len(jpeg) > 6_000_000:
        return await localize(pack(question, "I couldn't get a picture from the camera. Please try again.", False,
                                   via="vision"), lang, style)
    if not vision.enabled():
        return await localize(pack(question, "Reading documents needs the vision service, which is not set up on this kiosk.",
                                   False, via="vision"), lang, style)
    try:
        doc = await vision.read_document(jpeg, question)
    except Exception as e:
        log.warning("document reading failed: %s", e)
        return await localize(pack(question, "I couldn't read the document right now. Please try again in a moment.",
                                   False, via="vision"), lang, style)
    if not doc["readable"]:
        why = doc["problem"] or "I couldn't read it"
        reply = (f"Sorry, {why[0].lower() + why[1:].rstrip('.')}. Hold the document flat, about 25 centimetres "
                 "from the camera, in good light, and ask me again.")
        return await localize(pack(question, reply, False, via="vision"), lang, style)
    probe = f"{doc['kind']} {doc['title']} {doc['summary']} {question}"
    hits, _ = await asyncio.to_thread(RET.search, probe, 6)
    try:
        out = await vision.explain(doc, question, hits)
    except Exception as e:
        log.warning("document explanation failed: %s", e)
        out = {"answer": f"This looks like a {doc['kind']}. {doc['summary']}", "sources": [], "checks": []}
    answer = out["answer"] or f"This looks like a {doc['kind']}. {doc['summary']}"
    photo = vision.save_photo(session, jpeg, doc, answer)
    memory.set_document(session, doc)
    memory.remember(session, f"{question} (showing a {doc['kind']})", answer)   # the document itself: set_document
    log.info("document %s read for %s; saved %s", doc["kind"], session, photo)
    r = pack(question, answer, True, out["sources"], via="vision")
    r.update(document={k: doc[k] for k in ("kind", "title", "summary", "facts")}, checks=out["checks"], photo=photo)
    r = await localize(r, lang, style)
    if r.get("audio_id") in AUDIO:
        kiosk_speech(AUDIO[r["audio_id"]])
    return r


class Memo(BaseModel):
    session: str = Field(max_length=80)
    text: str = Field(default="", max_length=1000)
    answer: str = Field(default="", max_length=2000)


@app.post("/api/memory/standalone")
async def api_standalone(body: Memo):
    """A follow-up made standalone from this session's conversation, so the
    kiosk's campus search (maps, events) understands "where is it?" too."""
    return {"question": await memory.standalone(body.session, body.text)}


@app.post("/api/memory/remember")
async def api_remember(body: Memo):
    """A turn answered somewhere else (the campus platform), kept in the conversation."""
    memory.remember(body.session, body.text, body.answer)
    return {"ok": True}


@app.post("/api/memory/forget")
async def api_forget(body: Memo):
    """A new visitor: start the conversation afresh."""
    memory.forget(body.session)
    return {"ok": True}


@app.post("/api/understand")
async def api_understand(body: Understand):
    """A typed question in Kannada, Hindi or English, mixed or romanised:
    its language, the English the answering pipeline uses, and a Latin-script
    copy for the kiosk TFT."""
    return await language.understand(body.text)


def verify_campus_context(body: Ask, request: Request):
    if body.campus_context is not None:
        key = os.getenv("CAMPUS_KIOSK_KEY", "").strip()
        payload = {
            "question": body.question,
            "session": body.session,
            "campus_context": [item.model_dump(mode="json") for item in body.campus_context],
        }
        signature = request.headers.get("x-campus-context-signature", "")
        if not verify_context_signature(payload, key, signature):
            raise HTTPException(status_code=401, detail="Campus context signature is missing or invalid.")


@app.post("/api/ask-audio")
async def api_ask_audio(file: UploadFile = File(...), session: str = "web"):
    try:
        text, heard_lang = await asyncio.to_thread(
            speech.transcribe_file_detect, await file.read(), META["stt_hint"],
            file.filename or "audio.wav")
    except speech.SttError as e:
        log.error("STT error: %s", e)
        return pack("", DEAF, False)
    log.info("Heard (%s): %r", heard_lang, text)
    if not text:
        return pack("", UNHEARD, False)
    q = await language.understand(text, heard_lang)
    return await localize(await answer_question(q["english"], session), q["language"], q["style"])


@app.post("/api/transcribe")
async def api_transcribe(file: UploadFile = File(...)):
    """Speech to text only. Lets a client show the visitor's question while the
    (much slower) answer is still being generated."""
    try:
        text, heard_lang = await asyncio.to_thread(
            speech.transcribe_file_detect, await file.read(), META["stt_hint"],
            file.filename or "audio.wav")
    except speech.SttError as e:
        log.error("STT error: %s", e)
        return {"ok": False, "text": "", "error": str(e).splitlines()[0], "reply": DEAF}
    log.info("Heard (%s): %r", heard_lang, text)
    # language/english/display: see /api/understand. text stays what was said.
    q = await language.understand(text, heard_lang) if text else {}
    return {"ok": True, "text": text, "reply": "" if text else UNHEARD,
            "language": q.get("language", "en"), "english": q.get("english", text), "display": q.get("display", text),
            "style": q.get("style", "mixed")}


@app.post("/api/esp/ask")
async def esp_ask(request: Request):
    """Raw int16 little-endian mono PCM from the ESP32 ADC; header X-Sample-Rate."""
    pcm, rate = await request.body(), int(request.headers.get("x-sample-rate", "8000"))
    (ROOT / "server" / "debug").mkdir(exist_ok=True)
    speech.save_wav(ROOT / "server" / "debug" / "last_esp.wav", pcm, rate)   # listen to this to tune the mic
    try:
        text = await asyncio.to_thread(speech.transcribe_pcm, pcm, rate, META["stt_hint"]) if len(pcm) > rate else ""
    except speech.SttError as e:
        log.error("STT error: %s", e)
        return esp_payload(pack("", DEAF, False))
    log.info("ESP heard: %r", text)
    return esp_payload(await answer_question(text, "esp") if text else pack("", UNHEARD, False))


@app.post("/api/esp/text")
async def esp_text(body: Ask, request: Request):
    verify_campus_context(body, request)
    return esp_payload(await answer_question(body.question, "esp"))


def esp_payload(r):
    return {"q": speech.ascii_clean(r["question"]), "a": speech.ascii_clean(r["answer"]),
            "audio": f"/api/audio/{r['audio_id']}.u8" if r["audio_id"] else ""}


@app.get("/api/audio/{aid}.{ext}")
async def audio(aid: str, ext: str):
    item = AUDIO.get(aid)
    if not item or ext not in ("mp3", "u8", "s16"):
        return Response(status_code=404)
    try:
        if ext == "s16":
            # 16-bit for the I2S amplifier kiosk (MAX98357A)
            pcm = await asyncio.shield(kiosk_speech(item))
            return Response(pcm, media_type="application/octet-stream")
        if "mp3" not in item:
            item["mp3"] = await speech.synth_mp3(speech.for_speech(item["text"]), item.get("voice", VOICE))
        if ext == "mp3":
            return Response(item["mp3"], media_type="audio/mpeg")
        if "u8" not in item:
            item["u8"] = await asyncio.to_thread(speech.mp3_to_u8, item["mp3"], PLAY_RATE)
        return Response(item["u8"], media_type="application/octet-stream")
    except Exception as e:
        log.warning("TTS failed: %s", e)
        return Response(status_code=503)


@app.get("/api/health")
async def health():
    backend = os.getenv("LLM_BACKEND", "ollama")
    # Report the model actually in use.
    model = (os.getenv("GEMINI_MODEL", "gemma-3-27b-it") if backend == "gemini"
             else llm.ollama_model())
    return {"ok": True, "college": META["name"], "chunks": len(RET.chunks), "embeddings": RET.E is not None,
            "backend": backend, "model": model, "stt": speech.provider(),
            "embed_model": RET.model or None}


# ---------------------------------------------------------------------------
# The web UI is a Next.js app in web/, exported to static files by `npm run build`.
# Mounting it last means every /api route above still wins.
# ---------------------------------------------------------------------------
SITE = ROOT / "web" / "out"

NO_BUILD = """<!doctype html><html><head><meta charset="utf-8">
<title>Campus Mithra - site not built</title>
<style>body{font-family:system-ui,sans-serif;max-width:40rem;margin:12vh auto;padding:0 1rem;
color:#16182b;line-height:1.7}code{background:#f6f2ea;padding:2px 6px;border-radius:4px}
a{color:#0f9b8e}</style></head><body>
<h1>The API is running. The site is not built yet.</h1>
<p>Build the Next.js app once, then reload this page:</p>
<p><code>cd web</code><br><code>npm install</code><br><code>npm run build</code></p>
<p>While working on the site, run <code>npm run dev</code> in <code>web/</code> and open
<a href="http://localhost:3000">localhost:3000</a> instead - it proxies the API back here.</p>
<p>API health: <a href="/api/health">/api/health</a></p>
</body></html>"""


@app.get("/", include_in_schema=False)
async def landing():
    index = SITE / "index.html"
    return FileResponse(index) if index.exists() else HTMLResponse(NO_BUILD, status_code=503)


if SITE.exists():
    from fastapi.staticfiles import StaticFiles
    app.mount("/", StaticFiles(directory=SITE, html=True), name="site")
else:
    log.warning("web/out not found - run 'npm run build' in web/ to build the site")

    @app.get("/kiosk", include_in_schema=False)
    @app.get("/kiosk/", include_in_schema=False)
    async def kiosk_not_built():
        return HTMLResponse(NO_BUILD, status_code=503)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host=os.getenv("HOST", "0.0.0.0"), port=int(os.getenv("PORT", "8000")))
