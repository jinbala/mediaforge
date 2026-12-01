"""Read-only previews of public Amazon US Best Sellers boards and product pages."""

import asyncio
import json
import re
from typing import Literal, TypedDict
from urllib.parse import parse_qs, unquote, urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup, Tag

from mediaforge.models.amazon_image_reference import amazon_image_url
from mediaforge.rag.amazon_research import (
    AMAZON,
    GALLERY_INITIAL,
    AmazonFetchError,
    AmazonSourceError,
    _fetch_page,
    _first_text,
    _image_from_tag,
    _text,
    amazon_public_client,
    normalize_source,
)

_MAX_PRODUCTS = 100
_MAX_IMAGES = 10
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_BOARD_PREFIX = re.compile(r"^/(?:gp/bestsellers|(?:Best-Sellers[\w-]*/)?zgbs)", re.I)
_PRODUCT_PATH = re.compile(
    r"/(?:[^/]+/)?dp/[a-z0-9]{10}(?:/|$)|/gp/product/[a-z0-9]{10}(?:/|$)", re.I | re.ASCII,
)
_RANKED_REF = re.compile(r"/ref=zg_bs_g_([\w-]+?)_d_sccl_\d+(?:/|$)", re.I)
_PRODUCT_LINK = 'a[href*="/dp/" i], a[href*="/gp/product/" i]'
_FACEOUT = ".zg-grid-general-faceout, .zg-item-immersion"
_CARD_WRAPPER = '[id="gridItemRoot"], #zg-ordered-list > li'
_BADGE = ".zg-bdg-text, .zg-badge-text, .zg_rankNumber"
_CARD_TITLE = (".p13n-sc-truncate", '[class*="line-clamp"]', ".zg_title")
_MAIN_IMAGE = "img#landingImage, img#imgBlkFront, img#ebooksImgBlkFront"
_THUMBNAIL = "#altImages li.item img, #imageBlockThumbs img"
_VIDEO = (
    '[class*="video" i], [data-action*="video" i], [data-csa-c-type="video" i], '
    '[aria-label*="video" i], [class*="360" i]'
)
_HIDDEN = (
    '[hidden], .aok-hidden, .a-hidden, template, noscript, '
    '[style*="display:none" i], [style*="display: none" i]'
)
_NOT_BOARD = '[data-cel-widget*="recommend" i], [id*="recommend" i], .a-carousel'
_NOT_RANKED = f"{_HIDDEN}, {_NOT_BOARD}"

# Resolution preference, then the validated URL. Multiple URLs can name the same gallery entry.
type _ImageChoice = tuple[int, str]


class _PreviewProduct(TypedDict):
    asin: str
    url: str
    title: str
    rank: int | None
    image_url: str | None


class _ImportPreview(TypedDict):
    title: str
    url: str
    products: list[_PreviewProduct]
    notice: str | None


class _GalleryPreview(TypedDict):
    asin: str
    images: list[str]


def _normalize_board(source: str) -> str:
    source = source.strip()
    try:
        parsed = urlsplit(source)
        pages = parse_qs(parsed.query, keep_blank_values=True).get("pg", ["1"])
        if _CONTROL.search(source) or pages not in (["1"], ["2"]):
            raise ValueError
        path = re.sub(r"/ref=[^/]*/*$", "", parsed.path, flags=re.I)
    except ValueError as exc:
        raise AmazonSourceError("请输入 Amazon 美国站 Best Sellers 榜单链接。") from exc
    return normalize_source("bestsellers", parsed._replace(path=path).geturl())


def _normalize_product(source: str) -> str:
    try:
        if _PRODUCT_PATH.match(unquote(urlsplit(source.strip()).path)):
            return normalize_source("product", source)
    except ValueError:
        pass
    raise AmazonSourceError("请输入 Amazon 美国站 /dp/ 或 /gp/product/ 商品链接。")


def _board_key(url: str) -> tuple[str, str]:
    parts = urlsplit(url)
    return _BOARD_PREFIX.sub("", parts.path).strip("/").lower(), parts.query


