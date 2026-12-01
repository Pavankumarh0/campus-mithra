"""Exact answers for per-branch facts: cutoffs, fees, seats, HODs and placements.

A small language model misreads tables (it gave the GM rank for a 2AG question
and another department's HOD), so these are looked up in kb/facts.json instead.
answer() returns None for anything it does not fully recognise, and the normal
search-and-answer path takes over.
"""
import json
import re
from pathlib import Path

_FILE = Path(__file__).resolve().parent.parent / "kb" / "facts.json"
try:
    F = json.loads(_FILE.read_text(encoding="utf-8"))
except (OSError, ValueError):
    F = {}

# Most specific first: "computer science and design" must not match "computer science".
BRANCHES = [
    ("CB", r"business systems?|\bcsbs\b|computer science (?:and|&) business"),
    ("CG", r"computer science (?:and|&) design|\bcsd\b|cs (?:and|&) design"),
    ("CD", r"data science|\bcsds\b|\bcse? ?\(?ds\)?\b"),
    ("AI", r"\bai ?(?:and|&|/|-)? ?ml\b|\baiml\b|artificial intelligence|machine learning"),
    ("CS", r"computer science|\bcse\b|\bcs\b"),
    ("IS", r"information science|\bise\b"),
    ("EE", r"electrical|\beee\b"),
    ("EC", r"electronics|\bece\b|\be ?& ?c\b"),
    ("CV", r"\bcivil\b"), ("ME", r"\bmechanical\b|\bmech\b"), ("TX", r"\btextiles?\b"),
    ("CH", r"\bchemical\b"), ("BT", r"\bbio ?-?technology\b|\bbio ?-?tech\b"),
]
_CAT = re.compile(r"\b(?:category|cat)?\s*(1|2a|2b|3a|3b|gm|sc|st)\s*-?\s*([gkr])?\b", re.I)
_CAT_NAMES = [("GM", r"general merit|\bgeneral\b|\bopen\b"), ("SC", r"scheduled caste"), ("ST", r"scheduled tribe")]


def branches(q: str) -> list[str]:
    found, rest = [], q.lower()
    for code, pat in BRANCHES:
        if re.search(pat, rest):
            found.append(code)
            rest = re.sub(pat, " ", rest)
    # "AI and Data Science" is not one of BIET's B.E. branches: do not guess one.
    if "AI" in found and "CD" in found and re.search(r"intelligence (?:and|&) data|\bai ?(?:and|&) ?(?:ds|data)", q, re.I):
        return []
    return found


def category(q: str) -> str | None:
    for m in _CAT.finditer(q):
        base, suffix = m.group(1).upper(), (m.group(2) or "").upper()
        if base == "1" and not suffix and not re.match(r"(?:category|cat)", m.group(0).strip(), re.I):
            continue                                   # "round 1" is not category 1
        if base == "GM":
            return "GM" + (suffix if suffix in "KR" else "")
        return base + (suffix or "G")
    return next((c for c, pat in _CAT_NAMES if re.search(pat, q, re.I)), None)


def _rounds(values: dict, want: str | None) -> str:
    got = [(r, values[r]) for r in ("1", "2", "3") if values.get(r) and (not want or r == want)]
    parts = [f"{v} in round {r}" for r, v in got]
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1] if parts else ""


