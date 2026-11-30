"""Tailored documents may only restate what the candidate's own resume says.

No invented placeholder resume, and LLM output that introduces numbers, emails
or URLs found in no source is replaced by the template draft, with the reason
recorded in the artifact metadata for review."""
import json
import sqlite3
from datetime import UTC, datetime

import pytest

from huntbot2.automation.pipeline import _stage_tailor
from huntbot2.db.schema import init_db
from huntbot2.tailoring.cover import generate_cover_note
from huntbot2.tailoring.grounding import unsupported_claims

MASTER_RESUME = (
    "# Alex Example\n"
    "alex@example.com\n\n"
    "## Experience\n"
    "- QA Engineer, Example Corp (2021-2024): cut regression runtime from 6 hours to 2 hours.\n"
    "- Led a test team of 4 engineers.\n"
)
DESCRIPTION = "Own regression testing for a payments API. 3+ years of test automation required."


# ── unsupported_claims ───────────────────────────────────────────────────────

def test_numbers_missing_from_every_source_are_flagged():
    text = "Cut regression runtime by 67% while leading 4 engineers since 2021."
    assert unsupported_claims(text, [MASTER_RESUME]) == ["67%"]


def test_reformatted_source_numbers_are_supported():
    text = "1. Managed a $1,200,000 budget, about 40% of spend, over 3.50 years."
    sources = ["Owned a budget of 1200000 dollars (40 percent of spend) for 3.5 years."]
    assert unsupported_claims(text, sources) == []


def test_invented_contact_details_are_flagged():
    text = "Contact: alex.sample@example.com | https://portfolio.example.com/alex | alex@example.com"
    assert unsupported_claims(text, [MASTER_RESUME]) == ["alex.sample@example.com",
                                                         "https://portfolio.example.com/alex"]


# ── template cover note ─────────────────────────────────────────────────────

def test_template_cover_note_makes_no_unverified_claims_about_the_candidate():
    note = generate_cover_note({"title": "QA Engineer", "company": "Example Co", "location": "Remote"},
                               ["qa engineer"])
    assert "QA Engineer" in note and "Example Co" in note and "qa engineer" in note
    assert "background aligns" not in note
    assert "measurable outcomes" not in note


# ── tailor stage ─────────────────────────────────────────────────────────────

class _TailorLLM:
    """Answers the resume and cover prompts with fixed texts."""

    def __init__(self, resume: str, cover: str):
        self.resume, self.cover = resume, cover

    def ask(self, prompt, *, system=None, max_tokens=1024):
        return self.resume if "resume writer" in (system or "") else self.cover


GROUNDED_RESUME = MASTER_RESUME + "\n## Focus\n- Regression testing at Example Corp, 2021-2024.\n"
GROUNDED_COVER = "Dear Example Co team, I cut regression runtime from 6 hours to 2 hours at Example Corp."


@pytest.fixture
def project(tmp_path, monkeypatch):
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "profile.yml").write_text("profile:\n  roles: [qa engineer]\n  locations: [remote]\n")
    (tmp_path / "config" / "master_resume.md").write_text(MASTER_RESUME)
    db = tmp_path / "data" / "huntbot2.db"
    init_db(db)
    conn = sqlite3.connect(db)
    conn.execute(
        "INSERT INTO jobs (source, title, company, location, url, created_at, dedup_key, status, score,"
        " score_reasons_json, description) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        ("test", "QA Engineer", "Example Co", "Remote", "https://jobs.example.com/qa-1",
         datetime.now(UTC).isoformat(), "example-qa-1", "scored", 80, "[]", DESCRIPTION),
    )
    conn.commit()
    conn.close()

    rendered: dict[str, str] = {}

    def fake_render(kind):
        def _render(text, output_path):
            rendered[kind] = text
            output_path.write_text(text)
            return output_path
        return _render

    # PDF rendering launches Chromium; capture the document text instead.
    monkeypatch.setattr("huntbot2.tailoring.pdf.render_resume_to_pdf", fake_render("resume"))
    monkeypatch.setattr("huntbot2.tailoring.pdf.render_cover_to_pdf", fake_render("cover"))
    monkeypatch.setattr("huntbot2.tailoring.docx_renderer.tailor_resume_to_pdf",
                        lambda *a, **k: rendered.setdefault("docx_resume", "rendered"))
    monkeypatch.setattr("huntbot2.tailoring.docx_renderer.fill_cover_to_pdf",
                        lambda *a, **k: rendered.setdefault("docx_cover", "rendered"))
    return tmp_path, db, rendered


def _artifact_meta(db) -> dict[str, dict]:
    conn = sqlite3.connect(db)
    try:
        return {kind: json.loads(meta) for kind, meta in conn.execute("SELECT kind, meta_json FROM artifacts")}
    finally:
        conn.close()


