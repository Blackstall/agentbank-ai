"""Central configuration. Everything can be overridden with environment variables."""

from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

DATA_DIR = Path(os.environ.get("AGENTBANK_DATA_DIR", ROOT / "data"))
STATE_DIR = Path(os.environ.get("AGENTBANK_STATE_DIR", ROOT / "data" / "state"))
KNOWLEDGE_DIR = ROOT / "knowledge_base"

# The bank database the tools read (read-only) and the held-out evaluation database.
BANK_DB = Path(os.environ.get("AGENTBANK_BANK_DB", DATA_DIR / "bank.db"))
TEST_DB = DATA_DIR / "bank_test.db"
DEV_TRUTH = ROOT / "eval" / "truth_dev.json"
TEST_TRUTH = ROOT / "eval" / "truth_test.json"

DEV_SEED = 7
TEST_SEED = 2027

# The synthetic world is frozen at this moment: "today" for every tool and rule.
AS_OF = datetime(2026, 11, 30, 18, 0, 0)
HISTORY_START = datetime(2026, 5, 1)

# LLM: auto | openai | ollama | none
LLM_PROVIDER = os.environ.get("LLM_PROVIDER", "auto").lower()
OPENAI_API_KEY = os.environ.get("OPENAI_API_KEY", "")
OPENAI_BASE_URL = os.environ.get("OPENAI_BASE_URL", "") or None
OPENAI_MODEL = os.environ.get("OPENAI_MODEL", "gpt-4o-mini")
OLLAMA_BASE_URL = os.environ.get("OLLAMA_BASE_URL", "http://127.0.0.1:11434")
OLLAMA_MODEL = os.environ.get("OLLAMA_MODEL", "llama3.2:3b")
LLM_TIMEOUT = float(os.environ.get("LLM_TIMEOUT", "90"))

# Workflow limits
MAX_SUMMARY_ATTEMPTS = 3  # first draft + 2 revisions requested by the Review agent
MAX_LLM_FOLLOWUP_CALLS = 2
TOOL_MAX_RETRIES = 3

VERSION = "1.0.0"

DISCLAIMER = (
    "An independent AI engineering proof of concept developed for professional portfolio and educational "
    "purposes using synthetic or publicly available data. This application is not affiliated with or "
    "endorsed by any financial institution."
)
