import os
import tempfile

os.environ["AGENTBANK_STATE_DIR"] = tempfile.mkdtemp(prefix="agentbank-test-")
os.environ["LLM_PROVIDER"] = "none"

import pytest  # noqa: E402

from agentbank import config, data_gen  # noqa: E402

if not config.BANK_DB.exists() or not config.TEST_DB.exists():
    data_gen.main()


@pytest.fixture(scope="session")
def service():
    from agentbank.graph import get_service

    return get_service()


@pytest.fixture(scope="session")
def truth():
    import json

    return {t["case_id"]: t for t in json.loads(config.DEV_TRUTH.read_text(encoding="utf-8"))}
