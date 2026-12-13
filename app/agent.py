"""
Core autonomous agent.

Engineering improvement implemented: MULTI-STEP PLANNING.

Instead of a hardcoded template, the agent:
  1. Reads the free-text request and decides *for itself* what document type
     it is producing and what sections that document needs (the plan / TODO
     list), including the *format* of each section (paragraph / bullets /
     table).
  2. Executes the plan step by step, carrying forward a running "context"
     summary so later sections stay consistent with earlier ones (e.g. the
     Timeline section knows what the Scope section already committed to).
  3. Explicitly tracks assumptions it had to make when the request was
     ambiguous or under-specified, and surfaces them both in the API
     response and as a visible section in the generated document, instead
     of silently guessing.
  4. Falls back to a safe default plan if the planning call returns
     malformed output, so a single bad LLM response can't crash the run.
"""
from __future__ import annotations

import copy
import logging
import re
import uuid
from typing import Callable, List, Optional, Tuple

from . import llm_client
from .models import PlanStep, ExecutedStep
from .doc_builder import build_document

logger = logging.getLogger("agent.core")

PLANNER_SYSTEM_PROMPT = """You are the planning module of an autonomous document-writing agent.

Given a user's natural-language request, decide:
1. What kind of business document best satisfies it (e.g. "Business Proposal",
   "Project Plan", "Meeting Minutes", "Technical Design Doc", "SOP").
2. A short document title.
3. A list of 4-7 sections (a TODO list) needed to produce a complete, polished
   version of that document, in the order they should appear.
4. Any assumptions you need to make because the request is ambiguous,
   incomplete, or contains conflicting requirements (empty list if none).

For each section choose the best "format":
 - "paragraph" for narrative content
 - "bullets" for lists of discrete points
 - "table" for structured comparable data (pricing, timeline, budget, RACI, etc.)

Respond ONLY with a JSON object, no prose, no markdown fences, matching exactly:
{
  "document_type": "string",
  "title": "string",
  "assumptions": ["string", ...],
  "sections": [
    {"id": 1, "title": "string", "format": "paragraph|bullets|table", "instructions": "string"}
  ]
}
"""

SECTION_SYSTEM_PROMPT_TEXT = """You are the execution module of an autonomous document-writing agent.
Write the content for ONE section of a business document. Be concrete and
professional. Use mock/plausible data where the request doesn't supply real
data (mark nothing as a placeholder - just write a reasonable, realistic
example). Do not repeat the section title. Do not use markdown headers.
Output plain text only (bullet lines may start with "- " if the section is a
bulleted list)."""

SECTION_SYSTEM_PROMPT_TABLE = """You are the execution module of an autonomous document-writing agent.
Produce structured table data for ONE section of a business document, using
plausible mock data where the request doesn't supply real numbers.
Respond ONLY with JSON, no prose, matching exactly:
{"headers": ["string", ...], "rows": [["string", ...], ...]}
Keep it to at most 6 rows and 4 columns."""


DEFAULT_PLAN = {
    "document_type": "Business Proposal",
    "title": "Business Proposal",
    "assumptions": [
        "The planning module was unavailable, so a generic proposal structure was used instead of one tailored to the request."
    ],
    "sections": [
        {"id": 1, "title": "Executive Summary", "format": "paragraph",
         "instructions": "Summarize the request and proposed approach."},
        {"id": 2, "title": "Scope of Work", "format": "bullets",
         "instructions": "List the key deliverables implied by the request."},
        {"id": 3, "title": "Timeline", "format": "table",
         "instructions": "Provide a plausible phased timeline."},
        {"id": 4, "title": "Investment", "format": "table",
         "instructions": "Provide a plausible pricing breakdown."},
        {"id": 5, "title": "Next Steps", "format": "paragraph",
         "instructions": "Describe how to proceed."},
    ],
}


