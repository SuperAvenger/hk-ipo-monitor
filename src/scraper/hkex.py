"""
港股新股数据采集 - 多源聚合
数据源:
  1. AAStocks 即将上市 & 今日暗盘列表 (主数据源, 结构化, 免费)
  2. AAStocks 主页 & 近期新股表现 (补充超额认购倍数、一手中签率、稳中一手、行业)
  3. AAStocks 新股公司概要详情页 (补充保荐人、包销商、上市市值、香港公开发售股数)
  4. 港交所披露易 titleSearchServlet API 官方分类查询 (searchType=1: t1=30000/t2=30700 招股文件 + t1=10000/t2=15100 配发结果)
  5. 雪球 IPO (可选补充, 云机房 IP 大概率 403)
"""
import json
import re
import subprocess
import time
import logging
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

import requests
from bs4 import BeautifulSoup

logger = logging.getLogger(__name__)

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

DATA_DIR = Path(__file__).parent.parent.parent / "data"
HKEX_SEARCH_URL = "https://www1.hkexnews.hk/search/titleSearchServlet.do"
HKEX_DOC_BASE = "https://www1.hkexnews.hk"
HKEX_REFERER = "https://www1.hkexnews.hk/search/titlesearch.xhtml?lang=zh"
AASTOCKS_LIST_URL = "http://www.aastocks.com/sc/stocks/market/ipo/upcomingipo/company-summary"
AASTOCKS_MAIN_URL = "http://www.aastocks.com/sc/stocks/market/ipo/mainpage.aspx"
AASTOCKS_LISTED_URL = "http://www.aastocks.com/sc/stocks/market/ipo/listedipo.aspx"

# 港交所官方分类码 (searchType=1): 精准命中新股招股文件与配发结果
HKEX_IPO_CATEGORIES = [
    ("prospectus", "30000", "-2", "30700", "上市文件-發售以供認購"),
    ("allotment", "10000", "5", "15100", "公告-配發結果"),
]

# HKEX API 请求间隔 (秒) — 避免触发 rate limit
HKEX_REQUEST_DELAY = 3.5

# 运行期采集健康度统计（供 main.py / archive_run.py 写入 Step Summary）
LAST_FETCH_STATS: dict = {}
LAST_SUBSCRIPTION_STATS: dict[str, dict] = {}


def _get_session() -> requests.Session:
    s = requests.Session()
    s.headers.update({
        "User-Agent": USER_AGENT,
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    })
    return s


def _safe_int(s: str) -> Optional[int]:
    if not s or s.strip() in ("N/A", "-", "--"):
        return None
    try:
        return int(s.replace(",", "").replace(" ", ""))
    except ValueError:
        return None


def _safe_float(s: str) -> Optional[float]:
    if not s or s.strip() in ("N/A", "-", "--"):
        return None
    cleaned = re.sub(r"[^\d.\-]", "", s.replace(",", ""))
    if not cleaned:
        return None
    try:
        return float(cleaned)
    except ValueError:
        return None


def _extract_hk_code(text: str) -> str:
    m = re.search(r"(\d{5})\.HK", text or "", re.IGNORECASE)
    if m:
        return m.group(1)
    m2 = re.search(r"\b(\d{5})\b", text or "")
    return m2.group(1) if m2 else ""


def _clean_aastocks_name(cell_text: str) -> str:
    name = re.sub(r"\d{5}\.HK", "", cell_text or "", flags=re.IGNORECASE)
    name = re.sub(r"(?:今日暗盘|跌穿上市价|升穿上市价|\d+日后截止招股|今日截止招股|今日上市)", "", name)
    return re.sub(r"\s+", " ", name).strip()


# ── AAStocks: 即将上市 + 今日暗盘新股列表 (主数据源) ───────────

