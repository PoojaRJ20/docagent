"""
FastAPI entrypoint.

GET  /                  -> web UI (single static page)
POST /agent             -> run the agent, returns plan + log + assumptions + download link
POST /agent/stream      -> same run, streamed as newline-delimited JSON events (used by the UI)
GET  /download/{name}   -> fetch the generated .docx
GET  /health            -> liveness + which LLM mode is active
"""
import json
import logging
import queue
import re
import threading
import time
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from . import config
from .agent import AutonomousAgent
from .guard import RunGuard
from .models import AgentRequest, AgentResponse

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
logger = logging.getLogger("agent.api")

STATIC_DIR = Path(__file__).resolve().parent / "static"
DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
SAFE_NAME = re.compile(r"^[a-z0-9][a-z0-9\-]*\.docx$")

app = FastAPI(
    title="Autonomous Document Agent",
    description=(
        "Accepts a natural-language request, autonomously plans the sections "
        "of an appropriate business document, executes that plan step by "
        "step, and returns a polished .docx."
    ),
    version="1.1.0",
)

agent = AutonomousAgent()
guard = RunGuard()


# ---------------------------------------------------------------- helpers ---
def _client_ip(request: Request) -> str:
    fwd = request.headers.get("x-forwarded-for")
    if fwd:
        return fwd.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def _cleanup_old_outputs() -> None:
    cutoff = time.time() - config.OUTPUT_TTL_SECONDS
    for f in config.OUTPUT_DIR.glob("*.docx"):
        try:
            if f.stat().st_mtime < cutoff and not f.name.startswith("sample_output"):
                f.unlink()
        except OSError:
            pass


def _validate_and_guard(payload: AgentRequest, request: Request) -> str:
    text = payload.request.strip()
    if not text:
        raise HTTPException(status_code=422, detail="`request` must not be empty.")
    if len(text) > config.MAX_REQUEST_CHARS:
        raise HTTPException(
            status_code=422,
            detail=f"Request is too long ({len(text)} chars). Keep it under {config.MAX_REQUEST_CHARS}.",
        )
    refusal = guard.check(_client_ip(request))
    if refusal:
        raise HTTPException(status_code=429, detail=refusal)
    return text


# ----------------------------------------------------------------- routes ---
@app.get("/health")
def health():
    return {
        "status": "ok",
        "llm_mode": "mock" if config.USE_MOCK_LLM else "nvidia_nim",
        "model": None if config.USE_MOCK_LLM else config.NIM_MODEL,
        "max_request_chars": config.MAX_REQUEST_CHARS,
    }


@app.post("/agent", response_model=AgentResponse)
def run_agent(payload: AgentRequest, request: Request):
    text = _validate_and_guard(payload, request)
    _cleanup_old_outputs()

    if not guard.slots.acquire(timeout=1):
        raise HTTPException(status_code=503, detail="The agent is busy right now. Try again in a moment.")
    logger.info("Received request: %s", text)
    try:
        result = agent.run(text)
    except Exception as e:
        logger.exception("Agent run failed unrecoverably")
        raise HTTPException(status_code=500, detail=f"Agent run failed: {e}")
    finally:
        guard.slots.release()

    return AgentResponse(
        request=text,
        document_type=result["document_type"],
        plan=result["plan"],
        execution_log=result["execution_log"],
        assumptions=result["assumptions"],
        document_filename=result["document_filename"],
        download_url=f"/download/{result['document_filename']}",
        summary=result["summary"],
    )


@app.post("/agent/stream")
def run_agent_stream(payload: AgentRequest, request: Request):
    """Run the agent in a worker thread and stream its progress as NDJSON."""
    text = _validate_and_guard(payload, request)
    _cleanup_old_outputs()

    if not guard.slots.acquire(timeout=1):
        raise HTTPException(status_code=503, detail="The agent is busy right now. Try again in a moment.")

    events: "queue.Queue[dict | None]" = queue.Queue()

    def worker():
        try:
            result = agent.run(text, on_event=events.put)
            events.put({
                "type": "done",
                "document_type": result["document_type"],
                "assumptions": result["assumptions"],
                "execution_log": result["execution_log"],
                "summary": result["summary"],
                "document_filename": result["document_filename"],
                "download_url": f"/download/{result['document_filename']}",
            })
        except Exception as e:  # noqa: BLE001
            logger.exception("Agent run failed unrecoverably")
            events.put({"type": "error", "detail": f"Agent run failed: {e}"})
        finally:
            guard.slots.release()
            events.put(None)

    threading.Thread(target=worker, daemon=True).start()

    def stream():
        while True:
            try:
                ev = events.get(timeout=15)
            except queue.Empty:
                yield "\n"  # keep-alive so proxies don't drop a slow connection
                continue
            if ev is None:
                return
            yield json.dumps(ev, default=str) + "\n"

    return StreamingResponse(stream(), media_type="application/x-ndjson",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


@app.get("/download/{filename}")
def download(filename: str):
    if not SAFE_NAME.match(filename):
        raise HTTPException(status_code=404, detail="File not found.")
    path = config.OUTPUT_DIR / filename
    if not path.is_file():
        raise HTTPException(status_code=404, detail="File not found (generated files expire after an hour).")
    return FileResponse(path, media_type=DOCX_MIME, filename=filename)


# Static UI last so it never shadows the API routes.
app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="static")
