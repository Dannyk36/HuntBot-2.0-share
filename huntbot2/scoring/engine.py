import re

from huntbot2.discovery.models import JobRecord


def _contains_any(text: str, terms: list[str]) -> bool:
    lowered = text.lower()
    return any(term.lower() in lowered for term in terms if term.strip())


def _find(text: str, terms) -> tuple[str, int, int] | None:
    """First of ``terms`` found in ``text`` (case-insensitive) as (term, start, end)."""
    lowered = (text or "").lower()
    for term in terms:
        term = str(term).strip().lower()
        if term and (start := lowered.find(term)) >= 0:
            return term, start, start + len(term)
    return None


def _quote(text: str, start: int, end: int, width: int = 60) -> str:
    """Verbatim snippet of ``text`` around a match, whitespace collapsed."""
    lo, hi = max(0, start - width), min(len(text), end + width)
    return ("..." if lo else "") + " ".join(text[lo:hi].split()) + ("..." if hi < len(text) else "")


def _evidence(reason: str, match: tuple[str, int, int], text: str) -> dict:
    term, start, end = match
    return {"reason": reason, "term": term, "quote": _quote(text, start, end)}


_SPONSOR_HIGH_SIGNALS = [
    "will sponsor", "visa sponsorship", "h1b sponsor", "h-1b sponsor",
    "sponsorship provided", "we sponsor", "immigration assistance",
    "work authorization provided", "sponsorship available", "h1 sponsor",
    "visa support provided", "willing to sponsor", "open to sponsoring",
]
_SPONSOR_NONE_SIGNALS = [
    "no sponsorship", "no visa", "cannot sponsor", "will not sponsor",
    "must be authorized to work", "must be legally authorized",
    "us citizens only", "us citizens and permanent residents",
    "citizen and permanent resident only", "sponsorship not available",
    "no work visa", "no h1b", "no h-1b", "no h1", "not able to sponsor",
]


# Restrictions on who can be hired that HuntBot cannot settle from the profile.
_RESTRICTED_HIRING = re.compile(
    r"\b(?:u\.?s\.?|united states) citizen|\bcitizenship (?:is )?required|\bproof of citizenship"
    r"|\bgreen card holder|\b(?:security|secret|top secret|ts/sci|public trust) clearance"
    r"|\bclearance (?:is )?required|\bactive clearance|\bts/sci\b",
    re.IGNORECASE,
)


def _eligibility(job: JobRecord, require_sponsorship, *, blocked: bool) -> dict:
    """Quote hiring restrictions found in the posting and say whether the
    profile settles them.

    status: "blocked" (a profile filter rejects the job), "needs_review" (a
    restriction the profile does not settle — citizenship and clearance always,
    no-sponsorship unless the profile says sponsorship is not required),
    "clear" (nothing unsettled in the available text) or "unknown" (no posting
    text to check).
    """
    text = f"{job.title} {job.company} {job.raw_snapshot or ''}"
    lowered = text.lower()
    matches = [(m.start(), m.end(), True) for m in _RESTRICTED_HIRING.finditer(text)]
    for term in _SPONSOR_NONE_SIGNALS:
        start = lowered.find(term)
        if start >= 0:
            matches.append((start, start + len(term), require_sponsorship is not False))
    signals, last_end = [], -1
    for start, end, _ in sorted(matches):
        if start >= last_end:  # overlapping phrases are quoted once
            signals.append({"term": lowered[start:end], "quote": _quote(text, start, end)})
            last_end = end
    if blocked:
        status = "blocked"
    elif any(unsettled for _, _, unsettled in matches):
        status = "needs_review"
    elif signals or (job.raw_snapshot or "").strip(" {}[]\n\t"):
        status = "clear"
    else:
        status = "unknown"
    return {"status": status, "signals": signals}


