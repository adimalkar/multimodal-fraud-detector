"""Regression tests for EvidenceArtifactStore upload signature validation and key integrity."""

import hashlib
import io
import json

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from PIL import Image

from backend import app as app_module
from backend import db_service
from backend.evidence_artifacts import EvidenceArtifactStore


def _jpeg_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (8, 8), "blue").save(buf, format="JPEG")
    return buf.getvalue()


@pytest.mark.parametrize("box", [b"ftyp", b"moov", b"wide", b"mdat"])
def test_put_upload_accepts_quicktime_mov_leading_boxes_and_materializes(tmp_path, box):
    store = EvidenceArtifactStore(backend="local", local_dir=str(tmp_path / "artifacts"))
    payload = b"\x00\x00\x00\x14" + box + b"\x00" * 24
    key, sha256, size = store.put_upload(io.BytesIO(payload), "clip.mov")

    assert key.endswith(".mov")
    assert size == len(payload)
    assert sha256 == hashlib.sha256(payload).hexdigest()
    materialized = store.materialize(key, sha256)
    assert materialized.read_bytes() == payload
    store.delete(key)
    assert not materialized.exists()


@pytest.mark.parametrize("filename", ["jpg", ".jpg", "claim."])
def test_put_upload_rejects_extensionless_and_dotfile_names(tmp_path, filename):
    artifact_dir = tmp_path / "artifacts"
    store = EvidenceArtifactStore(backend="local", local_dir=str(artifact_dir))

    with pytest.raises(HTTPException) as exc_info:
        store.put_upload(io.BytesIO(_jpeg_bytes()), filename)

    assert exc_info.value.status_code == 415
    assert list(artifact_dir.iterdir()) == []


@pytest.mark.parametrize("payload", [b"\xff\xd8\xff", b"\x7fELF\x02\x01\x01\x00", b"#!/bin/sh\n"])
def test_put_upload_rejects_short_and_executable_payloads(tmp_path, payload):
    artifact_dir = tmp_path / "artifacts"
    store = EvidenceArtifactStore(backend="local", local_dir=str(artifact_dir))

    with pytest.raises(HTTPException) as exc_info:
        store.put_upload(io.BytesIO(payload), "claim.jpg")

    assert exc_info.value.status_code == 415
    assert list(artifact_dir.iterdir()) == []


def test_durable_analyze_endpoint_accepts_quicktime_mov_with_moov_header(tmp_path, monkeypatch):
    monkeypatch.setenv("DURABLE_ALLOW_LOCAL", "1")
    monkeypatch.setenv("DURABLE_SQLITE_PATH", str(tmp_path / "jobs.db"))
    monkeypatch.setenv("DURABLE_ARTIFACT_DIR", str(tmp_path / "artifacts"))
    monkeypatch.setenv("DURABLE_ARTIFACT_BACKEND", "local")
    monkeypatch.setenv("ANALYSIS_TOKENS_JSON", json.dumps({"tenant-a": "a" * 32}))
    monkeypatch.setenv("VIDEO_EVIDENCE_PIPELINE_ENABLED", "1")
    monkeypatch.setattr(app_module, "DURABLE_JOBS_ENABLED", True)
    monkeypatch.setattr(app_module, "DURABLE_EXECUTION_MODE", "external")
    monkeypatch.setattr(app_module, "missing_model_credentials", lambda: ["OPENROUTER_API_KEY"])
    monkeypatch.setattr(db_service, "DATABASE_URL", None)
    monkeypatch.setattr(db_service, "DB_PATH", str(tmp_path / "analytics.db"))

    app_module.durable_components.cache_clear()
    app_module.rate_limiter.reset()
    store, _ = app_module.durable_components()
    store.touch_worker("test-worker")

    try:
        with TestClient(app_module.app) as client:
            payload = b"\x00\x00\x00\x14moov" + b"\x00" * 32
            response = client.post(
                "/api/analyze",
                headers={"Authorization": f"Bearer {'a' * 32}"},
                files={"file": ("legacy.mov", payload, "video/quicktime")},
            )
            assert response.status_code == 200, response.text
            job = store.get(response.json()["job_id"], "tenant-a")
            assert job["status"] == "queued_video_v1"
            assert job["artifact_key"].endswith(".mov")
    finally:
        app_module.durable_components.cache_clear()
        app_module.rate_limiter.reset()