def fetch_aastocks_upcoming() -> list[dict]:
    """
    从 AAStocks 获取即将上市及今日暗盘的新股列表。
    数据结构化、稳定、免费, 包含招股价/每手/入场费/上市日期等。
    """
    try:
        resp = requests.get(
            AASTOCKS_LIST_URL,
            headers={"User-Agent": USER_AGENT},
            timeout=20,
        )
        resp.raise_for_status()
    except Exception as e:
        logger.warning(f"AAStocks fetch failed: {e}")
        return []

    soup = BeautifulSoup(resp.text, "html.parser")
    ipos_by_code: dict[str, dict] = {}

    for table in soup.find_all("table"):
        rows = table.find_all("tr")
        if len(rows) < 2:
            continue
        headers = [c.get_text(" ", strip=True) for c in rows[0].find_all(["th", "td"])]
        blob = " ".join(headers)
        is_upcoming_table = ("招股价" in blob and "上市日期" in blob)
        is_grey_table = ("上市价" in blob and "暗盘" in blob and "每手" in blob)
        if not is_upcoming_table and not is_grey_table:
            continue

        def col(name_substr: str) -> int:
            for i, h in enumerate(headers):
                if name_substr in h:
                    return i
            return -1

        i_name = col("公司名称")
        i_ind = col("行业")
        i_price = col("招股价") if is_upcoming_table else col("上市价")
        i_lot = col("每手")
        i_fee = col("入场费")
        i_deadline = col("招股截止")
        i_grey = col("暗盘日期") if is_upcoming_table else -1
        i_listdate = col("上市日期")

        for tr in rows[1:]:
            cells = [c.get_text(" ", strip=True) for c in tr.find_all(["td", "th"])]
            if i_name < 0 or len(cells) <= i_name:
                continue
            code = _extract_hk_code(cells[i_name])
            if not code:
                continue
            name = _clean_aastocks_name(cells[i_name])

            def cell(idx: int) -> str:
                return cells[idx].strip() if 0 <= idx < len(cells) else ""

            ind = cell(i_ind)
            if ind == "N/A":
                ind = ""
            price_val = cell(i_price)
            if price_val in ("N/A", "待定"):
                price_val = ""

            existing = ipos_by_code.get(code)
            ipo = {
                "code": code,
                "name": name or (existing.get("name", "") if existing else ""),
                "industry": ind or (existing.get("industry", "") if existing else ""),
                "price_range": price_val or (existing.get("price_range", "") if existing else ""),
                "lot_size": _safe_int(cell(i_lot)) or (existing.get("lot_size") if existing else None),
                "entry_fee": _safe_float(cell(i_fee)) or (existing.get("entry_fee") if existing else None),
                "apply_deadline": cell(i_deadline) or (existing.get("apply_deadline", "") if existing else ""),
                "grey_market_date": cell(i_grey) if is_upcoming_table else (
                    "今日暗盘" if "今日暗盘" in cells[i_name] else (existing.get("grey_market_date", "") if existing else "")
                ),
                "listing_date": cell(i_listdate) or (existing.get("listing_date", "") if existing else ""),
                "source": "aastocks",
                "detail_url": f"{AASTOCKS_LIST_URL}?symbol={code}",
            }
            ipos_by_code[code] = ipo

    ipos = list(ipos_by_code.values())
    logger.info(f"AAStocks: found {len(ipos)} upcoming/grey-market IPOs")
    return ipos


# ── AAStocks: 超额认购倍数、中签率、已上市清单 (替代 403 雪球) ──

