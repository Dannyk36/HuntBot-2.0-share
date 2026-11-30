"""Scores must be explainable from the posting itself: every reason carries a
verbatim quote, hiring restrictions the profile does not settle are flagged
for review, and the profile's hard filters bind the LLM scorer too."""
import sqlite3
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from huntbot2.automation.pipeline import _stage_score
from huntbot2.cli.main import app
from huntbot2.db.schema import init_db
from huntbot2.discovery.models import JobRecord
from huntbot2.scoring.engine import score_job, score_job_llm
from huntbot2.scoring.export import export_shortlist_markdown

LLM_FIT = '{"score": 95, "reasons": ["great fit"], "reject_reason": null}'
CITIZENS_ONLY = "Data analyst role. Applicants must be US citizens with an active security clearance."


class _LLM:
    def __init__(self, text: str):
        self.text = text

    def ask(self, *args, **kwargs) -> str:
        return self.text


def _config(require_sponsorship=None):
    return SimpleNamespace(
        profile=SimpleNamespace(roles=["data analyst"], locations=["remote", "phoenix, az"]),
        filters=SimpleNamespace(exclude_keywords=["senior"], require_sponsorship=require_sponsorship),
    )


def _job(title="Data Analyst", location="Remote", raw_snapshot=None):
    return JobRecord(source="test", title=title, company="Example Co", location=location,
                     url="https://jobs.example.com/1", raw_snapshot=raw_snapshot)


# ── evidence ─────────────────────────────────────────────────────────────────

def test_every_reason_comes_with_a_verbatim_quote_from_the_posting():
    job = _job(location="Phoenix, AZ", raw_snapshot="Join us. We need a data analyst with SQL.")

    result = score_job(job, _config())

    assert result["reasons"] == ["role keyword match", "location match", "role terms in description"]
    assert result["evidence"] == [
        {"reason": "role keyword match", "term": "data analyst", "quote": "Data Analyst"},
        {"reason": "location match", "term": "phoenix, az", "quote": "Phoenix, AZ"},
        {"reason": "role terms in description", "term": "data analyst",
         "quote": "Join us. We need a data analyst with SQL."},
    ]


# ── eligibility ──────────────────────────────────────────────────────────────

def test_citizenship_and_clearance_requirements_are_flagged_without_changing_the_score():
    flagged = score_job(_job(raw_snapshot=CITIZENS_ONLY), _config())
    plain = score_job(_job(raw_snapshot="Data analyst role."), _config())

    assert flagged["eligibility"]["status"] == "needs_review"
    assert [s["term"] for s in flagged["eligibility"]["signals"]] == ["us citizen", "security clearance"]
    assert "Applicants must be US citizens" in flagged["eligibility"]["signals"][0]["quote"]
    assert flagged["score"] == plain["score"]
    assert plain["eligibility"] == {"status": "clear", "signals": []}


@pytest.mark.parametrize(
    ("require_sponsorship", "status", "reject_reason"),
    [(None, "needs_review", None), (False, "clear", None), (True, "blocked", "no sponsorship")],
)
def test_no_sponsorship_postings_are_settled_only_by_an_explicit_profile_answer(
    require_sponsorship, status, reject_reason
):
    result = score_job(_job(raw_snapshot="We cannot sponsor visas for this role."), _config(require_sponsorship))

    assert result["eligibility"]["status"] == status
    assert result["eligibility"]["signals"][0]["term"] == "cannot sponsor"
    assert result["reject_reason"] == reject_reason


@pytest.mark.parametrize("raw_snapshot", [None, "{}"])
def test_eligibility_is_unknown_when_there_is_no_posting_text(raw_snapshot):
    assert score_job(_job(raw_snapshot=raw_snapshot), _config())["eligibility"]["status"] == "unknown"


# ── LLM scorer is bound by the same rules ────────────────────────────────────

def test_llm_score_cannot_overrule_excluded_keywords():
    result = score_job_llm(_job(title="Senior Data Analyst"), _config(), _LLM(LLM_FIT))

    assert result["reject_reason"] == "excluded keyword"
    assert result["score"] == 0


