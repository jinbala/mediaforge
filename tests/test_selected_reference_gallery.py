from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID

import pytest

from mediaforge.models.job import ReferenceCandidate, SkuInput
from mediaforge.workers.image.main_image import MainImageWorker

TENANT_ID = UUID("11111111-1111-1111-1111-111111111111")
PRODUCT_ID = "reference-product"
COVER_URL = "https://example.test/cover.jpg"
GALLERY_URL = "https://example.test/gallery.jpg"


def _sku(**changes):
    return SkuInput.model_validate({
        "sku_id": "test-sku",
        "product_image_url": "own.png",
        "product_name": "Mug",
        "category": "kitchenware",
        "target_platforms": ["shopee"],
        "output_types": ["main_image"],
        "reference_mode": "specified",
        "reference_fallback": "strict",
        "ref_product_id": PRODUCT_ID,
        **changes,
    })


@pytest.fixture
def reference_worker(monkeypatch):
    lookup = AsyncMock(return_value=[{
        "document_id": PRODUCT_ID,
        "sku_code": "reference-sku",
        "category": "kitchenware",
        "image_url": COVER_URL,
        "gallery_image_urls": [GALLERY_URL],
        "updated_at": datetime(2026, 12, 1, tzinfo=UTC),
    }])
    monkeypatch.setattr("mediaforge.db.product_catalog.find_visible_products", lookup)
    client = AsyncMock()
    client.generate_image.return_value = b"generated"
    client.model_name = MagicMock(return_value="test-model")
    worker = MainImageWorker(client=client, model="pro")
    monkeypatch.setattr(worker, "_validate_product_input", AsyncMock(return_value=(True, "", "Mug")))
    monkeypatch.setattr(worker, "_analyze_styles", AsyncMock(return_value="Soft side lighting."))
    return worker, lookup


@pytest.mark.parametrize(("selection", "expected"), [
    ({}, COVER_URL),
    ({"ref_image_url": COVER_URL}, COVER_URL),
    ({"ref_image_url": GALLERY_URL}, GALLERY_URL),
])
@pytest.mark.asyncio
async def test_selected_reference_reaches_generation_and_quality_audit(
    monkeypatch, reference_worker, selection, expected,
):
    worker, lookup = reference_worker
    sku = SkuInput.model_validate_json(_sku(**selection).model_dump_json())
    context = await worker.prepare_generation_context(sku, str(TENANT_ID))

    lookup.assert_awaited_once_with(TENANT_ID, document_id=PRODUCT_ID)
    assert context.retrieval_mode == "specified"
    assert context.retrieval_routes == ["catalog_document_id"]
    assert context.reference_warning is None
    assert context.selected_reference_id == PRODUCT_ID
    assert context.ref_image_path == expected
    assert [candidate.image_url for candidate in context.reference_candidates] == [expected]
    worker._analyze_styles.assert_awaited_once_with([expected], sku.product_name)

    store = AsyncMock()
    store.get_asset.return_value = None
    monkeypatch.setattr("mediaforge.db.job_store.JobStore", lambda *_: store)
    monkeypatch.setattr("mediaforge.db.get_engine", lambda: None)
    monkeypatch.setattr("mediaforge.db.get_redis", AsyncMock(return_value=None))
    storage = AsyncMock()
    storage.save_asset.return_value = "saved.png"
    monkeypatch.setattr("mediaforge.workers.image.base.get_storage", lambda: storage)
    audit = AsyncMock(return_value={"passed": True})
    monkeypatch.setattr(worker, "_validate_generated_image", audit)

    result = await worker.run(sku, str(TENANT_ID), "job", context)

    assert not result.failed
    assert len(result.success) == 1
    worker.client.generate_image.assert_awaited_once()
    audit.assert_awaited_once()
    assert worker.client.generate_image.await_args.kwargs["ref_image_path"] == expected
    assert audit.await_args.kwargs["ref_image_path"] == expected
    assert context.image_attempts[0]["reference_image_url"] == expected


@pytest.mark.parametrize(("requested", "visible"), [
    (GALLERY_URL + "?changed=1", True),
    ("", True),
    (GALLERY_URL, False),
])
@pytest.mark.asyncio
async def test_strict_reference_rejects_nonmembers_or_invisible_products(
    monkeypatch, reference_worker, requested, visible,
):
    worker, lookup = reference_worker
    if not visible:
        lookup.return_value = []
    worker.vector_store = MagicMock()
    embedder = MagicMock(side_effect=AssertionError("Strict selection must not try automatic retrieval"))
    monkeypatch.setattr("mediaforge.rag.embeddings.DashScopeEmbeddingClient", embedder)

    context = await worker.prepare_generation_context(_sku(ref_image_url=requested), str(TENANT_ID))

    assert context.reference_warning
    assert context.retrieval_mode == "none"
    assert not context.reference_candidates
    assert context.ref_image_path is None
    worker._analyze_styles.assert_not_awaited()
    embedder.assert_not_called()


@pytest.mark.asyncio
async def test_auto_fallback_uses_normal_retrieval_not_the_rejected_url(monkeypatch, reference_worker):
    worker, _ = reference_worker
    worker.vector_store = MagicMock()
    settings = SimpleNamespace(
        bestseller_candidate_count=12,
        bestseller_min_sales_count=1500,
        bestseller_style_reference_count=3,
    )
    monkeypatch.setattr("mediaforge.config.get_settings", lambda: settings)
    embeddings = AsyncMock()
    embeddings.embed_text.return_value = None
    embeddings.embed_image.return_value = None
    monkeypatch.setattr("mediaforge.rag.embeddings.DashScopeEmbeddingClient", lambda: embeddings)
    monkeypatch.setattr("mediaforge.db.get_redis", AsyncMock(return_value=None))
    fallback = ReferenceCandidate(product_id="auto-match", image_url="https://example.test/auto.jpg")
    retrieve = AsyncMock(return_value=[fallback])
    monkeypatch.setattr("mediaforge.rag.retriever.ReferenceRetriever.retrieve", retrieve)
    sku = _sku(ref_image_url="https://example.test/other.jpg", reference_fallback="auto")

    context = await worker.prepare_generation_context(sku, str(TENANT_ID))

    assert context.reference_warning
    assert context.retrieval_mode == "hybrid"
    assert context.ref_image_path == fallback.image_url
    assert context.reference_candidates == [fallback]
    retrieve.assert_awaited_once()
    assert retrieve.await_args.kwargs["image_path"] == sku.product_image_url
    assert retrieve.await_args.kwargs["tenant_id"] == str(TENANT_ID)
    worker._analyze_styles.assert_awaited_once_with([fallback.image_url], sku.product_name)
