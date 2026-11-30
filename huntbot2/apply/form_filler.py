from __future__ import annotations

import json
import re

# These patterns identify sensitive categories, not permission to let a model
# answer them. Only narrowly recognized questions are resolved from exact facts.
_SENSITIVE_FIELDS: list[tuple[re.Pattern, tuple[str, ...] | None]] = [
    (re.compile(r"authori[sz](?:ed|ation) to work|work authori[sz]ation|eligib\w* to work"
                r"|right to work|work permit"), ("authorized_to_work",)),
    (re.compile(r"\bsponsor|\bvisa\b|\bh-?1b\b|immigration"), ("needs_sponsorship",)),
    (re.compile(r"salary|compensation|\bpay\b|hourly rate|\bwage"),
     ("desired_salary", "desired_hourly_rate")),
    (re.compile(r"\bcitizen|clearance|\bgender\b|\bsex\b|\brace\b|ethnic|hispanic|latin[oax]"
                r"|veteran|disabilit|sexual orientation|transgender|pronoun|convict|felony"
                r"|misdemeanor|criminal|date of birth|\bage\b"), None),
]


def _country(value) -> str:
    text = str(value or "").strip().lower().replace(".", "")
    return {
        "us": "us", "usa": "us", "united states": "us", "united states of america": "us",
        "ca": "ca", "canada": "ca", "uk": "uk", "united kingdom": "uk",
        "au": "au", "australia": "au",
    }.get(text, "")


def _sensitive_answer(field: dict, profile: dict) -> str | None:
    """None means ordinary field; empty means withhold for human review.

    Saved human answers bypass this resolver. No conversion, polarity inference,
    jurisdiction inference, truthiness coercion or model-generated facts here.
    """
    text = " ".join(field["label"].lower().strip().rstrip("?:").split())
    matches = [facts for pattern, facts in _SENSITIVE_FIELDS if pattern.search(text)]
    if not matches:
        return None
    if None in matches:
        return ""

    # Salary is the profile's salary fact, never an estimate from hourly pay.
    # Generic compensation/pay, other periods and multi-part labels are unknown.
    salary_keys = {
        "desired salary": "desired_salary",
        "desired annual salary": "desired_salary",
        "desired hourly rate": "desired_hourly_rate",
    }
    if text in salary_keys:
        value = profile.get(salary_keys[text])
        if value is None or isinstance(value, bool) or not str(value).strip():
            return ""
        answer = str(value)
        if field.get("type") in ("select", "select-one"):
            return answer if answer in (field.get("options") or []) else ""
        return answer if field.get("type") in ("text", "number", "textarea") else ""

    key = None
    auth = re.fullmatch(
        r"are you (?:legally )?authori[sz]ed to work in (?:the )?(.+)", text
    )
    if auth:
        jurisdiction = _country(auth.group(1))
        if jurisdiction and jurisdiction == _country(profile.get("country")):
            key = "authorized_to_work"
    elif re.fullmatch(
        r"(?:do|will) you (?:now or in the future )?(?:need|require) (?:visa )?sponsorship"
        r"(?: now or in the future)?", text
    ):
        key = "needs_sponsorship"

    fact = profile.get(key) if key else None
    if type(fact) is not bool:
        return ""
    # Never select a qualified answer (e.g. 'Yes, citizen') from a boolean,
    # or check a radio/checkbox whose value/polarity is not captured here.
    options = field.get("options") or []
    if field.get("type") not in ("select", "select-one") or len(options) != 2:
        return ""
    normalized = {str(option).strip().lower(): option for option in options}
    if set(normalized) != {"yes", "no"}:
        return ""
    return normalized["yes" if fact else "no"]


