import os
os.environ.setdefault("JWT_SECRET", "test-secret")
os.environ.setdefault("OPENROUTER_API_KEY", "test-key")
import mediaforge.config; mediaforge.config.clear_settings_cache()

from unittest.mock import AsyncMock
from fastapi.testclient import TestClient
from mediaforge.gateway.dependencies import get_job_store
from mediaforge.gateway.main import app
from mediaforge.gateway.routers import batch


def test_batch_response_includes_trace_headers(monkeypatch):
    dispatch = AsyncMock(return_value="job-test-123")
    monkeypatch.setattr(batch, "dispatch_generation_job", dispatch)
    monkeypatch.setitem(app.dependency_overrides, get_job_store, lambda: AsyncMock())
    response = TestClient(app).post(
        "/api/v1/batch/submit",
        headers={"X-Api-Key": "test-api-key-pro"},
        json={
            "skus": [
                {
                    "sku_id": "SKU-001",
                    "product_image_url": "https://example.com/img.jpg",
                    "product_name": "Dress",
                    "category": "apparel",
                    "target_platforms": ["amazon"],
                    "output_types": ["main_image"],
                    "market": "US",
                }
            ]
        },
    )
    dispatch.assert_awaited_once()
    assert response.status_code == 202
    assert response.json()["job_id"] == "job-test-123"
    assert "x-trace-id" in response.headers
    assert "x-langsmith-project" in response.headers
