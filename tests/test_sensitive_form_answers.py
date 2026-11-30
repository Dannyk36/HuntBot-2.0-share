"""Application answers about work authorization, sponsorship, salary, self-ID
and legal history must come from the candidate, never from a guess. Unknown
answers stay blank and are queued for human review."""
import json

import pytest
from unittest.mock import MagicMock

from huntbot2.apply.candidate import load_candidate_profile
from huntbot2.apply.external_apply import _fill_and_advance
from huntbot2.apply.form_filler import fill_form_with_llm

WORK_AUTH = "Are you legally authorized to work in the United States?"
SPONSORSHIP = "Will you now or in the future require visa sponsorship?"
SALARY = "Desired salary"
GENDER = "Gender"
FELONY = "Have you ever been convicted of a felony?"

FIELDS = [
    {"label": "Full name", "type": "text", "name": "full_name", "id": "", "options": None},
    {"label": WORK_AUTH, "type": "select-one", "name": "work_auth", "id": "", "options": ["Yes", "No"]},
    {"label": SPONSORSHIP, "type": "select-one", "name": "sponsorship", "id": "", "options": ["Yes", "No"]},
    {"label": SALARY, "type": "text", "name": "salary", "id": "", "options": None},
    {"label": GENDER, "type": "select-one", "name": "gender", "id": "",
     "options": ["Female", "Male", "Decline to self-identify"]},
    {"label": FELONY, "type": "select-one", "name": "felony", "id": "", "options": ["Yes", "No"]},
]

# What an over-eager model might return for every field.
LLM_GUESSES = {
    "Full name": "Alex Example",
    WORK_AUTH: "Yes",
    SPONSORSHIP: "No",
    SALARY: "90000",
    GENDER: "Decline to self-identify",
    FELONY: "No",
}

UNKNOWN_FACTS = {
    "full_name": "Alex Example",
    "authorized_to_work": None,
    "needs_sponsorship": None,
    "desired_salary": "",
    "desired_hourly_rate": "",
}


class _LLM:
    def __init__(self, answers: dict):
        self._answers = answers
        self.system = None
        self.prompt = None

    def ask(self, prompt, *, system=None, max_tokens=1024):
        self.prompt, self.system = prompt, system
        return json.dumps(self._answers)


def _page(fields=FIELDS):
    page = MagicMock()
    page.evaluate.return_value = fields
    # No "Next" button: multi-page ATS loops stop after the first page.
    page.locator.return_value.first.is_visible.return_value = False
    return page


def _write_candidate_profile(project_dir, extra_yaml: str = "") -> None:
    (project_dir / "config").mkdir(parents=True, exist_ok=True)
    (project_dir / "config" / "candidate_profile.yml").write_text(
        "personal:\n"
        "  first_name: Alex\n"
        "  last_name: Example\n"
        "  full_name: Alex Example\n"
        "contact:\n"
        "  email: alex@example.com\n"
        + extra_yaml
    )


# ── candidate profile: unstated facts stay unknown ───────────────────────────

def test_unstated_work_authorization_and_country_stay_unknown(tmp_path):
    _write_candidate_profile(tmp_path, "compensation:\n  desired_salary: null\n")

    profile = load_candidate_profile(tmp_path)

    assert profile["authorized_to_work"] is None
    assert profile["needs_sponsorship"] is None
    assert profile["country"] == ""
    assert profile["desired_salary"] == ""


def test_explicit_work_authorization_is_kept(tmp_path):
    _write_candidate_profile(
        tmp_path,
        "work_authorization:\n"
        "  legally_authorized_to_work_in_country: false\n"
        "  needs_sponsorship: true\n",
    )

    profile = load_candidate_profile(tmp_path)

    assert profile["authorized_to_work"] is False
    assert profile["needs_sponsorship"] is True


# ── form filling: sensitive guesses are withheld ─────────────────────────────

def test_guessed_sensitive_answers_are_withheld_when_profile_is_silent():
    page = _page()

    result = fill_form_with_llm(page, {"title": "QA Engineer"}, UNKNOWN_FACTS, _LLM(LLM_GUESSES))

    page.fill.assert_called_once_with('[name="full_name"]', "Alex Example")
    page.select_option.assert_not_called()
    assert result["fields_filled"] == 1
    assert result["skipped_labels"] == [WORK_AUTH, SPONSORSHIP, SALARY, GENDER, FELONY]
    assert result["answers"] == {"Full name": "Alex Example"}


def test_explicit_profile_facts_allow_answers_but_self_id_and_legal_history_never_guessed():
    facts = {**UNKNOWN_FACTS, "country": "United States", "authorized_to_work": True, "needs_sponsorship": False,
             "desired_salary": "90000"}
    page = _page()

    result = fill_form_with_llm(page, {"title": "QA Engineer"}, facts, _LLM(LLM_GUESSES))

    assert result["fields_filled"] == 4
    assert result["skipped_labels"] == [GENDER, FELONY]
    page.select_option.assert_any_call('[name="work_auth"]', label="Yes")
    page.select_option.assert_any_call('[name="sponsorship"]', label="No")
    page.fill.assert_any_call('[name="salary"]', "90000")


def test_saved_human_answers_still_fill_sensitive_fields():
    page = _page()

    result = fill_form_with_llm(
        page, {"title": "QA Engineer"}, UNKNOWN_FACTS, _LLM(LLM_GUESSES),
        learned_answers={GENDER: "Decline to self-identify"},
    )

    page.select_option.assert_called_once_with('[name="gender"]', label="Decline to self-identify")
    assert GENDER not in result["skipped_labels"]
    assert result["answers"][GENDER] == "Decline to self-identify"