async def _fetch_import_page(
    client: httpx.AsyncClient, mode: Literal["product", "bestsellers"], url: str,
) -> tuple[str, bytes]:
    normalize = _normalize_board if mode == "bestsellers" else _normalize_product
    expected = _board_key(url) if mode == "bestsellers" else url

    def in_scope(candidate: str) -> bool:
        return (_board_key(candidate) if mode == "bestsellers" else candidate) == expected

    async def guard_redirect(response: httpx.Response) -> None:
        if not response.is_redirect or not (location := response.headers.get("location")):
            return
        current = str(response.request.url)
        try:
            target = normalize(urljoin(current, location))
        except ValueError as exc:
            raise AmazonFetchError(
                "Amazon 要求登录、访问验证或跳转到了不支持的页面。", "redirect", current,
            ) from exc
        if not in_scope(target):
            raise AmazonFetchError("Amazon 跳转到了其他榜单或商品。", "redirect", current)
        # The shared fetcher follows redirects itself. Give it only the validated canonical URL.
        response.headers["location"] = target

    hooks = client.event_hooks["response"]
    hooks.append(guard_redirect)
    try:
        final_url, html = await _fetch_page(client, mode, url)
    finally:
        hooks.remove(guard_redirect)
    if not in_scope(final_url):
        raise AmazonFetchError("Amazon 跳转到了其他榜单或商品。", "redirect", url)
    return final_url, html


def _public_soup(html: bytes, url: str) -> BeautifulSoup:
    soup = BeautifulSoup(html, "html.parser", from_encoding="utf-8")
    page_title = (_first_text(soup, "title") or "").lower()
    if (
        page_title == "robot check"
        or soup.select_one('form[action*="validateCaptcha" i], #captchacharacters')
        or soup.find(string=re.compile(r"make sure you.re not a robot", re.I))
        or soup.select_one('img[src*="/captcha/" i]')
    ):
        raise AmazonFetchError("Amazon 返回了访问验证，请稍后重试。", "captcha", url)
    if page_title == "amazon sign-in" or soup.select_one('form[name="signIn" i] #ap_email'):
        raise AmazonFetchError("Amazon 要求登录，无法预览公开页面。", "blocked", url)
    blocked_titles = {"access denied", "request blocked"}
    if page_title in blocked_titles or (_first_text(soup, "h1") or "").lower() in blocked_titles:
        raise AmazonFetchError("Amazon 拒绝了公开页面访问，请稍后重试。", "blocked", url)
    return soup


def _product_links(card: Tag) -> list[tuple[Tag, str, str | None]]:
    links = []
    for link in card.select(_PRODUCT_LINK):
        if link.css.closest(_NOT_RANKED):
            continue
        href = str(link["href"])
        try:
            product_url = _normalize_product(urljoin(AMAZON, href))
        except ValueError:
            continue
        ref = _RANKED_REF.search(href.split("?", 1)[0].split("#", 1)[0])
        links.append((link, product_url, ref[1].lower() if ref else None))
    return links


def _card_rank(card: Tag) -> int | None:
    badges = card.select(_BADGE)
    parent = card.parent
    # Some layouts put the badge next to the faceout rather than inside it.
    if not badges and isinstance(parent, Tag):
        siblings = parent.select(f":scope > :is({_FACEOUT})")
        if len(siblings) == 1 and siblings[0] is card:
            badges = parent.select(
                f":scope > :is({_BADGE}), :scope > :is(.zg-bdg, .zg-badge) :is({_BADGE})"
            )
    ranks = {
        int(match[1]) for badge in badges
        if not badge.css.closest(_NOT_RANKED)
        and (match := re.fullmatch(r"#?\s*([0-9]{1,3})", _text(badge) or ""))
    }
    if len(ranks) == 1:
        rank = ranks.pop()
        if 1 <= rank <= _MAX_PRODUCTS:
            return rank
    return None


def _ranked_card(card: Tag, board_node: str) -> _PreviewProduct | None:
    if card.css.closest(_NOT_RANKED) or (rank := _card_rank(card)) is None:
        return None

    links = _product_links(card)
    if not links:
        return None
    url = links[0][1]
    if board_node.isdigit():
        ranked_links = [(candidate, ref) for _, candidate, ref in links if ref and ref.isdigit()]
        if ranked_links:
            match = next((candidate for candidate, ref in ranked_links if ref == board_node), None)
            if match is None:
                return None
            url = match
    # Cover and title are often two separate links for the same ASIN.
    anchors = [link for link, candidate, _ in links if candidate == url]
    pictures = [
        image for link in anchors for image in link.select("img")
        if not image.css.closest(_NOT_RANKED)
    ]
    one_product = all(candidate == url for _, candidate, _ in links)
    if not pictures and one_product:
        pictures = [
            img for img in card.select("img.p13n-product-image, img.zg-item-image")
            if not img.css.closest(_NOT_RANKED)
        ]
    title = next((name for link in anchors if (name := _first_text(link, *_CARD_TITLE))), None)
    if not title and one_product:
        title = _first_text(card, *_CARD_TITLE)
    if not title:
        title = next((alt for img in pictures if (alt := str(img.get("alt", "")).strip())), None)
    if not title:
        title = next(
            (name for link in anchors if (name := _text(link)) and not name.startswith(("$", "#"))),
            None,
        )
    if not title:
        return None
    image_url = next((src for img in pictures if (src := _still_url(_image_from_tag(img)))), None)
    return {
        "asin": url.rsplit("/", 1)[-1],
        "url": url,
        "title": title[:500],
        "rank": rank,
        "image_url": image_url,
    }