def detect_sponsorship(job: JobRecord) -> str:
    """Detect visa sponsorship likelihood from job text and source URL."""
    url = (job.url or "").lower()
    source = (job.source or "").lower()
    text = f"{job.title} {job.company} {job.raw_snapshot or ''}".lower()

    if "myvisajobs" in url or "myvisajobs" in source:
        return "high"
    if _contains_any(text, _SPONSOR_NONE_SIGNALS):
        return "none"
    if _contains_any(text, _SPONSOR_HIGH_SIGNALS):
        return "high"
    if _contains_any(text, ["sponsor", "h1b", "h-1b", "visa"]):
        return "medium"
    return "unknown"


def score_job(job: JobRecord, config) -> dict:
    """Rule-based score. Every reason has an ``evidence`` entry quoting the
    posting; ``eligibility`` reports hiring restrictions (see _eligibility)."""
    title_company = f"{job.title} {job.company}"
    require_sponsorship = getattr(getattr(config, "filters", None), "require_sponsorship", None)
    excludes = getattr(getattr(config, "filters", None), "exclude_keywords", [])
    excluded = _find(title_company, excludes)
    if excluded:
        return {"score": 0, "reasons": [], "reject_reason": "excluded keyword", "scorer": "rules",
                "evidence": [_evidence("excluded keyword", excluded, title_company)],
                "eligibility": _eligibility(job, require_sponsorship, blocked=True)}

    score = 0
    reasons: list[str] = []
    evidence: list[dict] = []

    # Role match — graduated:
    #   60 = full role phrase ("project manager", "supply chain analyst")
    #   30 = partial: a generic role token ("manager", "analyst", "coordinator")
    #        appears in the title AND the area keyword ("supply", "operations",
    #        "logistics", "project", "inventory") appears in title or company.
    role_terms = getattr(getattr(config, "profile", None), "roles", [])
    role_match = _find(job.title, role_terms)
    if role_match:
        score += 55
        reasons.append("role keyword match")
        evidence.append(_evidence("role keyword match", role_match, job.title))
    else:
        title_lo = (job.title or "").lower()
        company_lo = (job.company or "").lower()
        role_tokens: dict[str, None] = {}  # ordered sets keep evidence deterministic
        area_tokens: dict[str, None] = {}
        for r in role_terms:
            parts = str(r).lower().split()
            if not parts:
                continue
            role_tokens[parts[-1]] = None  # "manager", "analyst", "coordinator"
            for p in parts[:-1]:
                area_tokens[p] = None  # "supply", "operations", "project", etc.
        has_role_token = any(tok in title_lo for tok in role_tokens)
        has_area_token = any(tok in title_lo or tok in company_lo for tok in area_tokens)
        if has_role_token and has_area_token:
            score += 30
            reasons.append("partial role match")
            evidence.append(_evidence("partial role match", _find(job.title, role_tokens), job.title))

    # Location match — graduated:
    #   40 = full location phrase, or the job is explicitly remote
    #   20 = the city alone matches (handles "Tempe, AZ" when user wants Phoenix)
    location_terms = [x.lower() for x in getattr(getattr(config, "profile", None), "locations", [])]
    job_loc = (job.location or "").lower()
    is_remote = "remote" in job_loc
    # An explicit target-location match is a stronger signal than generic remote,
    # which matches almost everything — weight them differently so scores spread.
    target_terms = [t for t in location_terms if t.strip() and t != "remote"]
    location_match = _find(job.location, target_terms)
    if location_match:
        score += 30
        reasons.append("location match")
        evidence.append(_evidence("location match", location_match, job.location))
    else:
        # Match on city or state alone: split "phoenix, az" → ["phoenix", "az"]
        loc_tokens: dict[str, None] = {}
        for term in location_terms:
            for part in term.replace(",", " ").split():
                if len(part) >= 2:
                    loc_tokens[part] = None
        if is_remote:
            score += 25
            reasons.append("remote role")
            evidence.append(_evidence("remote role", _find(job.location, ["remote"]), job.location))
        elif any(tok in job_loc for tok in loc_tokens):
            score += 20
            reasons.append("partial location match")
            evidence.append(_evidence("partial location match", _find(job.location, loc_tokens), job.location))

    # Description relevance: reward postings whose text echoes the target roles.
    description = job.raw_snapshot or ""
    if description and role_terms:
        overlap = [m for m in (_find(description, [t]) for t in role_terms) if m]
        if overlap:
            score += min(15, len(overlap) * 8)
            reasons.append("role terms in description")
            evidence += [_evidence("role terms in description", m, description) for m in overlap]

    sponsorship = detect_sponsorship(job)
    if sponsorship == "high":
        score += 5
        reasons.append("sponsors visas")
        posting = f"{job.title} {job.company} {job.raw_snapshot or ''}"
        signal = _find(posting, _SPONSOR_HIGH_SIGNALS)
        evidence.append(_evidence("sponsors visas", signal, posting) if signal else
                        {"reason": "sponsors visas", "term": "myvisajobs", "quote": job.url or job.source})
    elif sponsorship == "none" and require_sponsorship:
        return {"score": 0, "reasons": [], "reject_reason": "no sponsorship",
                "sponsorship_confidence": sponsorship, "scorer": "rules", "evidence": evidence,
                "eligibility": _eligibility(job, require_sponsorship, blocked=True)}

    # A posting that doesn't match the target role isn't a strong lead, however
    # well it matches on other axes — cap it below the high tier.
    if not role_match:
        score = min(score, 40)

    score = max(0, min(100, score))

    return {"score": score, "reasons": reasons, "reject_reason": None,
            "sponsorship_confidence": sponsorship, "scorer": "rules", "evidence": evidence,
            "eligibility": _eligibility(job, require_sponsorship, blocked=False)}


