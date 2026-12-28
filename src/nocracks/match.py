"""Link a referral (demographics read off a fax) to a patient in the receiving system's EHR.

The rule is: link only when one candidate clearly wins. Close calls go to a person, because a
wrong link quietly attaches someone else's appointment to this referral, which is worse than
asking.
"""
from __future__ import annotations

import re
from datetime import date

# A deliberately small nickname table. The synthetic generator knows more nicknames than this.
NICK = {"BOB": "ROBERT", "ROB": "ROBERT", "BILL": "WILLIAM", "WILL": "WILLIAM", "LIZ": "ELIZABETH",
        "BETH": "ELIZABETH", "KATE": "KATHERINE", "JIM": "JAMES", "MIKE": "MICHAEL", "JEN": "JENNIFER",
        "MAGGIE": "MARGARET", "RICK": "RICHARD", "JOE": "JOSEPH", "TOM": "THOMAS", "CHRIS": "CHRISTOPHER",
        "DAN": "DANIEL", "PAT": "PATRICIA", "SUE": "SUSAN", "TONY": "ANTHONY", "TED": "EDWARD"}

LINK_MIN, LINK_MARGIN, REVIEW_MIN = 0.80, 0.08, 0.55
# a clear winner: lower score but far ahead of everyone else (held-out 1: swapped day/month DOBs
# scored ~0.76 with the next candidate near 0.40 and were all sent to review)
CLEAR_MIN, CLEAR_MARGIN = 0.72, 0.25


def jaro_winkler(a: str, b: str) -> float:
    if a == b:
        return 1.0 if a else 0.0
    if not a or not b:
        return 0.0
    rng = max(len(a), len(b)) // 2 - 1
    am, bm = [False] * len(a), [False] * len(b)
    m = 0
    for i, ch in enumerate(a):
        for j in range(max(0, i - rng), min(len(b), i + rng + 1)):
            if not bm[j] and b[j] == ch:
                am[i] = bm[j] = True
                m += 1
                break
    if not m:
        return 0.0
    t, k = 0, 0
    for i in range(len(a)):
        if am[i]:
            while not bm[k]:
                k += 1
            t += a[i] != b[k]
            k += 1
    j = (m / len(a) + m / len(b) + (m - t / 2) / m) / 3
    p = 0
    for x, y in zip(a[:4], b[:4]):
        if x != y:
            break
        p += 1
    return j + p * 0.1 * (1 - j)


def clean(s: str | None) -> str:
    return re.sub(r"[^A-Z\-]", "", (s or "").upper().replace("0", "O").replace("5", "S"))


def first_sim(a: str, b: str) -> float:
    a, b = clean(a), clean(b)
    a2, b2 = NICK.get(a, a), NICK.get(b, b)
    return max(jaro_winkler(a, b), 0.95 if a2 == b2 else 0.0)


def last_sim(a: str, b: str) -> float:
    a, b = clean(a), clean(b)
    best = jaro_winkler(a, b)
    # a fax often carries only one half of a hyphenated surname (held-out 1 finding)
    for x in a.split("-"):
        for y in b.split("-"):
            if x and y and (x, y) != (a, b):
                best = max(best, 0.95 * jaro_winkler(x, y))
    return best


def dob_sim(a: date | None, b: date | None) -> float:
    if a is None or b is None:
        return 0.3  # unknown, neither for nor against
    if a == b:
        return 1.0
    if (a.month, a.day) == (b.month, b.day) and abs(a.year - b.year) <= 1:
        return 0.55
    if (a.year, a.month, a.day) == (b.year, b.day, b.month):
        return 0.55
    return 0.0


def score(ref: dict, pt: dict) -> float:
    rdob = date.fromisoformat(ref["dob"]) if ref.get("dob") else None
    f, l = ref.get("first"), ref.get("last")
    straight = 0.30 * last_sim(l, pt["last"]) + 0.20 * first_sim(f, pt["first"])
    swapped = 0.30 * last_sim(f, pt["last"]) + 0.20 * first_sim(l, pt["first"])
    s = 0.40 * dob_sim(rdob, pt["dob"]) + max(straight, swapped - 0.02)
    if ref.get("phone") and pt.get("phone"):
        s += 0.10 if ref["phone"] == pt["phone"] else -0.03
    if ref.get("zip") and pt.get("zip"):
        s += 0.04 if ref["zip"] == pt["zip"] else -0.02
    return round(s, 4)


def build_index(batches: list) -> dict:
    """system -> mrn -> newest demographics seen for that identifier."""
    idx: dict = {}
    for b in sorted(batches, key=lambda b: b.day):
        for p in b.patients:
            if not p["mrn"]:
                continue
            cur = idx.setdefault(p["system"], {}).get(p["mrn"])
            if cur is None:
                idx[p["system"]][p["mrn"]] = dict(p)
            else:  # keep known values when a later message leaves a field blank
                for k in ("last", "first", "dob", "phone", "zip"):
                    if p.get(k):
                        cur[k] = p[k]
    return idx


def link(ref: dict, index: dict) -> dict:
    from .ingest import norm_mrn, norm_phone
    pat = dict(ref["patient"])
    pat["phone"] = norm_phone(pat.get("phone"))
    pts = index.get(ref["receiving_system"], {})
    m = norm_mrn(pat.get("mrn"))
    if m and m in pts:
        p = pts[m]
        rdob = date.fromisoformat(pat["dob"]) if pat.get("dob") else None
        if dob_sim(rdob, p["dob"]) >= 0.55 or last_sim(pat.get("last"), p["last"]) >= 0.85:
            return {"mrn": m, "status": "linked", "score": 1.0, "why": "MRN on the referral, name or DOB agrees"}
        return {"mrn": m, "status": "review", "score": 0.5,
                "why": "MRN on the referral points to someone whose name and DOB both differ"}
    ranked = sorted(((score(pat, p), mrn) for mrn, p in pts.items()), reverse=True)
    if not ranked:
        return {"mrn": None, "status": "unmatched", "score": 0.0, "why": "no patients loaded for this system"}
    top, second = ranked[0], (ranked[1] if len(ranked) > 1 else (0.0, None))
    if (top[0] >= LINK_MIN and top[0] - second[0] >= LINK_MARGIN) or \
            (top[0] >= CLEAR_MIN and top[0] - second[0] >= CLEAR_MARGIN):
        return {"mrn": top[1], "status": "linked", "score": top[0],
                "why": f"demographics {min(top[0], 1):.2f}, next best {second[0]:.2f}"}
    if top[0] >= REVIEW_MIN:
        return {"mrn": top[1], "status": "review", "score": top[0],
                "why": f"close call: best {top[0]:.2f} vs next {second[0]:.2f}"}
    return {"mrn": None, "status": "unmatched", "score": top[0], "why": f"no candidate above {REVIEW_MIN} (best {top[0]:.2f})"}
