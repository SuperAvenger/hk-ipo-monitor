import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

import archive_run


class ArchiveRunTests(unittest.TestCase):
    def test_archive_bundle_captures_state_and_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            data_dir = tmp_path / "data"
            data_dir.mkdir()
            (data_dir / "state.json").write_text(
                json.dumps({
                    "ipos": {
                        "06666": {"name": "样例股份", "pushed": True, "hot_pushed": False},
                        "08888": {"name": "热门股份", "pushed": True, "hot_pushed": True},
                    },
                    "hkex_docs": {},
                    "last_check": "2026-12-04T02:37:54",
                }, ensure_ascii=False),
                encoding="utf-8",
            )
            (data_dir / "history.json").write_text(
                json.dumps({
                    "06666": {"name": "样例股份", "score": {"total": 75.5}, "updated": "2026-12-04T02:37:54"}
                }, ensure_ascii=False),
                encoding="utf-8",
            )

            bundle_root = tmp_path / "archive_bundle"
            utc_ts = datetime(2026, 12, 4, 2, 37, 22, tzinfo=timezone.utc)
            run_dir = archive_run.build_archive_bundle(data_dir, bundle_root, now_utc=utc_ts, run_id="47253008763")

            self.assertTrue(run_dir.as_posix().endswith("hk-ipo-monitor/2026-12/2026-12-04/1037_run-47253008763"))
            self.assertTrue((run_dir / "state.json").exists())
            self.assertTrue((run_dir / "history.json").exists())

            meta = json.loads((run_dir / "run-meta.json").read_text(encoding="utf-8"))
            self.assertEqual(meta["tracked_ipo_count"], 2)
            self.assertEqual(meta["pushed_count"], 2)
            self.assertEqual(meta["hot_pushed_count"], 1)
            self.assertEqual(meta["history_record_count"], 1)
            self.assertIn("state.json", meta["files_sha256"])
            self.assertIn("history.json", meta["files_sha256"])

            delivery_raw = (run_dir / "delivery.json").read_text(encoding="utf-8")
            self.assertNotIn("open.feishu.cn", delivery_raw)

    def test_archive_works_when_history_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            data_dir = tmp_path / "data"
            data_dir.mkdir()
            (data_dir / "state.json").write_text(json.dumps({"ipos": {}, "hkex_docs": {}}), encoding="utf-8")
            run_dir = archive_run.build_archive_bundle(data_dir, tmp_path / "bundle", run_id="99")
            self.assertTrue((run_dir / "state.json").exists())
            self.assertFalse((run_dir / "history.json").exists())


if __name__ == "__main__":
    unittest.main()