def score_job_llm(job: JobRecord, config, llm_client) -> dict:
    """Score a job using LLM. Falls back to score_job() on any error.

    The profile's hard filters (excluded keywords, required sponsorship) and the
    rule-based evidence and eligibility always apply: the LLM only ranks jobs
    those rules allow.
    """
    import json as _json

    rules = score_job(job, config)
    if rules["reject_reason"]:
        return rules
    profile = getattr(config, "profile", None)
    filters = getattr(config, "filters", None)
    roles = getattr(profile, "roles", []) if profile else []
    locations = getattr(profile, "locations", []) if profile else []
    remote_only = getattr(profile, "remote_only", False) if profile else False
    exclude_kw = getattr(filters, "exclude_keywords", []) if filters else []

    system = (
        "You are a job fit evaluator. Score the job 0-100 for this candidate. "
        "Return JSON only — no explanation, no markdown."
    )
    prompt = (
        f"## Candidate profile\n"
        f"Roles: {roles}\n"
        f"Locations: {locations}\n"
        f"Remote only: {remote_only}\n"
        f"Exclude keywords: {exclude_kw}\n\n"
        f"## Job\n"
        f"Title: {job.title}\n"
        f"Company: {job.company}\n"
        f"Location: {job.location}\n"
        f"Description: {(job.raw_snapshot or '')[:2000]}\n\n"
        'Return: {"score": int, "reasons": [str, ...], "reject_reason": str | null}'
    )

    try:
        raw = llm_client.ask(prompt, system=system, max_tokens=256)
        text = raw.strip()
        if "```" in text:
            text = text.split("```")[1]
            if text.startswith("json"):
                text = text[4:]
            text = text.strip().rstrip("`").strip()
        data = _json.loads(text)
        sponsorship = detect_sponsorship(job)
        return {
            "score": max(0, min(100, int(data.get("score", 0)))),
            "reasons": list(data.get("reasons", [])),
            "reject_reason": data.get("reject_reason"),
            "sponsorship_confidence": data.get("sponsorship_confidence", sponsorship),
            "scorer": "llm",
            "evidence": rules["evidence"],
            "eligibility": rules["eligibility"],
        }
    except Exception:
        return {**rules, "scorer": "rules_fallback"}
