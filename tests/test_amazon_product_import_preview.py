import re

import httpx
import pytest

from mediaforge.rag import amazon_product_import
from mediaforge.rag.amazon_research import AmazonFetchError, AmazonSourceError

AMAZON = "https://www.amazon.com"
IMAGE_ROOT = "https://m.media-amazon.com/images/I"
BOARD_CATEGORY = "/fashion/9876543210"
BOARD_PATH = f"/gp/bestsellers{BOARD_CATEGORY}"
LEGACY_BOARD_URL = f"{AMAZON}{BOARD_PATH}/ref=zg_bs_nav_fashion_1?tag=fixture"
BOARD_TITLE = "Best Sellers in Fixture Clothing"
FIRST_ASIN = "B000001001"
SECOND_ASIN = "B000001002"
THIRD_ASIN = "B000001003"
RECOMMENDED_ASIN = "B000001099"
PRODUCT_URL = f"{AMAZON}/dp/{FIRST_ASIN}"
CAPTCHA_HTML = '<form action="/errors/validateCaptcha"><input id="captchacharacters"></form>'


def _is_board_path(path):
    path = path.split("/ref=", 1)[0].rstrip("/")
    return re.fullmatch(
        rf"/(?:gp/bestsellers|(?:Best-Sellers[^/]*/)?zgbs){BOARD_CATEGORY}", path, re.I
    ) is not None


@pytest.fixture
def mock_amazon(monkeypatch):
    def install(*, board_pages=None, product_html=None):
        requests = []

        def respond(request):
            requests.append(request.url)
            assert request.method == "GET"
            assert request.url.scheme == "https"
            assert request.url.host in {"www.amazon.com", "amazon.com"}
            if _is_board_path(request.url.path):
                html = (board_pages or {}).get(request.url.params.get("pg", "1"))
            elif request.url.path in {f"/dp/{FIRST_ASIN}", f"/gp/product/{FIRST_ASIN}"}:
                html = product_html
            else:
                pytest.fail(f"Unexpected Amazon request: {request.url}")
            return httpx.Response(200, text=html) if html is not None else httpx.Response(404)

        monkeypatch.setattr(
            amazon_product_import,
            "amazon_public_client",
            lambda: httpx.AsyncClient(transport=httpx.MockTransport(respond)),
        )
        return requests

    return install


def _card(asin, title, rank=None, *, href=None):
    badge = f'<span class="zg-bdg-text">#{rank}</span>' if rank is not None else ""
    return f"""
      <div id="gridItemRoot" data-asin="{asin}">
        {badge}
        <div class="zg-grid-general-faceout" data-asin="{asin}">
          <a href="{href or f'/dp/{asin}'}">
            <img src="{IMAGE_ROOT}/{asin}.jpg" alt="{title}">
            <span class="p13n-sc-truncate">{title}</span>
          </a>
        </div>
      </div>
    """


@pytest.fixture
def board_html():
    first = _card(FIRST_ASIN, "Linen trousers", 2, href=f"/Linen/dp/{FIRST_ASIN}?tag=fixture")
    second = _card(SECOND_ASIN, "Cotton shirt", 9)
    duplicate = _card(
        FIRST_ASIN, "Repeated trousers", 10, href=f"/gp/product/{FIRST_ASIN.lower()}?ref_=repeat"
    )
    hidden_duplicate = _card(FIRST_ASIN, "Hidden trousers", 1)
    recommendation = _card(
        RECOMMENDED_ASIN, "Recommended socks", 4,
        href=f"/dp/{RECOMMENDED_ASIN}/ref=zg_bs_g_9876543211_d_sccl_4",
    )
    return f"""
      <title>{BOARD_TITLE}</title><h1>{BOARD_TITLE}</h1>
      <div id="zg-ordered-list">
        <div hidden>{hidden_duplicate}</div>
        {second}
        <section aria-label="Recommended for you">{recommendation}</section>
        {first}
        {duplicate}
      </div>
    """


@pytest.fixture
def product_html():
    return f"""
      <span id="productTitle">Linen trousers</span>
      <div id="imageBlock">
        <img id="landingImage" src="{IMAGE_ROOT}/linen-front.jpg">
        <div id="altImages"><ul>
          <li class="item"><img src="{IMAGE_ROOT}/linen-front.jpg"></li>
          <li class="item videoThumbnail"><img src="{IMAGE_ROOT}/video-poster.jpg"></li>
        </ul></div>
      </div>
      <script>var colorImages = {{"initial": [
        {{"variant": "PT01", "hiRes": "{IMAGE_ROOT}/linen-side.jpg"}},
        {{"variant": "MAIN", "hiRes": "{IMAGE_ROOT}/linen-front.jpg"}},
        {{"variant": "PT02", "hiRes":
          "https://m.media-amazon.com.example.test/images/I/offsite.jpg"}},
        {{"variant": "VIDEO", "large": "{IMAGE_ROOT}/gallery-video-poster.jpg",
          "videoUrl": "https://m.media-amazon.com/images/S/preview.mp4"}}
      ], "Other color": [
        {{"variant": "MAIN", "hiRes": "{IMAGE_ROOT}/other-color.jpg"}}
      ]}};</script>
    """


