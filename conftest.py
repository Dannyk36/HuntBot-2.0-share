import os
import sys
from pathlib import Path

import pytest

# Ensure worktree's huntbot2 package is resolved before the editable-install copy
# from the main repo. This is needed because pyproject.toml's pythonpath=["."]
# resolves relative to the project root rather than the worktree rootdir.
_worktree = Path(__file__).resolve().parent
if str(_worktree) not in sys.path:
    sys.path.insert(0, str(_worktree))


@pytest.fixture(autouse=True)
def _restore_process_settings():
    """Undo process-wide settings changes after every test.

    Settings code deliberately mirrors writes into ``os.environ`` (and the
    calendar/schedule run-now endpoints set ``HUNTBOT2_LIVE_DISCOVER`` and
    friends directly), while many tests point ``env_store._ENV_PATH`` at a temp
    file. Without this, a later test inherits those values — e.g. live
    discovery switched on by a calendar test.
    """
    import huntbot2.config.env_store as env_store

    saved_env = os.environ.copy()
    saved_env_path = env_store._ENV_PATH
    # Never start the application scheduler during ordinary test lifespans.
    os.environ["HUNTBOT2_DISABLE_SCHEDULER"] = "1"
    yield
    env_store._ENV_PATH = saved_env_path
    os.environ.clear()
    os.environ.update(saved_env)


@pytest.fixture
def offline_http(monkeypatch):
    """Make ``httpx.get`` fail like an offline machine instead of reaching
    real job sites (the tailor stage validates and fetches job URLs)."""
    import httpx

    def _offline_get(url, *args, **kwargs):
        raise httpx.ConnectError("network disabled in tests", request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx, "get", _offline_get)
