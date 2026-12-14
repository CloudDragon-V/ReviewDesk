"""只读取公开商品信息，不访问账号、订单、顾客信息或商品详情页。"""

import http.client
import json
import re
import time
import unicodedata
from collections.abc import Iterable
from decimal import Decimal
from urllib.error import HTTPError, URLError
from urllib.parse import quote, unquote
from urllib.request import Request, urlopen

HOST = "yosekastationery.com"
PAGE_SIZE = 250
MAX_BYTES = 16 * 1024 * 1024
COLUMNS = ("id", "title", "brand", "sku", "price_usd", "source_url")
PRODUCT_URL = re.compile(rf"https://{re.escape(HOST)}/products/([^/?#]+)\?variant=([1-9][0-9]*)")
STATIONERY = re.compile(
    r"\b(?:pens?|pencils?|markers?|highlighters?|crayons?|inks?|refills?|cartridges?|nibs?|"
    r"notebooks?|journals?|diar(?:y|ies)|planners?|calendars?|notepads?|pads?|memo|memos|"
    r"notes?|stickers?|stamps?|tapes?|washi|paper|envelopes?|postcards?|cards?|folders?|"
    r"erasers?|sharpener|rulers?|scissors|glue|clips?|binders?|stationery|stencils?|"
    r"bookmarks?|labels?|letter sets?|brushes|brush|fountain|ballpoint|rollerball)\b",
    re.IGNORECASE,
)


def page(number: int, timeout_seconds: int) -> list:
    """每页仅发一次 HTTPS 请求。超时、限流或响应异常时停止。"""
    url = f"/products.json?limit={PAGE_SIZE}&page={number}"
    print(f"第 {number} 页   https://{HOST}{url}", flush=True)
    start = time.monotonic()
    request = Request(f"https://{HOST}{url}", headers={
        "User-Agent": "ReviewDeskShopping/1.0", "Accept": "application/json",
    })
    try:
        with urlopen(request, timeout=timeout_seconds) as response:
            if response.geturl() != request.full_url or response.status != 200:
                raise ValueError("商店返回了意外的地址或状态，本次已停止。")
            data = bytearray()
            while block := response.read1(65536):
                if time.monotonic() - start > timeout_seconds:
                    raise TimeoutError()
                if len(data) + len(block) > MAX_BYTES:
                    raise ValueError("目录响应超出 16 MiB，已停止读取。")
                data.extend(block)
                if len(data) % (512 * 1024) < len(block):
                    print(f"  已下载 {len(data) // 1024} KiB", flush=True)
    except HTTPError as exc:
        exc.close()
        if exc.code == 429:
            delay = exc.headers.get("Retry-After", "")
            hint = f"至少等待 {delay} 秒" if delay.isdecimal() else "稍后"
            raise ValueError(f"商店暂时限制了访问频率（HTTP 429），请{hint}再试。") from None
        raise ValueError(f"商店返回 HTTP {exc.code}，请稍后再试。") from None
    except (OSError, http.client.HTTPException) as exc:
        reason = exc.reason if isinstance(exc, URLError) else exc
        message = f"无法连接商店（{type(reason).__name__}），请检查网络和系统时间。"
        if isinstance(reason, TimeoutError):
            message = "访问商店超时，请检查网络或调高配置中的 timeout_seconds。"
        raise ValueError(message) from None
    try:
        result = json.loads(data)
    except ValueError:
        raise ValueError("商店未返回有效 JSON，请稍后再试。") from None
    if isinstance(result, dict) and isinstance(result.get("products"), list):
        return result["products"]
    raise ValueError("商品目录格式已变化，找不到 products 数组。")


def field(value: object) -> str:
    """拒绝空字段及含控制字符的值，不用占位数据替代。"""
    if isinstance(value, str) and value.strip() and value.strip().isprintable():
        return value.strip()
    return ""


