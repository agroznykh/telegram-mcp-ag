import os
import sys
import tempfile

import pytest

# Importing telegram_mcp_ag.server runs config.load() against ~/telegram-mcp-ag/
# config.env, and load() writes default keys into it. Pointing the home folder at
# a throwaway one keeps the suite away from the real installation of whoever runs
# it. Done before any test module imports the package: CONFIG_PATH is fixed at
# import. Subprocess tests inherit it.
_TEST_HOME = tempfile.mkdtemp(prefix="telegram-mcp-ag-test-home-")
os.environ["HOME"] = _TEST_HOME
os.environ["USERPROFILE"] = _TEST_HOME


@pytest.fixture(autouse=True)
def _reset_floodgate():
    """Empty upstream's floodgate buckets and breaker after every test.

    A test that fakes a FloodWait (or makes many calls) otherwise suspends the
    tool for the next tests, which then wait out a 60-second deferral. Only when
    the runtime is already imported: importing it here would build its clients
    before a test module has set up the environment.
    """
    yield
    runtime = sys.modules.get("telegram_mcp.runtime")
    if runtime is None:
        return
    runtime._FLOOD_SEEN.set(False)
    if runtime._floodgate_gate is not None:
        runtime._floodgate_gate.reset()
    if runtime._floodgate_breaker is not None:
        runtime._floodgate_breaker.reset()
