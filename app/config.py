"""
Central configuration for the agent service.

All settings come from environment variables (or a local .env file) so the
service can be pointed at different NVIDIA NIM models / keys without code changes.
"""
import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")  # no-op if the file doesn't exist (e.g. on a host with real env vars)

# --- NVIDIA NIM (OpenAI-compatible) settings -------------------------------
NIM_BASE_URL = os.getenv("NVIDIA_NIM_BASE_URL", "https://integrate.api.nvidia.com/v1")
NIM_API_KEY = os.getenv("NVIDIA_API_KEY", "")
# NVIDIA retires models regularly. Run `python list_models.py` to see what your key can use.
NIM_MODEL = os.getenv("NVIDIA_NIM_MODEL", "nvidia/nemotron-3.5-lightning-30b-a3b")

# With no key, the agent falls back to a deterministic local stub LLM so the
# API stays runnable/testable offline. The UI shows a banner when this is on.
USE_MOCK_LLM = os.getenv("USE_MOCK_LLM", "0") == "1" or not NIM_API_KEY

# --- Output settings ---------------------------------------------------------
OUTPUT_DIR = Path(os.getenv("OUTPUT_DIR", BASE_DIR / "outputs"))
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
OUTPUT_TTL_SECONDS = int(os.getenv("OUTPUT_TTL_SECONDS", "3600"))  # generated files are deleted after this

# --- LLM call resilience -----------------------------------------------------
LLM_MAX_RETRIES = int(os.getenv("LLM_MAX_RETRIES", "3"))
LLM_MAX_TOKENS = int(os.getenv("LLM_MAX_TOKENS", "2500"))
LLM_TIMEOUT_SECONDS = int(os.getenv("LLM_TIMEOUT_SECONDS", "60"))

# --- Public-demo guardrails (protect your free API quota) --------------------
MAX_REQUEST_CHARS = int(os.getenv("MAX_REQUEST_CHARS", "1500"))
RATE_LIMIT_RUNS = int(os.getenv("RATE_LIMIT_RUNS", "6"))             # runs per IP ...
RATE_LIMIT_WINDOW_SECONDS = int(os.getenv("RATE_LIMIT_WINDOW_SECONDS", "600"))  # ... per window
DAILY_RUN_CAP = int(os.getenv("DAILY_RUN_CAP", "300"))               # total runs/day across everyone
MAX_CONCURRENT_RUNS = int(os.getenv("MAX_CONCURRENT_RUNS", "3"))