def _parse_board(html: bytes, url: str) -> tuple[str, list[_PreviewProduct], str | None]:
    soup = _public_soup(html, url)
    board, query = _board_key(url)
    node = board.rsplit("/", 1)[-1]
    # Prefer the exact faceout when an outer grid item also contains a separate product link.
    products = _dedupe_products([
        product for selector in (_FACEOUT, _CARD_WRAPPER) for card in soup.select(selector)
        if (product := _ranked_card(card, node)) is not None
    ])
    if not products:
        raise AmazonFetchError("未读取到此 Amazon 榜单的公开排名卡片。", "unreadable", url)
    title = next(
        (
            text for tag in soup.select("h1, h2")
            if (text := _text(tag)) and text.startswith("Best Sellers in ")
        ),
        _first_text(soup, "h1", "title") or "Amazon Best Sellers",
    )
    if not query and len(products) < _MAX_PRODUCTS:
        for link in soup.select('a[href*="pg="]'):
            if link.css.closest(_NOT_RANKED):
                continue
            try:
                candidate = _normalize_board(urljoin(url, str(link["href"])))
            except ValueError:
                continue
            if _board_key(candidate) == (board, "pg=2"):
                return title, products, candidate
    return title, products, None


def _dedupe_products(products: list[_PreviewProduct]) -> list[_PreviewProduct]:
    asins: set[str] = set()
    ranks: set[int] = set()
    ranked = []
    for card in sorted(products, key=lambda row: row["rank"] or 0):
        rank = card["rank"]
        if rank is None or rank in ranks or card["asin"] in asins:
            continue
        ranks.add(rank)
        asins.add(card["asin"])
        ranked.append(card)
    return ranked[:_MAX_PRODUCTS]


def _still_url(value: object) -> str | None:
    url = amazon_image_url(value)
    if url and urlsplit(url).path.lower().endswith((".jpg", ".jpeg", ".png", ".webp")):
        return url
    return None


def _image_key(url: str) -> str:
    return unquote(urlsplit(url).path.rsplit("/", 1)[-1]).split(".", 1)[0]


def _tag_images(image: Tag | None) -> list[_ImageChoice]:
    if image is None or image.css.closest(f"{_VIDEO}, {_HIDDEN}"):
        return []
    choices = []
    if hires := _still_url(image.get("data-old-hires")):
        choices.append((3, hires))
    try:
        sizes = json.loads(str(image.get("data-a-dynamic-image", "{}")))
    except (ValueError, RecursionError):
        sizes = {}
    largest: tuple[int, str] | None = None
    if isinstance(sizes, dict):
        for src, dimensions in sizes.items():
            if (
                isinstance(dimensions, list) and len(dimensions) == 2
                and all(type(size) is int and size > 0 for size in dimensions)
                and (url := _still_url(src))
            ):
                area = dimensions[0] * dimensions[1]
                if largest is None or area > largest[0]:
                    largest = (area, url)
    if largest is not None:
        choices.append((2, largest[1]))
    for key in ("src", "data-src"):
        if url := _still_url(image.get(key)):
            choices.append((1, url))
    return choices


def _initial_gallery(soup: BeautifulSoup) -> tuple[list[_ImageChoice], list[list[_ImageChoice]]]:
    decoder = json.JSONDecoder()
    for script in soup.select("script"):
        raw = script.string or script.get_text()
        if len(raw) > 2_000_000 or not (match := GALLERY_INITIAL.search(raw)):
            continue
        try:
            entries, _ = decoder.raw_decode(raw, match.end())
        except (ValueError, RecursionError):
            continue
        if not isinstance(entries, list):
            continue
        main = []
        images = []
        for entry in entries[:50]:
            if not isinstance(entry, dict) or entry.get("videoUrl") or entry.get("videoId"):
                continue
            labels = " ".join(str(entry.get(key, "")) for key in ("variant", "mediaType", "type"))
            if re.search(r"video|spin|360", labels, re.I):
                continue
            choices = [
                (preference, url) for preference, key in ((3, "hiRes"), (2, "large"), (1, "thumb"))
                if (url := _still_url(entry.get(key)))
            ]
            if choices:
                if str(entry.get("variant", "")).upper() == "MAIN" and not main:
                    main = choices
                else:
                    images.append(choices)
        if main or images:
            return main, images
    return [], []


