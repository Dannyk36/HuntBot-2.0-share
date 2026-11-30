"""Check generated application documents against the candidate's own text.

A tailored resume or cover letter may rephrase the candidate's experience, but
every verifiable detail it states — numbers (metrics, dates, counts), email
addresses and URLs — must already appear in one of the source documents.
"""
from __future__ import annotations

import re

_LIST_MARKER = re.compile(r"(?m)^\s*\d+[.)]\s+")
_CONTACT = re.compile(r"https?://[^\s|<>()\"']+|[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_NUMBER = re.compile(r"\$?\d+(?:,\d{3})*(?:\.\d+)?%?")


def _contacts(text: str) -> list[str]:
    return [m.group(0).rstrip(".,;:") for m in _CONTACT.finditer(text)]


def _number_value(token: str) -> str:
    whole, _, frac = token.strip("$%").replace(",", "").partition(".")
    frac = frac.rstrip("0")
    return str(int(whole)) + (f".{frac}" if frac else "")


def unsupported_claims(text: str, sources: list[str]) -> list[str]:
    """Numbers, emails and URLs in ``text`` that appear in none of ``sources``.

    Numbers compare by value ("1,200" matches "1200", "40%" matches "40
    percent"); ordered-list markers are ignored. Tokens are returned in order of
    first appearance, without duplicates.
    """
    source_text = _LIST_MARKER.sub("", "\n".join(s for s in sources if s))
    known_contacts = {c.lower() for c in _contacts(source_text)}
    known_numbers = {_number_value(n) for n in _NUMBER.findall(_CONTACT.sub(" ", source_text))}

    body = _LIST_MARKER.sub("", text or "")
    found = [c for c in _contacts(body) if c.lower() not in known_contacts]
    found += [n for n in _NUMBER.findall(_CONTACT.sub(" ", body)) if _number_value(n) not in known_numbers]
    return list(dict.fromkeys(found))