def _expected_product(asin, title, rank):
    return {
        "asin": asin,
        "url": f"{AMAZON}/dp/{asin}",
        "title": title,
        "rank": rank,
        "image_url": f"{IMAGE_ROOT}/{asin}.jpg",
    }


async def test_import_preview_reads_tracked_legacy_board_and_only_ranked_unique_asins(
    mock_amazon, board_html,
):
    requests = mock_amazon(board_pages={"1": board_html})

    result = await amazon_product_import.preview_amazon_import(LEGACY_BOARD_URL)

    assert requests and _is_board_path(requests[0].path)
    assert result.keys() == {"title", "url", "products", "notice"}
    assert result["title"] == BOARD_TITLE
    board_url = httpx.URL(result["url"])
    assert board_url.scheme == "https" and board_url.host in {"www.amazon.com", "amazon.com"}
    assert _is_board_path(board_url.path)
    assert result["products"] == [
        _expected_product(FIRST_ASIN, "Linen trousers", 2),
        _expected_product(SECOND_ASIN, "Cotton shirt", 9),
    ]


async def test_import_preview_includes_linked_second_page_without_duplicate_asins(
    mock_amazon, board_html,
):
    next_page = f"""
      <ul class="a-pagination"><li class="a-last">
        <a rel="next" href="{BOARD_PATH}/ref=zg_bs_pg_2?pg=2&amp;tag=fixture">Next page</a>
      </li></ul>
    """
    page_two = '<div id="zg-ordered-list">' + (
        _card(FIRST_ASIN, "Repeated across pages", 51)
        + _card(THIRD_ASIN, "Canvas jacket", 54)
        + "</div>"
    )
    requests = mock_amazon(board_pages={"1": board_html + next_page, "2": page_two})

    result = await amazon_product_import.preview_amazon_import(LEGACY_BOARD_URL)

    assert any(url.params.get("pg") == "2" for url in requests)
    assert result["products"] == [
        _expected_product(FIRST_ASIN, "Linen trousers", 2),
        _expected_product(SECOND_ASIN, "Cotton shirt", 9),
        _expected_product(THIRD_ASIN, "Canvas jacket", 54),
    ]


@pytest.mark.parametrize("authority", [
    "www.amazon.co.uk", "www.amazon.com.example.test", "www.amazon.com@example.test",
    "www.amazon.com:8443",
])
async def test_previews_reject_non_us_amazon_authorities_before_http(mock_amazon, authority):
    requests = mock_amazon()

    with pytest.raises(AmazonSourceError):
        await amazon_product_import.preview_amazon_import(f"https://{authority}{BOARD_PATH}")
    with pytest.raises(AmazonSourceError):
        await amazon_product_import.preview_amazon_gallery(f"https://{authority}/dp/{FIRST_ASIN}")

    assert not requests


async def test_import_preview_of_product_link_returns_one_unranked_product(
    mock_amazon, product_html,
):
    mock_amazon(product_html=product_html)

    result = await amazon_product_import.preview_amazon_import(
        f"{AMAZON}/gp/product/{FIRST_ASIN}?tag=fixture"
    )

    assert result == {
        "title": "Linen trousers",
        "url": PRODUCT_URL,
        "products": [{
            "asin": FIRST_ASIN,
            "url": PRODUCT_URL,
            "title": "Linen trousers",
            "rank": None,
            "image_url": f"{IMAGE_ROOT}/linen-front.jpg",
        }],
        "notice": None,
    }


async def test_gallery_preview_returns_only_current_stills_with_main_photo_first(
    mock_amazon, product_html,
):
    mock_amazon(product_html=product_html)

    result = await amazon_product_import.preview_amazon_gallery(PRODUCT_URL)

    assert result == {
        "asin": FIRST_ASIN,
        "images": [f"{IMAGE_ROOT}/linen-front.jpg", f"{IMAGE_ROOT}/linen-side.jpg"],
    }


@pytest.mark.parametrize(("preview", "url"), [
    (amazon_product_import.preview_amazon_import, LEGACY_BOARD_URL),
    (amazon_product_import.preview_amazon_gallery, PRODUCT_URL),
])
async def test_previews_report_captcha_as_fetch_failure(mock_amazon, preview, url):
    mock_amazon(board_pages={"1": CAPTCHA_HTML}, product_html=CAPTCHA_HTML)

    with pytest.raises(AmazonFetchError) as error:
        await preview(url)

    assert error.value.code == "captcha"