@pytest.mark.parametrize("scorer", [score_job, score_job_llm])
@pytest.mark.parametrize("posting", [None, "Data analyst role."])
def test_excluded_keywords_always_block_eligibility(scorer, posting):
    job = _job(title="Senior Data Analyst", raw_snapshot=posting)
    result = (scorer(job, _config(), _LLM(LLM_FIT)) if scorer is score_job_llm
              else scorer(job, _config()))
    assert result["score"] == 0
    assert result["reject_reason"] == "excluded keyword"
    assert result["eligibility"]["status"] == "blocked"


def test_llm_score_cannot_overrule_required_sponsorship():
    job = _job(raw_snapshot="We cannot sponsor visas for this role.")

    result = score_job_llm(job, _config(require_sponsorship=True), _LLM(LLM_FIT))

    assert result["reject_reason"] == "no sponsorship"
    assert result["eligibility"]["status"] == "blocked"


def test_results_say_which_scorer_produced_them():
    assert score_job(_job(), _config())["scorer"] == "rules"
    assert score_job_llm(_job(), _config(), _LLM(LLM_FIT))["scorer"] == "llm"
    assert score_job_llm(_job(), _config(), _LLM("not json"))["scorer"] == "rules_fallback"


def test_llm_scored_jobs_keep_rule_based_evidence_and_eligibility():
    result = score_job_llm(_job(raw_snapshot=CITIZENS_ONLY), _config(), _LLM(LLM_FIT))

    assert result["score"] == 95
    assert result["eligibility"]["status"] == "needs_review"
    assert {"reason": "role keyword match", "term": "data analyst", "quote": "Data Analyst"} in result["evidence"]


# ── review-ready shortlist ───────────────────────────────────────────────────

def test_shortlist_shows_eligibility_and_evidence_without_breaking_the_table(tmp_path):
    out = export_shortlist_markdown(tmp_path, rows=[{
        "score": 80, "title": "Data Analyst", "company": "Example Co", "location": "Remote | US",
        "url": "https://jobs.example.com/1", "reasons": ["role keyword match"],
        "evidence": [{"reason": "role keyword match", "term": "data analyst", "quote": "Data Analyst"}],
        "eligibility": {"status": "needs_review",
                        "signals": [{"term": "us citizen", "quote": "Applicants must be US citizens."}]},
    }])

    header, _, row = out.read_text().splitlines()
    assert "| Eligibility | Evidence |" in header
    assert row.count("|") - row.count("\\|") == header.count("|")  # escaped pipes add no columns
    assert 'needs_review: "Applicants must be US citizens."' in row
    assert 'role keyword match: "Data Analyst"' in row


def _project_with_job(root, raw_snapshot: str):
    (root / "config").mkdir(parents=True, exist_ok=True)
    (root / "config" / "profile.yml").write_text("profile:\n  roles: [data analyst]\n  locations: [remote]\n")
    db = root / "data" / "huntbot2.db"
    init_db(db)
    conn = sqlite3.connect(db)
    conn.execute(
        "INSERT INTO jobs (source, title, company, location, url, created_at, dedup_key, raw_snapshot)"
        " VALUES (?,?,?,?,?,?,?,?)",
        ("test", "Data Analyst", "Example Co", "Remote", "https://jobs.example.com/1",
         datetime.now(UTC).isoformat(), "example-1", raw_snapshot),
    )
    conn.commit()
    conn.close()


def test_score_stage_shortlist_flags_jobs_that_need_review(tmp_path):
    _project_with_job(tmp_path, CITIZENS_ONLY)

    result = _stage_score(tmp_path, "headless", True)

    text = open(result["shortlist_path"]).read()
    assert "needs_review" in text and "Applicants must be US citizens" in text


def test_shortlist_cli_flags_jobs_that_need_review(tmp_path):
    _project_with_job(tmp_path, CITIZENS_ONLY)

    out = CliRunner().invoke(app, ["shortlist", "--project-dir", str(tmp_path)])

    path = out.stdout.split("Exported shortlist:", 1)[1].strip()
    assert "needs_review" in open(path).read()