def test_prompt_tells_model_to_leave_unknown_answers_empty():
    llm = _LLM({})

    fill_form_with_llm(_page(), {"title": "QA Engineer"}, UNKNOWN_FACTS, llm)

    assert "do not leave any blank" not in llm.system.lower()
    assert "empty string" in llm.system.lower()


def _single_answer(label, facts, *, options=None, model="Yes", learned=None):
    field = {"label": label, "type": "select-one" if options is not None else "text",
             "name": "answer", "id": "", "options": options}
    page = _page([field])
    result = fill_form_with_llm(page, {}, facts, _LLM({label: model}), learned_answers=learned)
    return page, result


@pytest.mark.parametrize("label,facts", [
    ("Desired annual salary", {"desired_hourly_rate": "45"}),
    ("Desired hourly rate", {"desired_salary": "90000"}),
    ("Expected compensation", {"desired_salary": "90000", "desired_hourly_rate": "45"}),
    ("Desired pay", {"desired_salary": "90000"}),
    ("Desired monthly salary", {"desired_salary": "90000"}),
    ("Desired annual salary or hourly rate", {"desired_salary": "90000", "desired_hourly_rate": "45"}),
])
def test_compensation_never_crosses_units_or_guesses_ambiguous_units(label, facts):
    page, result = _single_answer(label, facts, model="123456")
    assert result["answers"] == {}
    assert result["skipped_labels"] == [label]
    page.fill.assert_not_called()


@pytest.mark.parametrize("label,key,value", [
    ("Desired salary", "desired_salary", "90000"),
    ("Desired annual salary", "desired_salary", "90000"),
    ("Desired hourly rate", "desired_hourly_rate", "45"),
])
@pytest.mark.parametrize("model", ["123456", ""])
def test_compensation_uses_exact_stated_amount_not_model(label, key, value, model):
    page, result = _single_answer(label, {key: value}, model=model)
    assert result["answers"] == {label: value}
    page.fill.assert_called_once_with('[name="answer"]', value)


@pytest.mark.parametrize("label,key", [(WORK_AUTH, "authorized_to_work"), (SPONSORSHIP, "needs_sponsorship")])
@pytest.mark.parametrize("fact", [True, False])
@pytest.mark.parametrize("model", ["Yes", "No", ""])
def test_simple_boolean_answers_are_deterministic(label, key, fact, model):
    page, result = _single_answer(label, {key: fact, "country": "US"},
                                  options=["Yes", "No"], model=model)
    answer = "Yes" if fact else "No"
    assert result["answers"] == {label: answer}
    page.select_option.assert_called_once_with('[name="answer"]', label=answer)


@pytest.mark.parametrize("fact", [1, 0, "true", "false", "yes", "unknown", "maybe", None])
@pytest.mark.parametrize("label,key", [(WORK_AUTH, "authorized_to_work"), (SPONSORSHIP, "needs_sponsorship")])
def test_uncertain_or_non_boolean_facts_are_not_boolean_answers(label, key, fact):
    _, result = _single_answer(label, {key: fact, "country": "US"}, options=["Yes", "No"])
    assert result["answers"] == {}
    assert result["skipped_labels"] == [label]


@pytest.mark.parametrize("label,country", [
    (WORK_AUTH, ""), (WORK_AUTH, "Canada"),
    ("Are you legally authorized to work?", "US"),
    ("Are you legally authorized to work in Canada?", "US"),
    ("Are you legally authorized to work in the United States and Canada?", "US"),
    ("Are you legally authorized to work in the United States without sponsorship?", "US"),
    ("Are you not legally authorized to work in the United States?", "US"),
    ("Are you legally authorized to work in the United States and at least 18?", "US"),
    ("Are you free from sponsorship requirements?", "US"),
    ("Do you not require visa sponsorship?", "US"),
    ("What is your visa status?", "US"),
    ("Do you hold a work permit?", "US"),
    ("Do you require visa sponsorship in Canada?", "US"),
])
def test_ambiguous_scope_polarity_and_status_questions_are_withheld(label, country):
    _, result = _single_answer(label, {"authorized_to_work": True, "needs_sponsorship": True,
                                      "country": country}, options=["Yes", "No"])
    assert result["answers"] == {}
    assert result["skipped_labels"] == [label]


@pytest.mark.parametrize("options", [["Eligible", "Ineligible"], ["Yes, US citizen", "No"], ["Yes"], None])
def test_boolean_answer_requires_unambiguous_yes_no_options(options):
    _, result = _single_answer(WORK_AUTH, {"authorized_to_work": True, "country": "US"}, options=options)
    assert result["answers"] == {}


@pytest.mark.parametrize("label,answer", [(WORK_AUTH, "No"), (SPONSORSHIP, "Yes"),
                                         ("Expected compensation", "Negotiable")])
def test_saved_human_answer_overrides_profile_and_model(label, answer):
    _, result = _single_answer(label, {"authorized_to_work": True, "needs_sponsorship": False,
                                      "country": "US", "desired_salary": "90000"},
                               model="wrong", learned={label: answer})
    assert result["answers"] == {label: answer}


# ── external ATS pages queue withheld questions for review ──────────────────

def test_external_ats_withheld_questions_are_queued_for_review(tmp_path):
    job = {"id": 7, "title": "QA Engineer", "company": "Example Co"}

    filled, skipped = _fill_and_advance(
        _page(), job, UNKNOWN_FACTS, _LLM(LLM_GUESSES), "", "", {}, project_dir=tmp_path,
    )

    pending = json.loads((tmp_path / "data" / "pending_questions.json").read_text())
    assert filled == 1
    assert [q["label"] for q in pending] == skipped == [WORK_AUTH, SPONSORSHIP, SALARY, GENDER, FELONY]
    assert {q["job_id"] for q in pending} == {7}