def _parse_aastocks_stats_tables(html: str, mark_listed: bool = False) -> dict[str, dict]:
    soup = BeautifulSoup(html, "html.parser")
    stats: dict[str, dict] = {}
    for table in soup.find_all("table"):
        rows = table.find_all("tr")
        if len(rows) < 2:
            continue
        headers = [c.get_text(" ", strip=True) for c in rows[0].find_all(["th", "td"])]
        blob = " ".join(headers)
        if not any(k in blob for k in ("超额", "中签率", "招股价")):
            continue
        if len(headers) > 16:
            continue

        def col(substr: str) -> int:
            for i, h in enumerate(headers):
                if substr in h.replace(" ", ""):
                    return i
            return -1

        i_code = col("代号")
        i_name = col("公司名称")
        if i_name < 0:
            i_name = col("名称")
        i_ind = col("行业")
        i_sub = col("超额")
        i_rate = col("中签率")
        i_stable = col("稳中")
        i_list = col("上市日期")
        i_price = col("上市价")
        if i_price < 0:
            i_price = col("定价")

        for tr in rows[1:]:
            cells = [c.get_text(" ", strip=True) for c in tr.find_all(["td", "th"])]
            if len(cells) < 3:
                continue
            code = ""
            if 0 <= i_code < len(cells):
                code = _extract_hk_code(cells[i_code])
            if not code and 0 <= i_name < len(cells):
                code = _extract_hk_code(cells[i_name])
            if not code:
                continue

            def cell(idx: int) -> str:
                return cells[idx].strip() if 0 <= idx < len(cells) else ""

            entry = stats.setdefault(code, {})
            if mark_listed:
                entry["is_listed"] = True
            sub_val = _safe_float(cell(i_sub)) if i_sub >= 0 else None
            if sub_val is not None and sub_val > 0:
                entry["subscription_multiple"] = sub_val
            if i_rate >= 0 and cell(i_rate) not in ("", "N/A", "-"):
                entry["one_lot_rate"] = cell(i_rate)
            if i_stable >= 0 and cell(i_stable) not in ("", "N/A", "-"):
                entry["stable_one_lot"] = cell(i_stable)
            if i_ind >= 0 and cell(i_ind) not in ("", "N/A", "-"):
                entry["industry"] = cell(i_ind)
            if i_list >= 0 and cell(i_list) not in ("", "N/A", "-"):
                entry["listing_date"] = cell(i_list)
            if i_price >= 0 and cell(i_price) not in ("", "N/A", "-", "待定"):
                entry["ipo_price"] = cell(i_price)
    return stats


def fetch_aastocks_subscription_stats() -> dict[str, dict]:
    """
    从 AAStocks IPO 主页与已上市新股页提取超额认购倍数、一手中签率、行业与已上市标记。
    """
    merged: dict[str, dict] = {}
    sources = (
        (AASTOCKS_MAIN_URL, False),
        (AASTOCKS_LISTED_URL, True),
    )
    for url, mark_listed in sources:
        try:
            resp = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=15)
            resp.raise_for_status()
            parsed = _parse_aastocks_stats_tables(resp.text, mark_listed=mark_listed)
            for code, info in parsed.items():
                cur = merged.setdefault(code, {})
                for k, v in info.items():
                    if v not in (None, "", 0) or k == "is_listed":
                        cur[k] = v
        except Exception as e:
            logger.warning(f"AAStocks stats fetch failed ({url}): {e}")
    logger.info(f"AAStocks subscription stats: {len(merged)} codes parsed")
    return merged


def fetch_aastocks_company_detail(code: str) -> dict:
    """
    从 AAStocks 个股 IPO 概要页补充保荐人、包销商、上市市值、香港公开发售股数与招股日期。
    """
    url = f"{AASTOCKS_LIST_URL}?symbol={code}"
    try:
        resp = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=15)
        resp.raise_for_status()
    except Exception as e:
        logger.debug(f"AAStocks detail fetch failed for {code}: {e}")
        return {}

    soup = BeautifulSoup(resp.text, "html.parser")
    detail: dict = {}
    for table in soup.find_all("table"):
        rows = table.find_all("tr")
        if not (2 <= len(rows) <= 25):
            continue
        for tr in rows:
            cells = [c.get_text(" ", strip=True) for c in tr.find_all(["td", "th"])]
            if len(cells) != 2:
                continue
            k, v = cells[0].strip(), cells[1].strip()
            if not k or not v or v in ("N/A", "-", "--"):
                continue
            if "保荐人" in k and not detail.get("sponsor"):
                detail["sponsor"] = v
            elif "包销商" in k and not detail.get("underwriter"):
                detail["underwriter"] = v[:180]
            elif "上市市值" in k and not detail.get("market_cap"):
                detail["market_cap"] = v
            elif "香港配售股份数目" in k and not detail.get("public_lots"):
                detail["public_lots"] = v
            elif k == "上市日期" and not detail.get("listing_date"):
                detail["listing_date"] = v
            elif k == "招股日期" and "-" in v and not detail.get("subscription_start"):
                parts = [p.strip() for p in v.split("-", 1)]
                if len(parts) == 2:
                    detail["subscription_start"] = parts[0]
                    detail["subscription_end"] = parts[1]
            elif k == "招股价" and v != "待定" and not detail.get("price_range"):
                detail["price_range"] = v
    return detail


