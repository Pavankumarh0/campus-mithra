"""Conservative, dependency-free evidence checks used by the Gemma answer path."""
import difflib
import hashlib
import hmac
import json
import re

GROUNDING_STOP = set("""
a an and are as at be been being but by can could did do does for from had has have
he her here hers him his how i in into is it its me my of on or our she should that
the their them there these they this those to us was we were what when where which
who why will with would yes no you your according current information record records source sources
""".split())
HOURS_RANGE = re.compile(
    r"\b(\d{1,2}(?::\d{2})?\s*(?:am|pm)?)\s*(?:-|to|until)\s*(\d{1,2}(?::\d{2})?\s*(?:am|pm)?)\b",
    re.I,
)


def context_signature(payload: dict, key: str) -> str:
    """HMAC a canonical JSON payload so local Gemma only trusts API-returned context."""
    body = json.dumps(payload, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hmac.new(key.encode("utf-8"), body, hashlib.sha256).hexdigest()


def verify_context_signature(payload: dict, key: str, signature: str) -> bool:
    return bool(key and signature) and hmac.compare_digest(context_signature(payload, key), signature)


def has_conflicting_hours(hits: list[dict]) -> bool:
    """Reject separate same-title records that state different single hours ranges."""
    by_title: dict[str, list[set[tuple[str, str]]]] = {}
    for hit in hits:
        title = re.sub(r"\W+", " ", hit["title"].lower()).strip()
        ranges = {(a.lower().replace(" ", ""), b.lower().replace(" ", ""))
                  for a, b in HOURS_RANGE.findall(hit["text"])}
        if title and ranges:
            by_title.setdefault(title, []).append(ranges)
    for records in by_title.values():
        # One record may legitimately list weekday and weekend intervals.
        singleton_ranges = {next(iter(ranges)) for ranges in records if len(ranges) == 1}
        if len(singleton_ranges) > 1 and len(singleton_ranges) == len(records):
            return True
    return False


# What a fee can be for. Branches may be covered by an "all branches" row; the
# others (hostel, MBA, AI & Data Science, ...) need a line that names them.
BRANCH_WORDS = {"mechanical", "civil", "computer", "information", "electronics", "communication", "electrical",
                "biotechnology", "textile", "chemical", "business", "design", "machine", "learning", "cse", "ise", "ece", "eee"}
FEE_WORDS = BRANCH_WORDS | {"hostel", "mess", "mba", "mca", "mtech", "barch", "architecture", "data", "bus", "transport",
                            "canteen", "scholarship", "exam", "examination", "revaluation", "library", "parking", "phd"}
AMOUNT = re.compile(r"(?:rs\.?|inr|\u20b9)\s*([\d,]*\d)", re.I)


def _subject_words(text: str) -> set[str]:
    text = re.sub(r"\bm\.?\s?tech\b", "mtech", text.lower())
    text = re.sub(r"\bb\.?\s?arch\b", "barch", text)
    text = re.sub(r"\bai\s*(?:&|and)\s*ds\b", "data", text)
    words = set(re.findall(r"[a-z]+", text))
    return (words | {w[:-1] for w in words if w.endswith("s")}) & FEE_WORDS


def amounts_match_subject(question: str, answer: str, hits: list[dict]) -> bool:
    """False when a money answer is about something else than the question: a
    small model asked for the hostel fee may read out a tuition fee, which is in
    the sources and so passes grounded_sources()."""
    amounts = {a.replace(",", "") for a in AMOUNT.findall(answer)}
    asked = _subject_words(question)
    if not amounts or not asked:
        return True
    found: set[str] = set()
    for hit in hits:
        for line in hit["text"].splitlines():
            if amounts & {a.replace(",", "") for a in AMOUNT.findall(line)}:
                found |= _subject_words(line)
                if "all b.e. branches" in line.lower():
                    found |= BRANCH_WORDS
    return asked <= found


def _plain(text: str) -> str:
    """Lower case, with 4,220 and 4220 alike."""
    return re.sub(r"(?<=\d),(?=\d)", "", text.lower())


def correct_names(answer: str, hits: list[dict]) -> str:
    """Restore names a small model misspells ("Manendra" -> "Manavendra"): a
    capitalised word that is in no record, but is close to exactly one that is."""
    known = {w for h in hits for w in re.findall(r"\b[A-Z][a-z]{4,}\b", f"{h['title']} {h['text']}")}
    lower = {w.lower() for h in hits for w in re.findall(r"[A-Za-z]+", f"{h['title']} {h['text']}")}

    def fix(m: re.Match) -> str:
        w = m.group(0)
        if w.lower() in lower:
            return w
        close = difflib.get_close_matches(w, known, n=2, cutoff=0.84)
        return close[0] if len(close) == 1 else w
    return re.sub(r"\b[A-Z][a-z]{4,}\b", fix, answer)


def grounded_sources(answer: str, hits: list[dict]) -> list[str] | None:
    """Require evidence for each answer sentence and exact support for numeric claims."""
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", answer) if s.strip()]
    evidences = [set(re.findall(r"[a-z0-9]+", _plain(f"{h['title']} {h['text']}"))) for h in hits]
    used: list[str] = []
    saw_claim = False
    for sentence in sentences:
        words = re.findall(r"[a-z0-9]+", _plain(sentence))
        # Single digits count: "a 9 minute walk" must not pass for "2 minutes".
        claim = [w for w in words if w not in GROUNDING_STOP and (len(w) > 1 or w.isdigit())]
        if not claim:
            continue
        saw_claim = True
        combined = set().union(*evidences) if evidences else set()
        if any(w.isdigit() and w not in combined for w in claim):
            return None
        if sum(w in combined for w in claim) / len(claim) < 0.5:
            return None
        for hit, evidence in zip(hits, evidences):
            overlap = sum(w in evidence for w in claim)
            if overlap and overlap / len(claim) >= 0.2 and hit["source"] not in used:
                used.append(hit["source"])
    return used if saw_claim and used else None