def _cutoff(q: str, code: str) -> tuple[str, str] | None:
    name = F["names"][code]
    year = (re.search(r"\b(20[12]\d)\b", q) or [None, None])[1]
    rnd = (re.search(r"\b(?:round|session)\s*(\d)\b", q, re.I) or [None, None])[1]
    if re.search(r"comed ?-?k|comedk", q, re.I):
        c = F["comedk"]
        if year and year != "2025":
            return None
        cat = "KKR" if re.search(r"\bkkr\b|kalyana", q, re.I) else "GM"
        vals = {r: c.get(f"{r}{cat}", {}).get(code) for r in ("1", "3")}
        text = _rounds(vals, rnd)
        if not text:
            return f"No COMEDK 2025 {cat} closing rank is listed for {name} at BIET{' in round ' + rnd if rnd else ''}.", "06_comedk_cutoffs.md"
        return f"In COMEDK 2025, the {cat} closing rank for {name} at BIET was {text}. Cutoffs change every year.", "06_comedk_cutoffs.md"
    cat = category(q) or "GM"
    if year and year not in ("2025", "2026"):
        if cat != "GM" or year not in F["trend"].get(code, {}):
            return None
        return (f"The KCET {year} General Merit closing rank for {name} at BIET was about {F['trend'][code][year]}, "
                "as reported by education portals.", "05_kcet_cutoffs.md")
    text = _rounds({r: F["kcet"][code].get(r, {}).get(cat) for r in ("1", "2", "3")}, rnd)
    lead = "KCET 2026 ranks are not verified yet. " if year == "2026" else ""
    if not text:
        return f"{lead}No KCET 2025 closing rank is listed for {name} at BIET in category {cat}{' in round ' + rnd if rnd else ''}.", "05_kcet_cutoffs.md"
    return f"{lead}In KCET 2025, the {cat} closing rank for {name} at BIET was {text}. Cutoffs change every year.", "05_kcet_cutoffs.md"


def _fee(q: str, code: str) -> tuple[str, str]:
    name, (kcet, comedk, mgmt) = F["names"][code], F["fees"][code]
    for pat, label, amount in ((r"comed ?-?k", "COMEDK", comedk), (r"management|\bdonation\b", "management", mgmt), (r"\bk?cet\b|\bkea\b|government", "KCET", kcet)):
        if re.search(pat, q, re.I):
            return f"The {label} quota fee for {name} at BIET is Rs. {amount} per year in 2026-27.", "03_fees.md"
    return (f"The yearly fee for {name} at BIET in 2026-27 is Rs. {kcet} through KCET, Rs. {comedk} through COMEDK "
            f"and Rs. {mgmt} under management quota.", "03_fees.md")


def _overall(q: str) -> tuple[str, str] | None:
    """College-wide placement figures, which search confuses with one branch's."""
    low, o = q.lower(), F["overall"]
    year = (re.search(r"\b(20[12]\d)\b", q) or [None, None])[1] or "2026"
    if re.search(r"package|\blpa\b|salary", low) and year in o["package"]:
        return f"For the {year} batch at BIET, the {o['package'][year]}.", "19_placements.md"
    if re.search(r"how many .*placed|students placed|number of placements", low) and year in o["placed"]:
        return f"{o['placed'][year]} BIET students were placed from the {year} batch.", "19_placements.md"
    return None


def answer(q: str) -> tuple[str, str] | None:
    """(answer, knowledge file) or None."""
    if not F or re.search(r"\bm\.? ?tech\b|\bmca\b|\bmba\b|\bph\.? ?d\b|hostel|lateral|diploma|scholarship|\bexam", q, re.I):
        return None
    found = branches(q)
    if not found and F.get("overall"):
        return _overall(q)
    if len(found) != 1:
        return None
    code, low = found[0], q.lower()
    name = F["names"][code]
    if re.search(r"cut ?-?offs?|closing rank|\branks?\b", low):
        return _cutoff(q, code)
    if re.search(r"\bfees?\b|\bcost\b|tuition", low):
        return _fee(q, code)
    if re.search(r"\bhod\b|head of (?:the )?|\bhead\b", low):
        return f"The head of the {name} department at BIET is {F['hod'][code]}.", "08_faculty.md"
    if re.search(r"\bseats?\b|\bintake\b", low):
        return f"{name} at BIET has an intake of {F['intake'][code]} seats for 2026-27.", "02_admissions.md"
    if re.search(r"place(?:d|ment)|package", low):
        rec = F["placement"].get(code, {})
        year = (re.search(r"\b(20[12]\d)\b", q) or [None, None])[1] or (max(rec) if rec else None)
        if year in rec:
            n, companies, top = rec[year]
            return f"From the {year} batch, {n} {name} students were placed through {companies} companies, with a highest package of {top}.", "07_departments.md"
    return None