# ── 港交所: curl 封装 + 官方分类查询 (searchType=1) ────────────

def _curl_get(url: str, timeout: int = 20) -> Optional[dict]:
    """
    用 curl 发请求 (HKEX API 对 Python requests 有 TLS 指纹限制)。
    返回解析后的 JSON dict, 失败返回 None。
    """
    try:
        result = subprocess.run(
            [
                "curl", "-sS", "-m", str(timeout), url,
                "-H", f"User-Agent: {USER_AGENT}",
                "-H", f"Referer: {HKEX_REFERER}",
            ],
            capture_output=True, text=True, timeout=timeout + 5
        )
        if result.returncode != 0 or not result.stdout.strip():
            return None
        return json.loads(result.stdout)
    except (subprocess.TimeoutExpired, json.JSONDecodeError, Exception) as e:
        logger.warning(f"curl request failed: {e}")
        return None


def _parse_hkex_date(date_str: str) -> Optional[datetime]:
    """解析港交所 DATE_TIME 字段 (如 '07/12/2026 06:18')。"""
    if not date_str:
        return None
    for fmt in ("%d/%m/%Y %H:%M", "%d/%m/%Y"):
        try:
            return datetime.strptime(date_str.strip(), fmt)
        except ValueError:
            continue
    return None


def fetch_hkex_ipo_docs(days_back: int = 21) -> list[dict]:
    """
    从港交所披露易按官方文件分类 (searchType=1) 拉取新股招股文件 (t1=30000/t2=30700)
    与新股配发结果 (t1=10000/t2=15100), 过滤 ETF、结构性产品、供股与上市后公告。
    """
    today = datetime.now()
    from_date = (today - timedelta(days=days_back)).strftime("%Y%m%d")
    to_date = today.strftime("%Y%m%d")

    all_docs: list[dict] = []
    seen_ids: set[str] = set()

    for i, (category_key, t1code, t2gcode, t2code, label) in enumerate(HKEX_IPO_CATEGORIES):
        if i > 0:
            time.sleep(HKEX_REQUEST_DELAY)

        try:
            url = (
                f"{HKEX_SEARCH_URL}?"
                f"sortDir=0&sortByDate=desc&category=0&market=SEHK&stockId=-1"
                f"&documentType=-1&fromDate={from_date}&toDate={to_date}"
                f"&title=&searchType=1"
                f"&t1code={t1code}&t2Gcode={t2gcode}&t2code={t2code}&rowRange=50&lang=ZH"
            )
            data = _curl_get(url)

            if not data or data.get("result") in (None, "null"):
                logger.info(f"HKEX {label} (t1={t1code}/t2={t2code}): 0 results")
                continue

            results = json.loads(data["result"])
            matched_in_cat = 0

            for r in results:
                news_id = str(r.get("NEWS_ID", ""))
                if not news_id or news_id in seen_ids:
                    continue
                seen_ids.add(news_id)

                stock_code = _clean_stock_code(r.get("STOCK_CODE", ""))
                if not stock_code:
                    continue

                title = (r.get("TITLE") or "").strip()
                long_text = (r.get("LONG_TEXT") or "").strip()
                stock_name = (r.get("STOCK_NAME") or "").strip()

                if _is_structured_or_etf(stock_code, stock_name, title):
                    continue
                if _is_post_ipo_doc(title, long_text):
                    continue
                # 配发结果分类中过滤供股/公开售股等再融资公告
                if category_key == "allotment" and ("供股" in title or "供股" in long_text):
                    continue

                doc = {
                    "news_id": news_id,
                    "stock_code": stock_code,
                    "stock_name": stock_name,
                    "title": title,
                    "doc_type": long_text,
                    "doc_category": category_key,
                    "date": r.get("DATE_TIME", ""),
                    "file_link": r.get("FILE_LINK", ""),
                    "file_info": r.get("FILE_INFO", ""),
                    "keyword_matched": label,
                    "source": "hkex",
                    "doc_url": f"{HKEX_DOC_BASE}{r.get('FILE_LINK', '')}"
                               if r.get("FILE_LINK") else "",
                }
                all_docs.append(doc)
                matched_in_cat += 1

            logger.info(
                f"HKEX {label} (t1={t1code}/t2={t2code}): {len(results)} raw -> {matched_in_cat} IPO docs"
            )

        except Exception as e:
            logger.warning(f"HKEX search for '{label}' failed: {e}")
            continue

    logger.info(f"HKEX total: {len(all_docs)} IPO-related documents")
    return all_docs