def key(value: str) -> str:
    """去重时忽略大小写、全半角和多余空格。"""
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def _valid_price(price: str) -> bool:
    return bool(re.fullmatch(r"[0-9]{1,8}(?:\.[0-9]{1,4})?", price)) and Decimal(price) > 0


def _saved(row: object, seen: set[tuple[str, str]]) -> dict[str, str] | None:
    """只复用本示例的商品格式，和在线结果共用五项去重规则。"""
    if not isinstance(row, dict) or row.keys() != set(COLUMNS):
        return None
    data = {name: field(row[name]) for name in COLUMNS}
    match = PRODUCT_URL.fullmatch(data["source_url"])
    if not (all(data.values()) and match and re.fullmatch(r"[1-9][0-9]*", data["id"])
            and _valid_price(data["price_usd"])):
        return None
    handle = unquote(match[1])
    if not field(handle) or "/" in handle or handle in (".", "..") or quote(handle, safe="") != match[1]:
        return None
    identity = {("id", data["id"]), ("title", key(data["title"])), ("handle", key(handle)),
                ("variant", match[2]), ("sku", key(data["sku"]))}
    if seen.intersection(identity):
        return None
    seen.update(identity)
    return data


def select(product: dict, seen: set[tuple[str, str]]) -> dict[str, str] | None:
    """每个商品只选一个可售规格，检查商品、标题、链接、规格和 SKU 的唯一性。"""
    product_id = product.get("id")
    title = field(product.get("title"))
    brand = field(product.get("vendor"))
    handle = field(product.get("handle"))
    variants = product.get("variants")
    if (type(product_id) is not int or product_id <= 0 or not title or not brand or not handle
            or not isinstance(variants, list) or "/" in handle or handle in (".", "..")):
        return None
    category = field(product.get("product_type"))
    if not STATIONERY.search(category + " " + title) or "gift card" in key(title):
        return None
    identity = {("id", str(product_id)), ("title", key(title)), ("handle", key(handle))}
    if seen.intersection(identity):
        return None
    for variant in variants:
        if not isinstance(variant, dict) or variant.get("available") is not True:
            continue
        variant_id = variant.get("id")
        sku = field(variant.get("sku"))
        price = field(variant.get("price"))
        if type(variant_id) is not int or variant_id <= 0 or not sku or not _valid_price(price):
            continue
        selected = identity | {("variant", str(variant_id)), ("sku", key(sku))}
        if seen.intersection(selected):
            continue
        seen.update(selected)
        return {
            "id": str(product_id), "title": title, "brand": brand, "sku": sku, "price_usd": price,
            "source_url": f"https://{HOST}/products/{quote(handle, safe='')}?variant={variant_id}",
        }
    return None


def collect(count: int, max_pages: int, timeout_seconds: int,
            saved: Iterable[object] = ()) -> list[dict[str, str]]:
    """从历史记录开始，未达标才请求目录，收齐立即停止。"""
    rows: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for item in saved:
        row = _saved(item, seen)
        if row:
            rows.append(row)
            if len(rows) == count:
                print(f"已从本地取得 {count} 款，无需联网。", flush=True)
                return rows
    print(f"本地复用 {len(rows)} 款，正在从 Yoseka Stationery 补齐 {count - len(rows)} 款。", flush=True)
    for number in range(1, max_pages + 1):
        if number > 1:
            time.sleep(2)
        products = page(number, timeout_seconds)
        print(f"  收到 {len(products)} 款商品，正在核对类别、库存、SKU 和价格。", flush=True)
        for product in products:
            if not isinstance(product, dict):
                continue
            row = select(product, seen)
            if row:
                rows.append(row)
                if len(rows) % 10 == 0 or len(rows) == count:
                    print(f"  已确认 {len(rows)}/{count} 款不同的在售文具。", flush=True)
                if len(rows) == count:
                    return rows
        if len(products) < PAGE_SIZE:
            break
    raise ValueError(f"仅找到 {len(rows)} 款符合条件的商品，未达到 {count} 款。本次未导出文件。")