def _job_status(db) -> str:
    conn = sqlite3.connect(db)
    try:
        return conn.execute("SELECT status FROM jobs").fetchone()[0]
    finally:
        conn.close()


def test_tailoring_without_master_resume_refuses_instead_of_inventing_one(project):
    root, db, rendered = project
    (root / "config" / "master_resume.md").unlink()

    with pytest.raises(RuntimeError, match="master_resume.md"):
        _stage_tailor(root, "headless", True)

    assert rendered == {}
    assert _artifact_meta(db) == {}
    assert _job_status(db) == "scored"


def test_llm_tailoring_without_master_resume_refuses_even_with_docx_templates(project):
    root, db, rendered = project
    (root / "config" / "master_resume.md").unlink()
    for name in ("cover_letter_template.docx", "resume_template.docx"):
        (root / "config" / name).write_bytes(b"placeholder")

    with pytest.raises(RuntimeError, match="master_resume.md"):
        _stage_tailor(root, "headless", True, llm_client=_TailorLLM(GROUNDED_RESUME, GROUNDED_COVER))

    assert rendered == {}


def test_docx_templates_without_llm_still_tailor_without_master_resume(project):
    root, db, rendered = project
    (root / "config" / "master_resume.md").unlink()
    for name in ("cover_letter_template.docx", "resume_template.docx"):
        (root / "config" / name).write_bytes(b"placeholder")

    assert _stage_tailor(root, "headless", True)["tailored_count"] == 1
    assert set(rendered) == {"docx_resume", "docx_cover"}


def test_llm_resume_with_invented_metric_falls_back_to_master_resume(project):
    root, db, rendered = project
    invented = GROUNDED_RESUME + "- Increased release velocity by 40%.\n"

    _stage_tailor(root, "headless", True, llm_client=_TailorLLM(invented, GROUNDED_COVER))

    assert "40%" not in rendered["resume"]
    assert rendered["resume"].startswith(MASTER_RESUME.rstrip())
    assert _artifact_meta(db)["resume"]["grounding"] == {
        "generator": "template_fallback", "unsupported_claims": ["40%"],
    }


def test_grounded_llm_documents_are_used_and_marked_checked(project):
    root, db, rendered = project

    _stage_tailor(root, "headless", True, llm_client=_TailorLLM(GROUNDED_RESUME, GROUNDED_COVER))

    assert rendered == {"resume": GROUNDED_RESUME, "cover": GROUNDED_COVER}
    meta = _artifact_meta(db)
    assert meta["resume"]["grounding"] == {"generator": "llm", "unsupported_claims": []}
    assert meta["cover"]["grounding"] == {"generator": "llm", "unsupported_claims": []}


def test_llm_cover_with_invented_metric_falls_back_to_template_note(project):
    root, db, rendered = project
    invented_cover = GROUNDED_COVER + " I also boosted conversion by 25%."

    _stage_tailor(root, "headless", True, llm_client=_TailorLLM(GROUNDED_RESUME, invented_cover))

    assert rendered["cover"] == generate_cover_note(
        {"title": "QA Engineer", "company": "Example Co", "location": "Remote"}, ["qa engineer"])
    assert _artifact_meta(db)["cover"]["grounding"] == {
        "generator": "template_fallback", "unsupported_claims": ["25%"],
    }


# ── tailor-demo CLI ──────────────────────────────────────────────────────────

def _run_tailor_demo(root) -> str:
    from typer.testing import CliRunner

    from huntbot2.cli.main import app

    (root / "config").mkdir(parents=True, exist_ok=True)
    (root / "config" / "profile.yml").write_text("profile:\n  roles: [qa engineer]\n  locations: [remote]\n")
    db = root / "data" / "huntbot2.db"
    init_db(db)
    conn = sqlite3.connect(db)
    conn.execute(
        "INSERT INTO jobs (source, title, company, location, url, created_at, dedup_key) VALUES (?,?,?,?,?,?,?)",
        ("test", "QA Engineer", "Example Co", "Remote", "https://jobs.example.com/qa-1",
         datetime.now(UTC).isoformat(), "example-qa-1"),
    )
    conn.commit()
    conn.close()

    assert CliRunner().invoke(app, ["tailor-demo", "--project-dir", str(root)]).exit_code == 0
    conn = sqlite3.connect(db)
    try:
        (path,) = conn.execute("SELECT path FROM artifacts WHERE kind='resume'").fetchone()
    finally:
        conn.close()
    from pathlib import Path
    return Path(path).read_text()


def test_tailor_demo_uses_the_projects_master_resume(tmp_path):
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "master_resume.md").write_text(MASTER_RESUME)

    assert _run_tailor_demo(tmp_path).startswith(MASTER_RESUME.rstrip())


def test_tailor_demo_without_master_resume_invents_no_experience(tmp_path):
    resume = _run_tailor_demo(tmp_path)

    assert "Built reliable automation systems" not in resume
    assert "master_resume.md" in resume  # tells the user where their real resume goes
