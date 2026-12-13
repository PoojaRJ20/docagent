"""
Offline test suite (mock LLM). Run with:  pytest -q
Covers the API, the agent's fallback paths, guardrails and the doc builder.
"""
import json
import os

os.environ["USE_MOCK_LLM"] = "1"

import pytest
from docx import Document
from fastapi.testclient import TestClient

from app import config, llm_client
from app.agent import AutonomousAgent
from app.main import app, guard

client = TestClient(app)


@pytest.fixture(autouse=True)
def _reset_guard():
    guard._hits.clear()
    guard._day_count = 0
    yield


def test_health_reports_mock():
    r = client.get("/health").json()
    assert r["status"] == "ok" and r["llm_mode"] == "mock"


def test_index_served():
    r = client.get("/")
    assert r.status_code == 200 and "Document Agent" in r.text


def test_agent_end_to_end_produces_valid_docx():
    body = json.load(open("test_requests/test1_standard.json"))
    r = client.post("/agent", json=body)
    assert r.status_code == 200, r.text
    data = r.json()
    assert len(data["plan"]) >= 3
    d = client.get(data["download_url"])
    assert d.status_code == 200
    path = config.OUTPUT_DIR / data["document_filename"]
    doc = Document(str(path))
    assert any(p.text for p in doc.paragraphs) and len(doc.tables) >= 1


def test_stream_emits_plan_sections_done():
    body = json.load(open("test_requests/test2_complex.json"))
    r = client.post("/agent/stream", json=body)
    assert r.status_code == 200
    events = [json.loads(l) for l in r.text.splitlines() if l.strip()]
    types = [e["type"] for e in events]
    assert types[0] == "plan_ready" and types[-1] == "done"
    n = len(events[0]["sections"])
    assert types.count("section_start") == n and types.count("section_done") == n


def test_empty_and_too_long_requests_rejected():
    assert client.post("/agent", json={"request": "   "}).status_code == 422
    assert client.post("/agent", json={"request": "x" * (config.MAX_REQUEST_CHARS + 1)}).status_code == 422


def test_rate_limit():
    for _ in range(config.RATE_LIMIT_RUNS):
        assert client.post("/agent", json={"request": "meeting minutes for a kickoff"}).status_code == 200
    assert client.post("/agent", json={"request": "meeting minutes for a kickoff"}).status_code == 429


@pytest.mark.parametrize("name", ["../etc/passwd", "..%2f..%2fapp%2fmain.py", "x.txt", "NOPE.docx"])
def test_download_rejects_bad_names(name):
    assert client.get(f"/download/{name}").status_code in (404, 405)


def test_planner_failure_falls_back(monkeypatch):
    monkeypatch.setattr(llm_client, "chat", lambda *a, **k: "not json at all")
    out = AutonomousAgent().run("anything")
    assert out["document_type"] == "Business Proposal"
    assert any("fallback" in l.lower() for l in out["execution_log"])


def test_default_plan_not_mutated(monkeypatch):
    from app import agent as agent_mod
    before = json.dumps(agent_mod.DEFAULT_PLAN, sort_keys=True)
    monkeypatch.setattr(llm_client, "chat", lambda *a, **k: "garbage")
    AutonomousAgent().run("anything")
    assert json.dumps(agent_mod.DEFAULT_PLAN, sort_keys=True) == before


def test_extract_json_handles_fences_and_prose():
    assert llm_client.extract_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert llm_client.extract_json('Sure! Here:\n{"a": 2}\nHope that helps') == {"a": 2}