def _clean_stock_code(raw: str) -> str:
    """清理股票代码, 提取5位数字; 多个代码取第一个"""
    if not raw:
        return ""
    raw = re.sub(r"<br\s*/?>", " ", raw)
    match = re.search(r"(\d{5})", raw)
    if match:
        return match.group(1)
    match = re.search(r"(\d{4})", raw)
    if match:
        return match.group(1).zfill(5)
    return ""


def _is_structured_or_etf(code: str, name: str, title: str) -> bool:
    """判断是否为结构性产品 (牛熊证/窝轮) 或 ETF。"""
    if len(code) > 5:
        return True

    combined = f"{name} {title}".lower()
    etf_keywords = ["基金", "etf", "spdr", "信托", "trust", "fund"]
    struct_keywords = ["牛熊證", "認購證", "認沽證", "warrants", "cbbc",
                       "structured product", "杠杆"]

    for kw in etf_keywords:
        if kw in combined:
            return True
    for kw in struct_keywords:
        if kw in combined:
            return True
    return False


def _is_post_ipo_doc(title: str, doc_type: str) -> bool:
    """判断是否为上市后公司公告（如首次公開發售後購股權計劃）。"""
    combined = f"{title} {doc_type}"
    post_ipo_patterns = [
        "首次公開發售後",
        "首次公開招股後",
        "IPO後",
        "post-IPO",
        "post IPO",
    ]
    for pattern in post_ipo_patterns:
        if pattern in combined:
            return True
    return False


# ── 雪球: IPO 列表 (可选降级补充) ──────────────────────────────

def fetch_xueqiu_ipo_list() -> list[dict]:
    """从雪球获取港股新股列表。云主机 IP 大概率 403, 失败静默返回空列表。"""
    session = _get_session()
    session.headers.update({
        "Origin": "https://xueqiu.com",
        "Referer": "https://xueqiu.com/",
    })
    try:
        session.get("https://xueqiu.com/", timeout=8)
        time.sleep(0.5)

        url = "https://stock.xueqiu.com/v5/stock/ipo/query.json"
        params = {
            "page": "1", "size": "30",
            "order": "ipo_date", "order_by": "desc",
            "market": "hk",
        }
        resp = session.get(url, params=params, timeout=10)
        if resp.status_code != 200:
            logger.info(f"Xueqiu optional source unavailable (HTTP {resp.status_code}); using AAStocks stats")
            return []

        data = resp.json()
        ipos = []
        for item in data.get("data", {}).get("list", []):
            symbol = item.get("symbol", "")
            code = re.sub(r"[^0-9]", "", symbol).zfill(5)
            ipos.append({
                "code": code,
                "name": item.get("name", ""),
                "ipo_price": item.get("ipo_price", ""),
                "price_range": f"{item.get('ipo_price_min', '')}-{item.get('ipo_price_max', '')}",
                "listing_date": _ts_to_date(item.get("listing_date")),
                "subscription_start": _ts_to_date(item.get("sub_start_date")),
                "subscription_end": _ts_to_date(item.get("sub_end_date")),
                "subscription_multiple": item.get("over_subscribe_rate", 0),
                "cornerstone": item.get("cornerstone_investor", ""),
                "industry": item.get("industry", ""),
                "lot_size": item.get("lot_size", 0),
                "fundraise": item.get("fund_raising_amount", 0),
                "source": "xueqiu",
                "raw": item,
            })
        logger.info(f"Xueqiu: found {len(ipos)} IPOs")
        return ipos
    except Exception as e:
        logger.info(f"Xueqiu optional source skipped: {e}")
        return []


