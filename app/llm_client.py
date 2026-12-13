"""
Thin wrapper around NVIDIA NIM's OpenAI-compatible chat completions API.

NIM (build.nvidia.com) exposes the same wire format as OpenAI's
/v1/chat/completions, so we reuse the official `openai` Python SDK and just
repoint base_url + api_key at NVIDIA's endpoint. This keeps the client code
provider-agnostic: swapping to Groq/OpenAI/another NIM model later is a
one-line config change, not a rewrite.
"""
from __future__ import annotations

import json
import logging
import re
import time
from typing import Optional

from openai import (
    OpenAI, APIError, APITimeoutError, APIConnectionError, APIStatusError, RateLimitError,
)

from . import config

logger = logging.getLogger("agent.llm_client")

class LLMUnavailableError(RuntimeError):
    """The model endpoint rejected us in a way retrying can't fix (bad key, model retired/unknown)."""

_client: Optional[OpenAI] = None


def _get_client() -> OpenAI:
    global _client
    if _client is None:
        _client = OpenAI(
            base_url=config.NIM_BASE_URL,
            api_key=config.NIM_API_KEY,
            timeout=config.LLM_TIMEOUT_SECONDS,
        )
    return _client


def _mock_completion(system_prompt: str, user_prompt: str) -> str:
    """
    Deterministic offline stand-in for the LLM.

    Lets the whole pipeline (planning -> execution -> docx generation) run
    and be demoed/tested without a live NVIDIA_API_KEY. Only used when
    config.USE_MOCK_LLM is True.
    """
    if "planning module" in system_prompt.lower():
        # Planner call -> return a small generic plan matching the real schema
        return json.dumps({
            "document_type": "Business Proposal",
            "title": "Mock-Generated Proposal",
            "assumptions": ["Generated in offline mock mode (USE_MOCK_LLM=1); no real LLM was called."],
            "sections": [
                {"id": 1, "title": "Executive Summary", "format": "paragraph",
                 "instructions": "High-level overview of the request."},
                {"id": 2, "title": "Key Points", "format": "bullets",
                 "instructions": "Bullet list of the main points."},
                {"id": 3, "title": "Timeline", "format": "table",
                 "instructions": "Plausible phased timeline."},
                {"id": 4, "title": "Next Steps", "format": "paragraph",
                 "instructions": "Concrete next steps."},
            ],
        })
    if "headers" in system_prompt.lower() and "rows" in system_prompt.lower():
        return json.dumps({
            "headers": ["Item", "Detail", "Notes"],
            "rows": [
                ["Mock item 1", "Generated offline", "USE_MOCK_LLM=1"],
                ["Mock item 2", "Generated offline", "USE_MOCK_LLM=1"],
            ],
        })
    return (
        f"[MOCK CONTENT generated offline because no NVIDIA_API_KEY is configured]\n"
        f"This section was produced by the local stub LLM in response to: {user_prompt[:200]}"
    )

def _strip_reasoning(text: str) -> str:
    """Some models emit <think>...</think> before the answer; drop it."""
    return re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL).strip()

def chat(system_prompt: str, user_prompt: str, json_mode: bool = False) -> str:
    if config.USE_MOCK_LLM:
        return _mock_completion(system_prompt, user_prompt)

    client = _get_client()
    last_error = None
    use_json_format = json_mode

    for attempt in range(1, config.LLM_MAX_RETRIES + 1):
        try:
            kwargs = {}
            if use_json_format:
                kwargs["response_format"] = {"type": "json_object"}

            resp = client.chat.completions.create(
                model=config.NIM_MODEL,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                temperature=0.4,
                max_tokens=config.LLM_MAX_TOKENS,
                **kwargs,
            )
            choice = resp.choices[0]
            text = _strip_reasoning(choice.message.content or "")
            if not text.strip():
                raise RuntimeError(
                    f"Model returned no text (finish_reason={choice.finish_reason}). "
                    "Reasoning models may need a higher LLM_MAX_TOKENS."
                )
            return text
        except APIStatusError as e:
            if e.status_code == 400 and use_json_format:
                logger.warning("Model rejected response_format; retrying without it: %s", e)
                use_json_format = False
                last_error = e
                continue
            if isinstance(e, RateLimitError) or e.status_code >= 500:
                last_error = e
            elif e.status_code in (401, 403, 404, 410):
                hint = {
                    401: "the API key was rejected. Check NVIDIA_API_KEY.",
                    403: "the API key is not allowed to use this model.",
                    404: "the model was not found. It may have been retired; pick a current one and set NVIDIA_NIM_MODEL.",
                    410: "the model has been retired. Pick a current one and set NVIDIA_NIM_MODEL.",
                }[e.status_code]
                raise LLMUnavailableError(
                    f"Model '{config.NIM_MODEL}' is unavailable (HTTP {e.status_code}): {hint}"
                ) from e
            else:
                logger.error("LLM call failed with non-retryable API error: %s", e)
                raise
        except (APITimeoutError, APIConnectionError) as e:
            last_error = e
        except APIError as e:
            logger.error("LLM call failed with non-retryable API error: %s", e)
            raise

        wait = 2 ** (attempt - 1)
        logger.warning("LLM call transient failure (attempt %s/%s): %s. Retrying in %ss",
                       attempt, config.LLM_MAX_RETRIES, last_error, wait)
        time.sleep(wait)

    raise RuntimeError(f"LLM call failed after {config.LLM_MAX_RETRIES} attempts: {last_error}")
    
           
            
            

def extract_json(raw_text: str):
    """
    LLMs frequently wrap JSON in ```json fences or add stray prose. Strip
    that defensively before parsing, and raise a clear error if it still
    isn't valid JSON so callers can fall back gracefully.
    """
    text = raw_text.strip()
    fence_match = re.search(r"```(?:json)?\s*(.*?)```", text, re.DOTALL)
    if fence_match:
        text = fence_match.group(1).strip()

    # If there's leading/trailing prose around the JSON, grab the outermost
    # {...} or [...] block.
    if not (text.startswith("{") or text.startswith("[")):
        bracket_match = re.search(r"(\[.*\]|\{.*\})", text, re.DOTALL)
        if bracket_match:
            text = bracket_match.group(1)

    return json.loads(text)