def _gallery(soup: BeautifulSoup) -> list[str]:
    main, groups = _initial_gallery(soup)
    main.extend(_tag_images(soup.select_one(_MAIN_IMAGE)))
    if main:
        groups.insert(0, main)
    groups.extend(
        choices for tag in soup.select(_THUMBNAIL, limit=50) if (choices := _tag_images(tag))
    )

    # Merge resizing suffixes plus distinct thumbnail IDs Amazon supplies for one image.
    unique: list[tuple[set[str], _ImageChoice]] = []
    for choices in groups:
        keys = {_image_key(url) for _, url in choices}
        best = max(choices, key=lambda choice: choice[0])
        matches = [index for index, (ids, _) in enumerate(unique) if not keys.isdisjoint(ids)]
        if not matches:
            unique.append((keys, best))
            continue
        for index in matches:
            ids, previous = unique[index]
            keys.update(ids)
            if previous[0] >= best[0]:
                best = previous
        unique[matches[0]] = (keys, best)
        for index in reversed(matches[1:]):
            unique.pop(index)
    return [choice[1] for _, choice in unique[:_MAX_IMAGES]]


def _parse_product_page(html: bytes, url: str) -> tuple[_PreviewProduct, list[str]]:
    soup = _public_soup(html, url)
    title = _first_text(soup, "#productTitle", "#ebooksProductTitle")
    if not title:
        raise AmazonFetchError("未读取到 Amazon 商品详情，请核对商品链接。", "unreadable", url)
    images = _gallery(soup)
    og_image = soup.select_one('meta[property="og:image"]')
    fallback = _still_url(og_image.get("content")) if og_image else None
    product: _PreviewProduct = {
        "asin": url.rsplit("/", 1)[-1],
        "url": url,
        "title": title,
        "rank": None,
        "image_url": images[0] if images else fallback,
    }
    return product, images


async def preview_amazon_import(url: str) -> _ImportPreview:
    """Preview the supplied board (and linked page two), or a single product."""
    try:
        source = _normalize_board(url)
    except AmazonSourceError:
        try:
            source = _normalize_product(url)
        except AmazonSourceError as exc:
            raise AmazonSourceError(
                "请输入 Amazon 美国站 Best Sellers 榜单链接或商品链接。"
            ) from exc
        async with amazon_public_client() as client:
            final_url, html = await _fetch_import_page(client, "product", source)
        product, _ = await asyncio.to_thread(_parse_product_page, html, final_url)
        return {"title": product["title"], "url": final_url, "products": [product], "notice": None}

    notice = None
    async with amazon_public_client() as client:
        final_url, html = await _fetch_import_page(client, "bestsellers", source)
        title, products, page_two = await asyncio.to_thread(_parse_board, html, final_url)
        if page_two:
            try:
                second_url, second_html = await _fetch_import_page(client, "bestsellers", page_two)
                _, more, _ = await asyncio.to_thread(_parse_board, second_html, second_url)
                shown_asins = {product["asin"] for product in products}
                shown_ranks = {product["rank"] for product in products}
                new_cards = [
                    card for card in more
                    if card["asin"] not in shown_asins and card["rank"] not in shown_ranks
                ]
                if new_cards:
                    products = _dedupe_products(products + new_cards)
                else:
                    notice = "榜单第 2 页未返回新的排名卡片，已保留第 1 页。"
            except AmazonFetchError as exc:
                notice = f"无法读取榜单第 2 页，已保留第 1 页：{exc}"
    return {"title": title, "url": final_url, "products": products, "notice": notice}


async def preview_amazon_gallery(url: str) -> _GalleryPreview:
    """Return validated still-image URLs from the current product's own gallery."""
    source = _normalize_product(url)
    async with amazon_public_client() as client:
        final_url, html = await _fetch_import_page(client, "product", source)
    product, images = await asyncio.to_thread(_parse_product_page, html, final_url)
    if not images:
        raise AmazonFetchError("此 Amazon 商品没有可读取的公开图库图片。", "unreadable", final_url)
    return {"asin": product["asin"], "images": images}