def fetch_dark_pool_price(symbol: str) -> Optional[dict]:
    """获取暗盘行情"""
    session = _get_session()
    session.headers.update({"Referer": "https://xueqiu.com/"})
    try:
        session.get("https://xueqiu.com/", timeout=10)
        time.sleep(0.5)
        resp = session.get(
            "https://stock.xueqiu.com/v5/stock/quote.json",
            params={"symbol": symbol, "extend": "detail"},
            timeout=15,
        )
        data = resp.json().get("data", {}).get("quote", {})
        if data:
            return {
                "symbol": symbol,
                "current": data.get("current"),
                "percent": data.get("percent"),
                "high": data.get("high"),
                "low": data.get("low"),
                "volume": data.get("volume"),
                "amount": data.get("amount"),
            }
    except Exception as e:
        logger.error(f"Dark pool fetch for {symbol} failed: {e}")
    return None


def _ts_to_date(ts) -> str:
    if not ts:
        return ""
    try:
        ts = int(ts)
        if ts > 1e12:
            ts = ts / 1000
        return datetime.fromtimestamp(ts).strftime("%Y-%m-%d")
    except (ValueError, TypeError, OSError):
        return str(ts)


# ── 状态管理 ─────────────────────────────────────────────────

STATE_FILE = DATA_DIR / "state.json"


def load_state() -> dict:
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    return {"ipos": {}, "hkex_docs": {}, "last_check": None}


def save_state(state: dict):
    state["last_check"] = datetime.now().isoformat()
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def get_new_ipos(current_codes: set[str], state: dict) -> set[str]:
    known = set(state.get("ipos", {}).keys())
    return current_codes - known


def should_push_subscription(code: str, new_mult: float, state: dict) -> bool:
    thresholds = [10, 50, 100, 500, 1000, 3000]
    old_mult = state.get("ipos", {}).get(code, {}).get("subscription_multiple", 0)
    for t in thresholds:
        if old_mult < t <= new_mult:
            return True
    return False


# ── 汇总采集 ─────────────────────────────────────────────────

def _merge_enrichment(target: dict, extra: dict) -> None:
    """将补充字段安全合入已有 IPO 记录，不覆盖已有有效主值（认购倍数取较大值）。"""
    for field in (
        "industry", "price_range", "ipo_price", "listing_date",
        "subscription_start", "subscription_end", "sponsor", "underwriter",
        "market_cap", "public_lots", "cornerstone", "one_lot_rate",
        "stable_one_lot", "fundraise",
    ):
        val = extra.get(field)
        if val not in (None, "", 0, "N/A") and not target.get(field):
            target[field] = val
    extra_mult = extra.get("subscription_multiple") or 0
    cur_mult = target.get("subscription_multiple") or 0
    if extra_mult > cur_mult:
        target["subscription_multiple"] = extra_mult
    if extra.get("is_listed"):
        target["is_listed"] = True


