#!/usr/bin/env python3
"""Build an append-only monthly archive bundle and Step Summary for hk-ipo-monitor runs."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional
from zoneinfo import ZoneInfo

REPO_ROOT = Path(__file__).resolve().parent.parent
PROJECT_NAME = "hk-ipo-monitor"
DEFAULT_SCHEDULED_CRON = "17 2 * * *"


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _estimate_schedule_delay_minutes(utc_dt: datetime, cron_expr: str) -> Optional[int]:
    parts = cron_expr.strip().split()
    if len(parts) != 5:
        return None
    try:
        minute = int(parts[0])
        hour = int(parts[1])
    except ValueError:
        return None
    candidate = utc_dt.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if candidate > utc_dt:
        candidate -= timedelta(days=1)
    return max(0, int((utc_dt - candidate).total_seconds() // 60))


def _load_run_stats(staging_dir: Path) -> dict[str, Any]:
    stats_file = staging_dir / "run-stats.json"
    if not stats_file.exists():
        return {}
    try:
        data = json.loads(stats_file.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def format_step_summary(run_meta: dict[str, Any], run_dir: Path) -> str:
    delay = run_meta.get("schedule_delay_minutes")
    delay_text = f"{delay} min" if isinstance(delay, int) else "N/A"
    fetch_stats = (run_meta.get("run_stats") or {}).get("fetch_stats") or {}
    lines = [
        "## 🇭🇰 HK IPO Monitor Run Summary",
        "",
        "| Metric | Value |",
        "|---|---|",
        f"| Trigger | `{run_meta.get('trigger_event', 'local')}` (`{run_meta.get('scheduled_cron')}`) |",
        f"| Executed (Local) | `{run_meta.get('executed_at_local')}` |",
        f"| Schedule Delay | `{delay_text}` |",
        f"| Tracked IPOs | **{run_meta.get('tracked_ipo_count', 0)}** (pushed: {run_meta.get('pushed_count', 0)}, hot: {run_meta.get('hot_pushed_count', 0)}) |",
        f"| HKEX Docs Indexed | **{run_meta.get('hkex_docs_count', 0)}** stocks |",
        f"| History Records | **{run_meta.get('history_record_count', 0)}** |",
        f"| Archive Path | `{run_dir.name}` |",
    ]
    if fetch_stats:
        lines.extend([
            "",
            "### Data Source Health",
            "",
            "| Source | Count |",
            "|---|---:|",
            f"| AAStocks Upcoming/Grey | {fetch_stats.get('aastocks_upcoming', 0)} |",
            f"| AAStocks Detail Enriched | {fetch_stats.get('aastocks_detail_enriched', 0)} |",
            f"| AAStocks Subscription Non-Zero | {fetch_stats.get('aastocks_subscription_nonzero', 0)} / {fetch_stats.get('aastocks_subscription_codes', 0)} |",
            f"| HKEX Official Docs (30700/15100) | {fetch_stats.get('hkex_docs', 0)} ({fetch_stats.get('hkex_stocks', 0)} stocks) |",
            f"| Xueqiu (optional) | {fetch_stats.get('xueqiu_ipos', 0)} |",
        ])
        if fetch_stats.get("hkex_docs", 0) == 0:
            lines.extend(["", "> ⚠️ **Warning**: HKEX official IPO search returned 0 documents in this run."])
    return "\n".join(lines) + "\n"


def _write_step_summary(markdown: str) -> None:
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY", "").strip()
    if not summary_path:
        return
    try:
        with open(summary_path, "a", encoding="utf-8") as fh:
            fh.write(markdown)
    except OSError:
        pass


def build_archive_bundle(
    data_dir: Optional[Path] = None,
    bundle_root: Optional[Path] = None,
    now_utc: Optional[datetime] = None,
    run_id: Optional[str] = None,
    staging_dir: Optional[Path] = None,
) -> Path:
    tz_name = os.environ.get("APP_TIMEZONE", "Asia/Shanghai")
    tz = ZoneInfo(tz_name)
    utc_dt = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
    local_dt = utc_dt.astimezone(tz)
    scheduled_cron = os.environ.get("SCHEDULED_CRON", "").strip() or DEFAULT_SCHEDULED_CRON

    src_data = Path(data_dir) if data_dir else Path(os.environ.get("DATA_DIR", "").strip() or (REPO_ROOT / "data"))
    root_dir = Path(bundle_root) if bundle_root else Path(
        os.environ.get("ARCHIVE_BUNDLE_DIR", "").strip() or (REPO_ROOT / "archive_bundle")
    )
    stg_dir = Path(staging_dir) if staging_dir else Path(
        os.environ.get("ARCHIVE_STAGING_DIR", "").strip() or (REPO_ROOT / "archive_staging")
    )

    resolved_run_id = run_id or os.environ.get("GITHUB_RUN_ID", "").strip() or f"local-{int(time.time())}"
    run_dir = (
        root_dir
        / PROJECT_NAME
        / local_dt.strftime("%Y-%m")
        / local_dt.strftime("%Y-%m-%d")
        / f"{local_dt.strftime('%H%M')}_run-{resolved_run_id}"
    )
    run_dir.mkdir(parents=True, exist_ok=True)

    files_sha256: dict[str, str] = {}
    tracked_ipo_count = 0
    pushed_count = 0
    hot_pushed_count = 0
    hkex_docs_count = 0
    history_record_count = 0

    state_src = src_data / "state.json"
    if not state_src.exists():
        raise FileNotFoundError(f"Expected state file not found: {state_src}")

    state_dst = run_dir / "state.json"
    shutil.copy2(state_src, state_dst)
    files_sha256["state.json"] = _sha256_file(state_dst)
    state_data = json.loads(state_dst.read_text(encoding="utf-8"))
    ipos = state_data.get("ipos", {}) if isinstance(state_data, dict) else {}
    if isinstance(ipos, dict):
        tracked_ipo_count = len(ipos)
        pushed_count = sum(1 for v in ipos.values() if isinstance(v, dict) and v.get("pushed"))
        hot_pushed_count = sum(1 for v in ipos.values() if isinstance(v, dict) and v.get("hot_pushed"))
    hkex_docs = state_data.get("hkex_docs", {}) if isinstance(state_data, dict) else {}
    hkex_docs_count = len(hkex_docs) if isinstance(hkex_docs, (dict, list)) else 0

    history_src = src_data / "history.json"
    if history_src.exists():
        history_dst = run_dir / "history.json"
        shutil.copy2(history_src, history_dst)
        files_sha256["history.json"] = _sha256_file(history_dst)
        try:
            hist_data = json.loads(history_dst.read_text(encoding="utf-8"))
            if isinstance(hist_data, dict):
                history_record_count = len(hist_data)
        except Exception:
            history_record_count = 0

    run_stats = _load_run_stats(stg_dir)
    delivery_payload = {
        "schema_version": "1.0",
        "channel": "feishu",
        "tracked_ipo_count": tracked_ipo_count,
        "pushed_total": pushed_count,
        "hot_pushed_total": hot_pushed_count,
        "new_pushed_this_run": run_stats.get("new_pushed"),
        "hot_pushed_this_run": run_stats.get("hot_pushed"),
        "error_summary": None,
    }
    delivery_dst = run_dir / "delivery.json"
    delivery_dst.write_text(json.dumps(delivery_payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    files_sha256["delivery.json"] = _sha256_file(delivery_dst)

    trigger_event = os.environ.get("GITHUB_EVENT_NAME", "local")
    delay_minutes = (
        _estimate_schedule_delay_minutes(utc_dt, scheduled_cron)
        if trigger_event == "schedule"
        else None
    )

    run_meta: dict[str, Any] = {
        "schema_version": "1.0",
        "project": PROJECT_NAME,
        "run_id": str(resolved_run_id),
        "trigger_event": trigger_event,
        "git_sha": os.environ.get("GITHUB_SHA", "local"),
        "scheduled_cron": scheduled_cron,
        "schedule_delay_minutes": delay_minutes,
        "timezone": tz_name,
        "executed_at_utc": utc_dt.isoformat().replace("+00:00", "Z"),
        "executed_at_local": local_dt.isoformat(),
        "tracked_ipo_count": tracked_ipo_count,
        "pushed_count": pushed_count,
        "hot_pushed_count": hot_pushed_count,
        "hkex_docs_count": hkex_docs_count,
        "history_record_count": history_record_count,
        "run_stats": run_stats,
        "files_sha256": files_sha256,
    }
    (run_dir / "run-meta.json").write_text(
        json.dumps(run_meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    _write_step_summary(format_step_summary(run_meta, run_dir))
    return run_dir


def main() -> None:
    run_dir = build_archive_bundle()
    print(f"Archive bundle written to: {run_dir}")


if __name__ == "__main__":
    main()