def _slugify(text: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", text.strip().lower()).strip("-")
    return slug[:40] or "document"


class AutonomousAgent:
    """Plans, executes, and documents a single request end-to-end."""

    def run(self, request_text: str, on_event: Optional[Callable[[dict], None]] = None) -> dict:
        """
        Run the full plan -> execute -> assemble pipeline.

        `on_event`, if given, is called with small dicts as work progresses
        (plan_ready / section_start / section_done) so a UI can stream progress.
        """
        emit = on_event or (lambda _e: None)
        execution_log: List[str] = []

        plan_data = self._plan(request_text, execution_log)
        doc_type = plan_data["document_type"]
        title = plan_data["title"]
        assumptions = list(plan_data.get("assumptions", []))
        raw_sections = plan_data["sections"]
        plan_steps = [PlanStep(**s) for s in raw_sections]

        execution_log.append(
            f"Planner produced {len(plan_steps)} sections for a '{doc_type}': "
            + ", ".join(s.title for s in plan_steps)
        )
        if assumptions:
            execution_log.append(f"Planner flagged {len(assumptions)} assumption(s) due to ambiguity.")

        emit({
            "type": "plan_ready",
            "document_type": doc_type,
            "title": title,
            "assumptions": assumptions,
            "sections": [s.model_dump() for s in plan_steps],
        })

        executed_steps, exec_assumptions = self._execute(request_text, plan_steps, execution_log, emit)
        assumptions.extend(exec_assumptions)

        filename = f"{_slugify(title)}-{uuid.uuid4().hex[:8]}.docx"
        out_path = build_document(
            title=title,
            doc_type=doc_type,
            original_request=request_text,
            sections=executed_steps,
            assumptions=assumptions,
            filename=filename,
        )
        execution_log.append(f"Assembled final document: {out_path.name}")

        summary = (
            f"Produced a {len(executed_steps)}-section {doc_type} ('{title}') "
            f"from the request, making {len(assumptions)} explicit assumption(s)."
        )

        return {
            "document_type": doc_type,
            "plan": plan_steps,
            "execution_log": execution_log,
            "assumptions": assumptions,
            "document_filename": out_path.name,
            "summary": summary,
        }

    # ------------------------------------------------------------------ #
    # Planning
    # ------------------------------------------------------------------ #
    def _plan(self, request_text: str, execution_log: List[str]) -> dict:
        try:
            raw = llm_client.chat(PLANNER_SYSTEM_PROMPT, request_text, json_mode=True)
            data = llm_client.extract_json(raw)
            self._validate_plan(data)
            data["sections"] = data["sections"][:8]
            for i, sec in enumerate(data["sections"], start=1):
                sec["id"] = i  # normalise ids so UI/doc numbering is always 1..n
            execution_log.append("Planning step succeeded on first attempt.")
            return data
        except llm_client.LLMUnavailableError:   # NEW
            raise 
        except Exception as e:
            logger.warning("Planning failed (%s). Falling back to default plan.", e)
            execution_log.append(
                f"Planning step failed ({type(e).__name__}: {e}) -> used built-in fallback plan "
                "so the run could continue instead of erroring out."
            )
            return copy.deepcopy(DEFAULT_PLAN)

    @staticmethod
    def _validate_plan(data: dict) -> None:
        required_keys = {"document_type", "title", "sections"}
        if not required_keys.issubset(data.keys()):
            raise ValueError(f"planner output missing keys: {required_keys - data.keys()}")
        if not isinstance(data["sections"], list) or not data["sections"]:
            raise ValueError("planner output has no sections")
        for s in data["sections"]:
            if not {"id", "title", "format", "instructions"}.issubset(s.keys()):
                raise ValueError(f"malformed section entry: {s}")
            if s["format"] not in ("paragraph", "bullets", "table"):
                raise ValueError(f"invalid format in section: {s}")

    # ------------------------------------------------------------------ #
    # Execution
    # ------------------------------------------------------------------ #
    def _execute(
        self,
        request_text: str,
        plan_steps: List[PlanStep],
        execution_log: List[str],
        emit: Callable[[dict], None] = lambda _e: None,
    ) -> Tuple[List[ExecutedStep], List[str]]:
        executed: List[ExecutedStep] = []
        running_context = ""  # summary of what's been written so far
        assumptions: List[str] = []

        for step in plan_steps:
            emit({"type": "section_start", "id": step.id})
            user_prompt = (
                f"Original user request:\n{request_text}\n\n"
                f"Section to write: '{step.title}'\n"
                f"Section instructions: {step.instructions}\n"
            )
            if step.depends_on_context and running_context:
                user_prompt += f"\nContext already established in earlier sections:\n{running_context}\n"

            try:
                if step.format == "table":
                    raw = llm_client.chat(SECTION_SYSTEM_PROMPT_TABLE, user_prompt, json_mode=True)
                    content = llm_client.extract_json(raw)
                    if not isinstance(content, dict) or "headers" not in content:
                        raise ValueError("table section did not return headers/rows")
                    context_snippet = f"{step.title}: table with columns {content.get('headers')}"
                    status = "success"
                else:
                    content = llm_client.chat(SECTION_SYSTEM_PROMPT_TEXT, user_prompt)
                    context_snippet = f"{step.title}: {content[:180]}"
                    status = "success"
                execution_log.append(f"Executed step {step.id} ('{step.title}') - format={step.format}.")
            except llm_client.LLMUnavailableError:   # NEW
                raise     
            except Exception as e:
                logger.warning("Step %s ('%s') failed: %s. Inserting fallback content.", step.id, step.title, e)
                execution_log.append(
                    f"Step {step.id} ('{step.title}') failed ({type(e).__name__}) -> inserted fallback "
                    "placeholder content so document assembly could still complete."
                )
                assumptions.append(
                    f"Content for section '{step.title}' could not be generated and was replaced with a placeholder."
                )
                if step.format == "table":
                    content = {"headers": ["Item", "Notes"], "rows": [["N/A", "Generation failed"]]}
                else:
                    content = "[Content unavailable - generation failed for this section.]"
                context_snippet = f"{step.title}: (fallback content used)"
                status = "fallback"

            executed.append(ExecutedStep(**step.model_dump(), content=content, status=status))
            emit({"type": "section_done", "id": step.id, "format": step.format,
                  "content": content, "status": status})
            running_context += f"- {context_snippet}\n"

        return executed, assumptions
