#!/usr/bin/env python3
"""Build an append-only monthly archive bundle for hk-ipo-monitor runs."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional
from zoneinfo import ZoneInfo

REPO_ROOT = Path(__file__).resolve().parent.parent
PROJECT_NAME = "hk-ipo-monitor"
SCHEDULED_CRON = "0 2 * * *"


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def build_archive_bundle(
    data_dir: Optional[Path] = None,
    bundle_root: Optional[Path] = None,
    now_utc: Optional[datetime] = None,
    run_id: Optional[str] = None,
) -> Path:
    tz_name = os.environ.get("APP_TIMEZONE", "Asia/Shanghai")
    tz = ZoneInfo(tz_name)
    utc_dt = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
    local_dt = utc_dt.astimezone(tz)

    src_data = Path(data_dir) if data_dir else Path(os.environ.get("DATA_DIR", "").strip() or (REPO_ROOT / "data"))
    root_dir = Path(bundle_root) if bundle_root else Path(
        os.environ.get("ARCHIVE_BUNDLE_DIR", "").strip() or (REPO_ROOT / "archive_bundle")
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

    delivery_payload = {
        "schema_version": "1.0",
        "channel": "feishu",
        "tracked_ipo_count": tracked_ipo_count,
        "pushed_total": pushed_count,
        "hot_pushed_total": hot_pushed_count,
        "error_summary": None,
    }
    delivery_dst = run_dir / "delivery.json"
    delivery_dst.write_text(json.dumps(delivery_payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    files_sha256["delivery.json"] = _sha256_file(delivery_dst)

    run_meta = {
        "schema_version": "1.0",
        "project": PROJECT_NAME,
        "run_id": str(resolved_run_id),
        "trigger_event": os.environ.get("GITHUB_EVENT_NAME", "local"),
        "git_sha": os.environ.get("GITHUB_SHA", "local"),
        "scheduled_cron": SCHEDULED_CRON,
        "timezone": tz_name,
        "executed_at_utc": utc_dt.isoformat().replace("+00:00", "Z"),
        "executed_at_local": local_dt.isoformat(),
        "tracked_ipo_count": tracked_ipo_count,
        "pushed_count": pushed_count,
        "hot_pushed_count": hot_pushed_count,
        "hkex_docs_count": hkex_docs_count,
        "history_record_count": history_record_count,
        "files_sha256": files_sha256,
    }
    (run_dir / "run-meta.json").write_text(
        json.dumps(run_meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return run_dir


def main() -> None:
    run_dir = build_archive_bundle()
    print(f"Archive bundle written to: {run_dir}")


if __name__ == "__main__":
    main()