def fetch_all() -> list[dict]:
    """
    汇总所有数据源, 返回合并后的新股列表。
    主数据源: AAStocks 即将上市/今日暗盘 + 详情页(保荐人/公开发售) + 主页/已上市页(超额认购倍数)
    官方源: 港交所披露易官方分类查询 (招股文件 30700 + 配发结果 15100)
    可选补充: 雪球 (403 时静默跳过)
    """
    aastocks_ipos = fetch_aastocks_upcoming()
    sub_stats = fetch_aastocks_subscription_stats()
    LAST_SUBSCRIPTION_STATS.clear()
    LAST_SUBSCRIPTION_STATS.update(sub_stats)

    hkex_docs = fetch_hkex_ipo_docs(days_back=21)
    hkex_by_code: dict[str, list] = {}
    for doc in hkex_docs:
        code = doc["stock_code"]
        if code:
            hkex_by_code.setdefault(code, []).append(doc)

    xueqiu_ipos = fetch_xueqiu_ipo_list()
    listed_codes = {code for code, info in sub_stats.items() if info.get("is_listed")}

    merged_by_code: dict[str, dict] = {}
    detail_enriched = 0

    for idx, ipo in enumerate(aastocks_ipos):
        code = ipo["code"]
        if code in sub_stats:
            _merge_enrichment(ipo, sub_stats[code])
        if idx > 0:
            time.sleep(0.25)
        detail = fetch_aastocks_company_detail(code)
        if detail:
            _merge_enrichment(ipo, detail)
            detail_enriched += 1
        if code in hkex_by_code:
            ipo["hkex_docs"] = hkex_by_code[code]
        merged_by_code[code] = ipo

    # 修复旧版 bug：雪球若可用，不仅补充缺失新股，也会回填已有新股的认购倍数/基石/募资额
    for xq in xueqiu_ipos:
        code = xq["code"]
        if code in merged_by_code:
            _merge_enrichment(merged_by_code[code], xq)
        elif code not in listed_codes:
            if code in hkex_by_code:
                xq["hkex_docs"] = hkex_by_code[code]
            merged_by_code[code] = xq

    # 仅将近 7 天新刊发招股文件 (t2=30700) 且未上市的新股作为 hkex_only 补充，避免历史旧股误触发推送
    fresh_cutoff = datetime.now() - timedelta(days=7)
    hkex_only_added = 0
    for code, docs in hkex_by_code.items():
        if code in merged_by_code or code in listed_codes:
            continue
        fresh_prospectus = [
            d for d in docs
            if d.get("doc_category") == "prospectus"
            and (_parse_hkex_date(d.get("date", "")) or datetime.min) >= fresh_cutoff
        ]
        if not fresh_prospectus:
            continue
        first_doc = fresh_prospectus[0]
        entry = {
            "code": code,
            "name": first_doc.get("stock_name") or first_doc["title"],
            "source": "hkex_only",
            "hkex_docs": docs,
            "ipo_price": "",
            "price_range": "",
            "listing_date": "",
            "subscription_start": "",
            "subscription_end": "",
            "subscription_multiple": 0,
            "cornerstone": "",
            "industry": "",
            "lot_size": 0,
            "fundraise": 0,
        }
        if code in sub_stats:
            _merge_enrichment(entry, sub_stats[code])
        merged_by_code[code] = entry
        hkex_only_added += 1

    LAST_FETCH_STATS.clear()
    LAST_FETCH_STATS.update({
        "aastocks_upcoming": len(aastocks_ipos),
        "aastocks_detail_enriched": detail_enriched,
        "aastocks_subscription_codes": len(sub_stats),
        "aastocks_subscription_nonzero": sum(
            1 for v in sub_stats.values() if (v.get("subscription_multiple") or 0) > 0
        ),
        "hkex_docs": len(hkex_docs),
        "hkex_stocks": len(hkex_by_code),
        "hkex_only_added": hkex_only_added,
        "xueqiu_ipos": len(xueqiu_ipos),
        "merged_total": len(merged_by_code),
    })

    merged = list(merged_by_code.values())
    logger.info(
        f"Merged: {len(merged)} total IPOs "
        f"(aastocks={len(aastocks_ipos)}, sub_stats={len(sub_stats)}, "
        f"hkex={len(hkex_docs)} docs/{len(hkex_by_code)} stocks, xueqiu={len(xueqiu_ipos)})"
    )
    return merged
