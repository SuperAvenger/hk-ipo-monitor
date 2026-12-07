"""
港股打新监控 - 主入口
GitHub Actions 定时运行，采集数据 → 分析评分 → 推送飞书
"""
import json
import logging
import os
import sys
from datetime import datetime
from pathlib import Path

# 添加项目路径
sys.path.insert(0, str(Path(__file__).parent))

import scraper.hkex as hkex_scraper
from scraper.hkex import fetch_all, load_state, save_state
from analyzer.scorer import score_ipo, predict_first_day_return
from analyzer.ai_analyzer import ai_analyze
from notifier.feishu import push_error, push_new_ipo

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).parent.parent
DATA_DIR = REPO_ROOT / "data"
HISTORY_FILE = DATA_DIR / "history.json"
STAGING_DIR = Path(os.environ.get("ARCHIVE_STAGING_DIR", "").strip() or (REPO_ROOT / "archive_staging"))


def load_history() -> dict:
    if HISTORY_FILE.exists():
        return json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
    return {}


def save_history(history: dict):
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    HISTORY_FILE.write_text(json.dumps(history, ensure_ascii=False, indent=2), encoding="utf-8")


def _write_run_stats(stats: dict) -> None:
    try:
        STAGING_DIR.mkdir(parents=True, exist_ok=True)
        (STAGING_DIR / "run-stats.json").write_text(
            json.dumps(stats, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    except OSError:
        pass


def _is_already_listed(ipo: dict) -> bool:
    if ipo.get("is_listed"):
        return True
    listing_date = str(ipo.get("listing_date") or "").strip()
    if listing_date:
        try:
            ld = datetime.strptime(listing_date.replace("/", "-"), "%Y-%m-%d").date()
            if ld < datetime.now().date():
                return True
        except ValueError:
            pass
    return False


def run():
    logger.info("=" * 60)
    logger.info("港股打新监控 - 开始运行")
    logger.info(f"时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")

    # 1. 加载状态
    state = load_state()
    history = load_history()
    logger.info(
        f"已知新股: {len(state.get('ipos', {}))} 只, "
        f"已推送: {sum(1 for v in state.get('ipos', {}).values() if v.get('pushed'))}"
    )

    # 2. 采集数据（失败时发飞书告警并抛出异常，避免 Actions 假绿与归档旧数据）
    logger.info(">>> 采集数据...")
    try:
        ipos = fetch_all()
    except Exception as e:
        logger.error(f"数据采集失败: {e}")
        push_error(f"数据采集失败: {e}")
        _write_run_stats({"error_notified": True, "error": str(e)})
        raise

    # 2b. 回填已知历史新股的最新认购倍数（仅静默更新统计，不触发已上市旧股推送）
    sub_stats = getattr(hkex_scraper, "LAST_SUBSCRIPTION_STATS", {}) or {}
    for code, s_info in sub_stats.items():
        known_entry = state.get("ipos", {}).get(code)
        if not isinstance(known_entry, dict):
            continue
        mult = s_info.get("subscription_multiple") or 0
        if mult > (known_entry.get("subscription_multiple") or 0):
            known_entry["subscription_multiple"] = mult

    if not ipos:
        logger.info("当前无新股数据")
        save_state(state)
        _write_run_stats({
            "fetch_stats": dict(getattr(hkex_scraper, "LAST_FETCH_STATS", {})),
            "new_pushed": 0,
            "hot_pushed": 0,
            "active_ipos": 0,
        })
        return

    logger.info(f"共获取 {len(ipos)} 只新股")

    # 3. 处理每只新股
    current_codes = set()
    new_pushed_this_run = 0
    hot_pushed_this_run = 0
    hkex_docs_state = state.setdefault("hkex_docs", {})

    for ipo in ipos:
        code = ipo.get("code", "")
        if not code:
            continue
        current_codes.add(code)

        # 3a. 检查是否新股
        is_new = code not in state.get("ipos", {})
        old_state = state.get("ipos", {}).get(code, {})

        # 3b. 评分
        score = score_ipo(ipo)
        ipo["predicted_return"] = predict_first_day_return(score, ipo)

        logger.info(f"  {code} {ipo.get('name', '')}: {score['total']}/100 {score['recommendation']}")

        # 3c. 推送判断
        pushed_before = old_state.get("pushed", False)
        hot_pushed = old_state.get("hot_pushed", False)
        new_mult = max(
            ipo.get("subscription_multiple") or 0,
            ipo.get("raw", {}).get("subscription_multiple") or 0 if isinstance(ipo.get("raw"), dict) else 0,
            old_state.get("subscription_multiple") or 0,
        )

        if is_new or not pushed_before:
            logger.info("  → 新股! AI 分析 + 推送通知")
            analysis = ai_analyze(ipo, score)
            pushed_before = push_new_ipo(ipo, score, ai_analysis=analysis)
            if pushed_before:
                new_pushed_this_run += 1
            else:
                logger.warning(f"  {code} 新股通知发送失败, 下次继续重试")
        else:
            # 已推送过，且尚未上市时，认购倍数 >= 500 倍触发热门追加推送
            if new_mult >= 500 and not hot_pushed and not _is_already_listed(ipo):
                logger.info(f"  → 认购 {new_mult} 倍! 热门追加推送")
                from notifier.feishu import push_hot_ipo
                hot_pushed = push_hot_ipo(ipo, new_mult)
                if hot_pushed:
                    hot_pushed_this_run += 1
                else:
                    logger.warning(f"  {code} 热门通知发送失败, 下次继续重试")
            else:
                logger.info(f"  {code} 已推送过, 跳过")

        # 3d. 更新状态与 HKEX 官方文件索引
        apply_dl = ipo.get("apply_deadline", "")
        status = "open"
        if _is_already_listed(ipo):
            status = "listed"
        elif apply_dl:
            try:
                dl = datetime.strptime(apply_dl.replace("/", "-"), "%Y-%m-%d")
                if dl.date() < datetime.now().date():
                    status = "expired"
            except (ValueError, TypeError):
                pass

        state.setdefault("ipos", {})[code] = {
            "name": ipo.get("name", ""),
            "score": score["total"],
            "recommendation": score["recommendation"],
            "subscription_multiple": new_mult,
            "status": status,
            "apply_deadline": apply_dl,
            "listing_date": ipo.get("listing_date", ""),
            "pushed": pushed_before,
            "hot_pushed": hot_pushed,
            "last_seen": datetime.now().isoformat(),
        }

        if ipo.get("hkex_docs"):
            hkex_docs_state[code] = [
                {
                    "news_id": d.get("news_id", ""),
                    "title": d.get("title", ""),
                    "doc_category": d.get("doc_category", ""),
                    "date": d.get("date", ""),
                    "doc_url": d.get("doc_url", ""),
                }
                for d in ipo["hkex_docs"][:5]
            ]

        # 3f. 保存历史
        history[code] = {
            "name": ipo.get("name", ""),
            "score": score,
            "ipo_data": {k: v for k, v in ipo.items() if k != "raw"},
            "updated": datetime.now().isoformat(),
        }

    # 4. 保存状态与运行统计
    save_state(state)
    save_history(history)
    _write_run_stats({
        "fetch_stats": dict(getattr(hkex_scraper, "LAST_FETCH_STATS", {})),
        "new_pushed": new_pushed_this_run,
        "hot_pushed": hot_pushed_this_run,
        "active_ipos": len(current_codes),
    })

    # 5. 生成汇总
    logger.info("=" * 60)
    logger.info(f"监控完成. 共 {len(current_codes)} 只新股")
    for code in sorted(current_codes):
        s = state["ipos"].get(code, {})
        logger.info(f"  {code} {s.get('name', '')}: {s.get('score', 0)}/100 {s.get('recommendation', '')}")

    logger.info("运行结束")


if __name__ == "__main__":
    run()