def fill_form_with_llm(
    page,
    job: dict,
    profile: dict,
    llm_client,
    *,
    profile_yaml: str = "",
    master_resume: str = "",
    learned_answers: dict | None = None,
) -> dict:
    """
    Read visible form fields on page, ask LLM for best answers, fill them in.
    Returns {fields_filled, fields_skipped, skipped_labels, answers}.
    Never clicks submit — caller decides based on submit policy.

    profile_yaml: full raw YAML text from candidate_profile.yml (richer than the flat dict)
    master_resume: full text of master_resume.md for experience/skills context
    """
    fields: list[dict] = page.evaluate("""() => {
        const els = [];
        for (const el of document.querySelectorAll(
            'input:not([type=hidden]):not([type=submit]):not([type=button]):not([type=reset]), select, textarea'
        )) {
            const rect = el.getBoundingClientRect();
            if (rect.width <= 0 || rect.height <= 0) continue;
            const label = (el.labels && el.labels[0] && el.labels[0].textContent.trim())
                || el.placeholder || el.getAttribute('aria-label') || el.name || el.id || '';
            if (!label) continue;
            const options = el.tagName === 'SELECT'
                ? Array.from(el.options).map(o => o.text.trim())
                : null;
            els.push({label, type: el.type || el.tagName.toLowerCase(),
                       name: el.name || '', id: el.id || '', options});
        }
        return els;
    }""")

    if not fields:
        return {"fields_filled": 0, "fields_skipped": 0, "skipped_labels": [], "answers": {}}

    # Pre-fill from saved learned answers — these take priority over LLM
    known: dict[str, str] = dict(learned_answers or {})

    fields_desc = "\n".join(
        f"- {f['label']} ({f['type']})"
        + (f": options={f['options']}" if f["options"] else "")
        for f in fields
    )

    context_parts = [
        f"Job: {job.get('title', '')} at {job.get('company', '')} — {job.get('location', '')}",
    ]
    if profile_yaml:
        context_parts.append(f"CANDIDATE PROFILE (full YAML):\n{profile_yaml}")
    elif profile:
        context_parts.append(f"CANDIDATE PROFILE:\n{json.dumps(profile, indent=2)}")
    if master_resume:
        context_parts.append(f"CANDIDATE RESUME:\n{master_resume[:3000]}")

    system = (
        "You are an expert job application assistant filling out online application forms "
        "for the candidate described in the supplied profile and resume. "
        "Answer only from facts stated in that profile and resume. "
        "For questions about years of experience, calculate from the employment history. "
        "For salary questions, use the compensation values in the profile. "
        "For yes/no authorization questions, use the work_authorization section. "
        "If the profile and resume do not state an answer, use an empty string for that "
        "field — never guess work authorization, sponsorship, citizenship, salary, "
        "demographic or legal-history answers. "
        "Return ONLY valid JSON — no explanation, no markdown fences."
    )
    prompt = (
        "\n\n".join(context_parts)
        + f"\n\nFORM FIELDS TO FILL:\n{fields_desc}\n\n"
        + "Return a JSON object with every field label as a key and the answer as the value "
        + "(an empty string when the profile and resume do not state it).\n"
        + json.dumps({f["label"]: "" for f in fields}, indent=2)
    )

    llm_answers: dict = {}
    if llm_client is not None:
        try:
            from huntbot2.llm.parsing import extract_json_text
            raw = llm_client.ask(prompt, system=system, max_tokens=1500)
            llm_answers = json.loads(extract_json_text(raw))
        except Exception:
            llm_answers = {}

    # Saved human answers win even over explicit profile facts. Otherwise,
    # derive sensitive answers ourselves, including when the model left blank.
    answers = {**llm_answers, **known}
    for field in fields:
        label = field["label"]
        if label in known:
            continue
        resolved = _sensitive_answer(field, profile or {})
        if resolved is not None:
            answers.pop(label, None)
            if resolved:
                answers[label] = resolved

    filled = 0
    skipped = 0
    skipped_labels: list[str] = []

    for field in fields:
        label = field.get("label", "")
        value = answers.get(label, "")

        # Skip fields the LLM left blank
        if not str(value).strip():
            skipped += 1
            skipped_labels.append(label)
            continue

        selector = f'[name="{field["name"]}"]' if field.get("name") else f'#{field["id"]}'
        try:
            ftype = field.get("type", "text")
            if ftype in ("text", "email", "tel", "number", "password", "search", "url", "textarea"):
                page.fill(selector, str(value))
                filled += 1
            elif ftype in ("select-one", "select"):
                page.select_option(selector, label=str(value))
                filled += 1
            elif ftype in ("checkbox", "radio"):
                if value and str(value).lower() not in ("false", "no", "0"):
                    page.check(selector)
                filled += 1
            else:
                skipped += 1
                skipped_labels.append(label)
        except Exception:
            skipped += 1
            skipped_labels.append(label)

    return {
        "fields_filled": filled,
        "fields_skipped": skipped,
        "skipped_labels": skipped_labels,
        "answers": answers,
    }
