#!/usr/bin/env python3
"""Run the HuntBot test suite with local-only audit-hook guardrails.

The launcher copies only what the tests need (package, tests, fixtures, the
fictional example profile and pytest config) into a fresh temporary directory,
then re-runs itself under the chosen interpreter in isolated mode (``-I``) with
a cleared environment and a temporary HOME, TMPDIR and database path.

Inside that child an audit hook:

* blocks socket binds, outbound sockets, DNS lookups and process launches;
* blocks file writes, renames, deletions and SQLite opens outside the sandbox
  and inside the staged source copy (in a plain pytest run that copy is your
  real checkout, with its real database and config);
* permits file reads only from the temporary sandbox, interpreter/dependency
  library directories and narrowly enumerated system resources; the real
  workspace and other installed copies of ``huntbot2`` remain off limits.

These Python audit-hook guardrails are NOT an OS sandbox or a security
boundary for hostile code (native code and inherited descriptors can bypass
them). Use a separate OS sandbox for untrusted tests.

Blocked attempts are reported per test after the run and make the run fail
even when the code under test swallowed the error.

Usage::

    python scripts/run_isolated_tests.py --python PATH/TO/python \\
        [--workspace PATH] [--keep] [-- PYTEST_ARGS...]

Default pytest arguments are ``tests -q``.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

# Reviewed test inputs only; additions require an explicit manifest update.
# Never discover data/config files by recursively copying a source directory.
STAGE_FILES = (
    'pyproject.toml',
    'conftest.py',
    'config/profile.yml',
    'scripts/run_isolated_tests.py',
    'tests/test_isolated_test_tooling.py',
    'huntbot2/__init__.py',
    'huntbot2/apply/__init__.py',
    'huntbot2/apply/applier.py',
    'huntbot2/apply/browser_adapter.py',
    'huntbot2/apply/candidate.py',
    'huntbot2/apply/decision.py',
    'huntbot2/apply/evidence.py',
    'huntbot2/apply/external_apply.py',
    'huntbot2/apply/form_filler.py',
    'huntbot2/apply/linkedin_adapter.py',
    'huntbot2/apply/qa_store.py',
    'huntbot2/apply/queue_processor.py',
    'huntbot2/apply/routing.py',
    'huntbot2/apply/runner.py',
    'huntbot2/automation/__init__.py',
    'huntbot2/automation/auto_apply.py',
    'huntbot2/automation/calendar_schedule.py',
    'huntbot2/automation/calendar_store.py',
    'huntbot2/automation/digest.py',
    'huntbot2/automation/observability.py',
    'huntbot2/automation/pipeline.py',
    'huntbot2/automation/preflight.py',
    'huntbot2/automation/scheduler.py',
    'huntbot2/cli/__init__.py',
    'huntbot2/cli/main.py',
    'huntbot2/config/__init__.py',
    'huntbot2/config/env_store.py',
    'huntbot2/config/loader.py',
    'huntbot2/config/workspace.py',
    'huntbot2/db/__init__.py',
    'huntbot2/db/schema.py',
    'huntbot2/discovery/__init__.py',
    'huntbot2/discovery/agent.py',
    'huntbot2/discovery/dedup.py',
    'huntbot2/discovery/job_detail.py',
    'huntbot2/discovery/linkedin.py',
    'huntbot2/discovery/live.py',
    'huntbot2/discovery/models.py',
    'huntbot2/discovery/normalize.py',
    'huntbot2/discovery/scraper.py',
    'huntbot2/discovery/store.py',
    'huntbot2/llm/__init__.py',
    'huntbot2/llm/client.py',
    'huntbot2/llm/parsing.py',
    'huntbot2/logging/__init__.py',
    'huntbot2/logging/log_store.py',
    'huntbot2/logging/runs.py',
    'huntbot2/mcp/__init__.py',
    'huntbot2/mcp/server.py',
    'huntbot2/scoring/__init__.py',
    'huntbot2/scoring/engine.py',
    'huntbot2/scoring/export.py',
    'huntbot2/scoring/store.py',
    'huntbot2/session/__init__.py',
    'huntbot2/session/orchestrator.py',
    'huntbot2/tailoring/__init__.py',
    'huntbot2/tailoring/cover.py',
    'huntbot2/tailoring/docx_renderer.py',
    'huntbot2/tailoring/grounding.py',
    'huntbot2/tailoring/pdf.py',
    'huntbot2/tailoring/provenance.py',
    'huntbot2/tailoring/resume.py',
    'huntbot2/tailoring/store.py',
    'huntbot2/web/__init__.py',
    'huntbot2/web/accounts.py',
    'huntbot2/web/alerts.py',
    'huntbot2/web/app.py',
    'huntbot2/web/repository.py',
    'huntbot2/web/static/app.js',
    'huntbot2/web/static/assets/icon-cheatsheet.txt',
    'huntbot2/web/static/assets/logo-mark-dk.svg',
    'huntbot2/web/static/assets/logo-mark.svg',
    'huntbot2/web/static/assets/logo-on-dark.svg',
    'huntbot2/web/static/assets/logo-primary.svg',
    'huntbot2/web/static/assets/logo-wordmark.svg',
    'huntbot2/web/static/colors_and_type.css',
    'huntbot2/web/static/index.html',
    'huntbot2/web/static/styles.css',
    'tests/test_accounts.py',
    'tests/test_apply_cli.py',
    'tests/test_apply_decision.py',
    'tests/test_apply_routing.py',
    'tests/test_apply_runner.py',
    'tests/test_auto_apply_schedule.py',
    'tests/test_automation_plan_cli.py',
    'tests/test_browser_adapter.py',
    'tests/test_calendar_api.py',
    'tests/test_calendar_schedule.py',
    'tests/test_cli_doctor.py',
    'tests/test_config_loader.py',
    'tests/test_dedup_and_store.py',
    'tests/test_env_store.py',
    'tests/test_linkedin_adapter.py',
    'tests/test_linkedin_diagnose_cli.py',
    'tests/test_linkedin_parser.py',
    'tests/test_llm_client.py',
    'tests/test_llm_health.py',
    'tests/test_llm_parsing.py',
    'tests/test_mcp_server.py',
    'tests/test_pipeline_cli.py',
    'tests/test_pipeline_llm_toggle.py',
    'tests/test_pipeline_orchestrator.py',
    'tests/test_queue_cli.py',
    'tests/test_queue_processor.py',
    'tests/test_run_logging.py',
    'tests/test_schedule_api.py',
    'tests/test_scoring_engine.py',
    'tests/test_scoring_evidence.py',
    'tests/test_scoring_store.py',
    'tests/test_sensitive_form_answers.py',
    'tests/test_shortlist_export.py',
    'tests/test_tailor_demo_cli.py',
    'tests/test_tailoring_cover.py',
    'tests/test_tailoring_llm_quality.py',
    'tests/test_tailoring_pdf.py',
    'tests/test_tailoring_resume.py',
    'tests/test_tailoring_store.py',
    'tests/test_truthful_tailoring.py',
    'tests/test_web_phase2.py',
    'tests/test_web_pipeline_run.py',
    'tests/test_web_security.py',
    'tests/test_web_settings.py',
    'fixtures/linkedin_checkpoint.html',
    'fixtures/linkedin_logged_in_easy_apply.html',
    'fixtures/linkedin_logged_in_external_apply.html',
    'fixtures/linkedin_logged_out.html',
    'fixtures/sample_linkedin_search.html',
)

NETWORK_EVENTS = frozenset({
    "socket.bind", "socket.connect", "socket.getaddrinfo", "socket.gethostbyname", "socket.gethostbyname_ex",
    "socket.gethostbyaddr", "socket.getnameinfo", "socket.sendto", "socket.sendmsg",
})
PROCESS_EVENTS = frozenset({
    "subprocess.Popen", "os.system", "os.posix_spawn", "os.spawn", "os.exec",
    "os.fork", "os.forkpty", "pty.spawn",
})
# Audit event -> (path argument index, dir_fd argument index or None) pairs for
# every path the event modifies.
MUTATING_PATH_EVENTS = {
    "os.mkdir": ((0, 2),), "os.rename": ((0, 2), (1, 3)), "os.remove": ((0, 1),),
    "os.rmdir": ((0, 1),), "shutil.rmtree": ((0, 1),), "os.truncate": ((0, None),),
    "os.symlink": ((1, 2),), "os.link": ((1, 3),), "os.chmod": ((0, 2),),
    "os.chown": ((0, 3),), "os.utime": ((0, 3),), "sqlite3.connect": ((0, None),),
}
MARK = "[isolated-test]"


# ── launcher (runs under any Python 3.11+) ─────────────────────────────────────

def _stage_workspace(workspace: Path, stage: Path) -> None:
    workspace = workspace.resolve(strict=True)
    # Validate every component with lstat before reading any input. In particular,
    # is_file()/copytree() would silently follow symlinks to personal data.
    sources = []
    for item in STAGE_FILES:
        relative = Path(item)
        if relative.is_absolute() or ".." in relative.parts:
            raise ValueError(f"invalid staged path: {item}")
        src = workspace
        for index, part in enumerate(relative.parts):
            src = src / part
            mode = src.lstat().st_mode
            expected = stat.S_ISREG if index == len(relative.parts) - 1 else stat.S_ISDIR
            if not expected(mode):
                raise ValueError(f"staged input must be a regular file/directory, not a symlink: {src}")
        if not src.resolve(strict=True).is_relative_to(workspace):
            raise ValueError(f"staged input escapes workspace: {src}")
        sources.append((src, stage / relative))
    for src, dst in sources:
        dst.parent.mkdir(parents=True, exist_ok=True)
        # O_NOFOLLOW also rejects replacement of the leaf with a symlink between
        # validation and open. This is still not protection against hostile code
        # concurrently replacing ancestor directories (see module warning).
        fd = os.open(src, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as source:
            if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                raise ValueError(f"staged input is no longer regular: {src}")
            with dst.open("xb") as target:
                shutil.copyfileobj(source, target)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], allow_abbrev=False)
    ap.add_argument("--python", default=sys.executable,
                    help="interpreter that has the test dependencies installed")
    ap.add_argument("--workspace", default=str(Path(__file__).resolve().parents[1]),
                    help="source checkout to stage and test (default: this repository)")
    ap.add_argument("--keep", action="store_true", help="keep the sandbox directory after the run")
    ap.add_argument("pytest_args", nargs=argparse.REMAINDER,
                    help="arguments after -- go to pytest (default: tests -q)")
    args = ap.parse_args(argv)

    workspace = Path(args.workspace).resolve()
    pytest_args = args.pytest_args[1:] if args.pytest_args[:1] == ["--"] else args.pytest_args
    sandbox = Path(tempfile.mkdtemp(prefix="huntbot-isolated-")).resolve()
    stage = sandbox / "stage"
    try:
        _stage_workspace(workspace, stage)
        for sub in ("home", "tmp", "data", "data-root"):
            (sandbox / sub).mkdir()
        runner = sandbox / "isolated_runner.py"
        shutil.copy2(__file__, runner)
        env = {
            "HOME": str(sandbox / "home"),
            "TMPDIR": str(sandbox / "tmp"),
            "PATH": "/usr/bin:/bin",
            "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
            "HUNTBOT2_DATA_ROOT": str(sandbox / "data-root"),
            "HUNTBOT2_DB_PATH": str(sandbox / "data" / "huntbot2.db"),
            "HUNTBOT2_SUBMIT_POLICY": "stop_before_submit",
            "HUNTBOT2_SCHEDULE_ENABLED": "false",
            "HUNTBOT2_DISABLE_SCHEDULER": "1",
            "HUNTBOT2_LLM_ENABLED": "false",
            "HUNTBOT2_USE_FIXTURE_DISCOVERY": "1",
        }
        cfg = {
            "sandbox": str(sandbox),
            "stage": str(stage),
            "deny_read": [str(workspace)],
            "pytest_args": pytest_args or ["tests", "-q"],
        }
        cmd = [args.python, "-I", "-X", "utf8", str(runner), "--child", json.dumps(cfg)]
        return subprocess.run(cmd, env=env, cwd=stage).returncode
    finally:
        if args.keep:
            print(f"sandbox kept: {sandbox}")
        else:
            shutil.rmtree(sandbox)  # cleanup failures must not be silently hidden


# ── child (runs under the test interpreter, inside the sandbox) ───────────────

def _real(p, dir_fd=None) -> str | None:
    if not isinstance(p, (str, bytes, os.PathLike)):
        return None
    s = os.fsdecode(p)
    if s.startswith("file:"):  # SQLite URI filenames
        s = s[5:].split("?", 1)[0]
    if s in ("", ":memory:"):
        return None
    if isinstance(dir_fd, int) and not os.path.isabs(s):
        try:  # names relative to a directory fd (shutil.rmtree, os.*at calls)
            s = os.path.join(os.readlink(f"/proc/self/fd/{dir_fd}"), s)
        except OSError:
            return None
    return os.path.realpath(s)


def _within(path: str, roots: tuple[str, ...]) -> bool:
    return any(path == r or path.startswith(r + os.sep) for r in roots)


def _child(cfg: dict) -> int:
    import importlib.util
    import sysconfig

    sandbox, stage = cfg["sandbox"], cfg["stage"]
    sys.dont_write_bytecode = True
    sys.pycache_prefix = os.path.join(sandbox, "pycache")

    # Explicit library roots, NOT an entire /usr, /home, or virtualenv parent.
    # Do not trust arbitrary sys.path entries injected by editable installs.
    deny = {os.path.realpath(p) for p in cfg["deny_read"]}
    spec = importlib.util.find_spec("huntbot2")
    if spec is not None and spec.origin:
        deny.add(os.path.realpath(os.path.dirname(spec.origin)))
    deny_roots = tuple(sorted(deny))
    library_paths = sysconfig.get_paths()
    allow_roots = tuple(sorted({os.path.realpath(p) for p in (
        sandbox, *(library_paths[key] for key in ("stdlib", "platstdlib", "purelib", "platlib")),
        # System timezone database used by zoneinfo (not arbitrary /usr/share).
        "/usr/share/zoneinfo",
    )}))
    allow_files = {os.path.realpath(p) for p in (
        # CPython probes this exact stdlib zip even when it does not exist.
        os.path.join(os.path.dirname(library_paths["stdlib"]),
                     f"python{sys.version_info.major}{sys.version_info.minor}.zip"),
        os.devnull, "/dev/urandom", "/dev/random",  # null sink and entropy
        "/etc/localtime", "/etc/timezone",         # local timezone discovery
        "/etc/mime.types",                        # stdlib mimetypes database
    )}

    def readable(path: str) -> bool:
        if _within(path, (os.path.realpath(sandbox),)):
            return True
        return (not _within(path, deny_roots)
                and (_within(path, allow_roots) or path in allow_files))
    write_roots = (os.path.realpath(sandbox),)
    read_only_roots = (os.path.realpath(stage),)

    def writable(path: str) -> bool:
        return path == os.devnull or (_within(path, write_roots) and not _within(path, read_only_roots))

    sys.path.insert(0, stage)
    os.chdir(stage)

    state = {"test": "(startup)", "blocked": []}

    def block(event: str, detail: str):
        state["blocked"].append((state["test"], event, detail))
        raise PermissionError(f"{MARK} blocked {event}: {detail}")

    def audit(event: str, args: tuple) -> None:
        if event in NETWORK_EVENTS or event in PROCESS_EVENTS:
            block(event, repr(args[:2])[:200])
        elif event == "open":
            path = _real(args[0])
            if path is None:
                return
            mode, flags = args[1], args[2]
            writing = (isinstance(mode, str) and any(c in mode for c in "wax+")) or (
                isinstance(flags, int)
                and flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND))
            if not writing and not readable(path):
                block("read-outside-allowlist", path)
            if writing and not writable(path):
                block("write-outside-sandbox", path)
        elif event in MUTATING_PATH_EVENTS:
            for i, fd_i in MUTATING_PATH_EVENTS[event]:
                if len(args) <= i:
                    continue
                path = _real(args[i], args[fd_i] if fd_i is not None and len(args) > fd_i else None)
                if path is not None and not writable(path):
                    block(event, path)

    sys.addaudithook(audit)

    # Self-check: each probe is side-effect free even if the hook did not fire.
    import socket
    def socket_probe(method: str):
        with socket.socket(socket.AF_UNIX) as sock:
            # Missing parent ensures even a broken guard cannot create a socket.
            getattr(sock, method)(os.path.join(sandbox, "missing-parent", "no.sock"))

    probes = {
        "dns": lambda: socket.getaddrinfo("localhost", None),
        "connect": lambda: socket_probe("connect"),
        "bind": lambda: socket_probe("bind"),
        "subprocess": lambda: subprocess.Popen([os.path.join(sandbox, "no-such-binary")]),
        "write": lambda: open(os.path.join(os.path.dirname(sandbox), "no-such-dir-xq7", "probe"), "w"),
        "staged-source write": lambda: open(os.path.join(stage, "no-such-dir-xq7", "probe"), "w"),
        "workspace read": lambda: open(os.path.join(cfg["deny_read"][0], "no-such-file-xq7")),
        "unrelated read": lambda: open("/no-such-personal-directory-xq7/probe"),
        "system secret read": lambda: open("/etc/no-such-secret-xq7"),
    }
    for name, probe in probes.items():
        try:
            probe()
        except PermissionError as exc:
            if MARK in str(exc):
                continue
        except Exception:  # noqa: BLE001
            pass
        print(f"ISOLATION SELF-CHECK FAILED: {name} was not blocked", flush=True)
        return 4
    # Async event loops need socketpair; unlike bind/connect it stays local.
    # Close both descriptors explicitly (do not rely on garbage collection).
    left, right = socket.socketpair()
    with left, right:
        left.send(b"x")
        assert right.recv(1) == b"x"
    with open(os.path.join(stage, "pyproject.toml"), "rb") as source:
        assert source.read(1), "staged source must remain readable"
    state["blocked"].clear()

    import compileall

    import huntbot2
    origin = os.path.realpath(huntbot2.__file__)
    if not _within(origin, (os.path.realpath(stage),)):
        print(f"IMPORT ORIGIN OUTSIDE STAGE: {origin}", flush=True)
        return 4
    print("ISOLATION SELF-CHECK: ok (bind, network, DNS, subprocess, unlisted reads and outside writes blocked; socketpair allowed)", flush=True)
    print(f"IMPORT_ORIGIN: {origin}", flush=True)
    compile_ok = compileall.compile_dir(stage, quiet=1, force=True)
    print(f"COMPILE_OK: {compile_ok}", flush=True)
    if not compile_ok:
        return 4

    import pytest

    class _Tracker:
        def pytest_runtest_logstart(self, nodeid, location):
            state["test"] = nodeid

        def pytest_runtest_logfinish(self, nodeid, location):
            state["test"] = "(between tests)"

    rc = int(pytest.main(
        ["-p", "pytest_asyncio.plugin", "-p", "no:cacheprovider",
         "--basetemp", os.path.join(sandbox, "pytest-tmp"), *cfg["pytest_args"]],
        plugins=[_Tracker()],
    ))
    if state["blocked"]:
        unique = sorted(set(state["blocked"]))
        print(f"\nISOLATION VIOLATIONS ({len(unique)} unique, run fails):", flush=True)
        for test, event, detail in unique:
            print(f"  {test}: {event} {detail}", flush=True)
        return rc or 3
    print("ISOLATION VIOLATIONS: none", flush=True)
    return rc


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--child":
        sys.exit(_child(json.loads(sys.argv[2])))
    sys.exit(main())
