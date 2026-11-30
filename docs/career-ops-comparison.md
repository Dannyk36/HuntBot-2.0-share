# Career Ops comparison: evaluation, qualification and tailoring

This note compares HuntBot's scoring, eligibility and document-tailoring process
with the reusable process in Career Ops (an open-source, agent-driven job-search
toolkit), records the gaps that were closed in this change, and lists what was
deferred.

Only Career Ops' **system layer** was reviewed — files its `DATA_CONTRACT.md`
classifies as generic and auto-updatable: `DATA_CONTRACT.md`, `CLAUDE.md`,
`modes/_shared.md`, `modes/oferta.md` (evaluation), `modes/pdf.md` (CV
tailoring), `modes/apply.md`, `modes/auto-pipeline.md`, `batch/batch-prompt.md`,
`docs/ARCHITECTURE.md`, `templates/states.yml`, `cv-sync-check.mjs` and
`verify-pipeline.mjs` (committed versions). No user-layer file (CV, profile,
reports, tracker, story bank) was read, and no Career Ops narrative or identity
was copied. Career Ops paths below are relative to that repository; HuntBot paths
are relative to this one.

## What each project does

| Practice | Career Ops (system layer) | HuntBot before this change |
|---|---|---|
| Evidence for a match | Every JD requirement is mapped to exact CV lines; "Cite exact lines from CV when matching" (`modes/oferta.md` block B, `modes/_shared.md` ALWAYS #3). | `huntbot2/scoring/engine.py` returned reason labels such as `"role keyword match"` with no indication of what matched where. LLM reasons were stored verbatim; a failed LLM call silently fell back to rules. |
| Blockers vs. nice-to-haves | Gaps are classified as hard blocker or nice-to-have with a mitigation (`modes/oferta.md` block B). | Only `filters.require_sponsorship: true` could reject a no-sponsorship posting. Citizenship or clearance requirements were invisible, and the LLM scorer could override excluded keywords and the sponsorship filter. |
| Never invent | "NEVER invent experience or metrics" (`modes/_shared.md`); keyword injection only rephrases real experience (`modes/pdf.md`); "if there is no data, say so instead of inventing" (`modes/oferta.md` block D); `cv-sync-check.mjs` flags hard-coded metrics in prompts. | With no `config/master_resume.md`, the pipeline and `tailor-demo` rendered an invented resume bullet. The template cover note claimed the target roles as the candidate's background. LLM resumes/letters were never checked. The form filler told the model to "Answer EVERY field" with "the most reasonable answer", and `load_candidate_profile` defaulted to *authorized to work*, *no sponsorship needed* and country *United States* when the profile was silent. |
| Review-ready artifacts | One report per offer with score, URL and verification status (`**Verification:** unconfirmed (batch mode)` in `CLAUDE.md`), canonical tracker states (`templates/states.yml`), integrity checks (`verify-pipeline.mjs`). | Run digests, observability JSON and artifact provenance hashes exist; the shortlist table had score, title, company, location, URL and reason labels only. |
| Human gate before submit | "NEVER submit an application without the user reviewing it first" (`CLAUDE.md`, Ethical Use). | Submit policy, submit token and the web checkpoint (see README). Unchanged here. |
| Low-fit discouragement | Recommend against applying below 4.0/5 (`CLAUDE.md`). | `HUNTBOT2_MIN_SCORE` gates tailoring. Unchanged. |
| Personal vs. system data | `DATA_CONTRACT.md` separates user and system layers. | `.gitignore` keeps candidate profile, resume and templates out; the shipped profile is fictional. Unchanged. |

## Gaps selected and what changed

The three largest gaps were all places where HuntBot could put a statement in
front of an employer that the candidate never made, or hide why a job was
ranked. Each was fixed narrowly, with existing public functions keeping their
signatures and no new configuration.

### 1. Sensitive application answers fail closed

- `huntbot2/apply/candidate.py`: unstated work authorization and sponsorship
  stay `None`, an unstated country stays empty, and a null salary is no longer
  the string `"None"`.
- `huntbot2/apply/form_filler.py`: saved human answers take precedence. Only
  recognized simple positive authorization/sponsorship questions with actual
  boolean facts and unqualified Yes/No options are answered deterministically;
  authorization also requires an explicit matching country. Ambiguous scope,
  polarity, multi-part questions and generic visa status stay blank. Recognized
  salary/hourly labels use only the exact corresponding amount, never conversions
  or model estimates; generic compensation stays blank. Citizenship, clearance,
  self-identification, age and criminal history require saved human answers.
  The prompt asks for empty strings instead of guesses.
- `huntbot2/apply/external_apply.py`: fields left blank on external ATS pages
  are queued as pending questions, as Easy Apply already did, so a person
  answers them once and future runs reuse the saved answer.

### 2. Non-DOCX pipeline drafts receive numeric/contact-token checks (not fact verification)

- `huntbot2/automation/pipeline.py`: no invented placeholder resume. Tailoring
  refuses with a clear error when `config/master_resume.md` is missing, unless
  the candidate's own docx templates are rendered without an LLM.
- New `huntbot2/tailoring/grounding.py`: `unsupported_claims()` lists numbers,
  emails and URLs in generated text that appear in no source document.
- In the non-DOCX pipeline only, LLM resumes are token-checked against the
  master resume and job title, company and location. LLM cover letters are also
  token-checked against the job description and the letter date. These checks
  do not verify semantic claims. If a document fails the check, the template draft is used
  instead. The artifact metadata records `grounding.generator` (`llm`,
  `template` or `template_fallback`) and the unsupported tokens for review.
- `huntbot2/tailoring/cover.py`: the template note restates only the posting
  and the roles being targeted. `tailor-demo` (`huntbot2/cli/main.py`) uses the
  project's resume, or a placeholder that makes no claims.

### 3. Scores carry evidence and eligibility; profile filters bind the LLM

- `huntbot2/scoring/engine.py`: `score_job` adds `evidence` (one entry per
  reason: reason, matched profile term and a verbatim quote from the posting),
  `eligibility` and `scorer`. Scores and reason labels are unchanged.
- `eligibility.status` is `blocked` (a profile filter rejects the job),
  `needs_review` (the posting restricts who can be hired and the profile does
  not settle it — citizenship and clearance always, "no sponsorship" unless
  `filters.require_sponsorship` is `false`), `clear` or `unknown` (no posting
  text to check). Each restriction is quoted.
- `score_job_llm` applies the rule-based hard filters first, so the LLM can no
  longer rescue a job with an excluded keyword or a refused sponsorship. Its
  result keeps the rule-based evidence and eligibility and reports `scorer` as
  `llm` or `rules_fallback`. This evidence explains rule matches only; it does
  not verify the separate LLM-generated reasons or candidate qualifications.
- `huntbot2/scoring/export.py`: shortlists gain *Eligibility* and *Evidence*
  columns, and table cells are escaped, so posting text containing `|` no
  longer breaks the table. Both the score stage and the `shortlist` CLI fill
  them.

## Test isolation (prerequisite)

The known baseline of 222 passed / 7 failed came from shared state leaking between tests:

- Calendar run-now writes `HUNTBOT2_LIVE_DISCOVER=true`, `HUNTBOT2_PORTALS`,
  `HUNTBOT2_SUBMIT_POLICY` and `HUNTBOT2_APPLY_BATCH_SIZE` straight into
  `os.environ`, and settings writes are mirrored there by design. Later
  pipeline tests then attempted live discovery. A root `conftest.py` fixture
  now restores `os.environ` and `env_store._ENV_PATH` after every test.
- Several passing tests attempted real network or browser access, with the
  error swallowed by the code under test: LinkedIn URL validation in the tailor
  stage, the provider key check, the Playwright browser probe, add-url, and a
  background pipeline run against the checkout's own `data/` directory. Each
  test is now stubbed at its own boundary: an offline `httpx.get` fixture, a
  canned 401 response, Playwright marked unavailable, `_add_url_via_playwright`
  and `_repo_root` patched. Nothing is skipped or marked xfail, and no
  production bypass was added.

`scripts/run_isolated_tests.py --python PATH/TO/python [--workspace DIR]` copies
the package, tests, fixtures and example profile into a temporary sandbox. It
runs pytest with a cleared environment and an audit hook that blocks sockets,
DNS lookups, subprocesses and writes outside the sandbox. The hook also treats
the staged source as read-only and refuses imports from any other copy of
`huntbot2`. Every blocked attempt is reported per test and fails the run.

Historical baseline: **222 passed / 7 failed**, plus 13 blocked network/browser
attempts. After isolation fixes, the existing 229 tests passed. The preliminary
implementation had 262 passing tests before independent review.

**Final post-review verification: 333 passed, 0 failed, 0 isolation violations.**
Compilation and the runner's self-checks passed. Post-review regressions cover
contradictory model answers, annual/hourly separation, ambiguous sensitive
questions, blocked eligibility reporting and staging protections. Audit hooks
are cooperative-test guardrails, **not an OS security sandbox**.

## Deferred

- **Docx template path** (`huntbot2/tailoring/docx_renderer.py`): the
  LLM-written summary and cover placeholders are not yet grounding-checked.
- **Gating on eligibility**: `needs_review` is shown in the results and the
  shortlist but does not stop tailoring or applying. Blocking would change
  which jobs flow through by default, so that decision is left to the owner.
- **Persistence and UI**: evidence and eligibility are not stored in the
  database or shown in the dashboard.
- **Prompt input**: tailoring passes `score_reasons_json` reason labels to the
  LLM as "skills to emphasize" (`score_keywords`); evidence terms would be the
  better input.
- **Run-now side effects**: calendar/schedule run-now changes process-wide
  settings that outlive the run (the README already warns about submit policy).
- **Mismatched roots**: the web master-resume editor honours
  `HUNTBOT2_DATA_ROOT`, but the pipeline reads `config/` under the app's
  project root. When they differ, tailoring now stops with a clear error where
  it used to invent a resume.
- **Not ported**: Career Ops' full per-offer report (role summary, level
  strategy, comp research, interview stories), which depends on LLM and web
  research.

## Validation limits

- `unsupported_claims` checks numbers, emails and URLs only. Qualitative claims
  (skills, titles, employers) are not verified, a cover letter may repeat a
  number that appears in the posting, and reformatted numbers (for example
  "1.2M" for "1,200,000") are flagged, which falls back to the template draft.
- Sensitive-field detection matches field labels against fixed patterns, so
  unusual wording can slip through. Eligibility detection uses fixed English
  phrases.
- All tests are offline unit and integration tests with fake pages, fake LLM
  clients and stubbed PDF rendering. Browser automation, LLM providers,
  LibreOffice conversion, live job sites and real submissions were **not**
  exercised, and none of this is a claim of live or browser-tested operation.
