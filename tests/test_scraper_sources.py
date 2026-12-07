import json
import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import Mock, patch

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

import main
from scraper import hkex


class ScraperSourcesTests(unittest.TestCase):
    def test_parse_aastocks_upcoming_and_grey_tables(self):
        html = """
        <html><body>
          <table>
            <tr><th></th><th>公司名称/代号</th><th>行业</th><th>上市价</th><th>每手股数</th><th>入场费</th><th>辉立暗盘</th><th>富途暗盘</th></tr>
            <tr><td></td><td>酷芯 00977.HK 今日暗盘</td><td>先进硬件</td><td>13.00</td><td>50</td><td>6,626.16</td><td>-</td><td>-</td></tr>
          </table>
          <table>
            <tr><th></th><th>公司名称/代号</th><th>行业</th><th>招股价</th><th>每手股数</th><th>入场费</th><th>招股截止日</th><th>暗盘日期</th><th>上市日期</th></tr>
            <tr><td></td><td>坦博尔 02437.HK</td><td>N/A</td><td>9-11</td><td>500</td><td>5,555.47</td><td>2026/12/10</td><td>-</td><td>2026/12/15</td></tr>
          </table>
        </body></html>
        """
        resp = Mock(text=html)
        resp.raise_for_status.return_value = None
        with patch.object(hkex.requests, "get", return_value=resp):
            ipos = hkex.fetch_aastocks_upcoming()

        by_code = {i["code"]: i for i in ipos}
        self.assertEqual(set(by_code.keys()), {"00977", "02437"})
        self.assertEqual(by_code["00977"]["name"], "酷芯")
        self.assertEqual(by_code["00977"]["grey_market_date"], "今日暗盘")
        self.assertEqual(by_code["02437"]["price_range"], "9-11")
        self.assertEqual(by_code["02437"]["lot_size"], 500)

    def test_parse_aastocks_subscription_stats_table(self):
        html = """
        <html><body>
          <table>
            <tr><th></th><th>名称/代号</th><th>上市日期</th><th>每手股数</th><th>招股价</th><th>上市价</th><th>超额 倍数</th><th>稳中 一手</th><th>中签率</th></tr>
            <tr><td></td><td>贝斯特材 03707.HK</td><td>2026/12/07</td><td>500</td><td>6.25</td><td>6.250</td><td>2,868.5</td><td>N/A</td><td>1.0%</td></tr>
            <tr><td></td><td>袁记食品 03364.HK</td><td>2026/12/07</td><td>100</td><td>24.48</td><td>24.480</td><td>21.6</td><td>25手</td><td>10.0%</td></tr>
          </table>
        </body></html>
        """
        stats = hkex._parse_aastocks_stats_tables(html, mark_listed=True)
        self.assertAlmostEqual(stats["03707"]["subscription_multiple"], 2868.5)
        self.assertEqual(stats["03707"]["one_lot_rate"], "1.0%")
        self.assertTrue(stats["03707"]["is_listed"])
        self.assertAlmostEqual(stats["03364"]["subscription_multiple"], 21.6)
        self.assertEqual(stats["03364"]["stable_one_lot"], "25手")

    def test_hkex_category_search_filters_rights_issues(self):
        prospectus_payload = {
            "result": json.dumps([
                {
                    "NEWS_ID": "1001",
                    "STOCK_CODE": "02437",
                    "STOCK_NAME": "坦博爾",
                    "TITLE": "全球發售",
                    "LONG_TEXT": "上市文件 - [發售以供認購]",
                    "DATE_TIME": "07/12/2026 06:18",
                    "FILE_LINK": "/listedco/listconews/sehk/2026/1207/a.pdf",
                }
            ])
        }
        allotment_payload = {
            "result": json.dumps([
                {
                    "NEWS_ID": "2001",
                    "STOCK_CODE": "03707",
                    "STOCK_NAME": "貝斯特材",
                    "TITLE": "最終發售價及配發結果公告",
                    "LONG_TEXT": "公告及通告 - [配發結果]",
                    "DATE_TIME": "04/12/2026 22:25",
                    "FILE_LINK": "/listedco/listconews/sehk/2026/1204/b.pdf",
                },
                {
                    "NEWS_ID": "2002",
                    "STOCK_CODE": "08193",
                    "STOCK_NAME": "亞太金融投資",
                    "TITLE": "進行供股之結果",
                    "LONG_TEXT": "公告及通告 - [配發結果]",
                    "DATE_TIME": "04/12/2026 21:05",
                    "FILE_LINK": "/listedco/listconews/gem/2026/1204/c.pdf",
                },
            ])
        }
        with patch.object(hkex, "_curl_get", side_effect=[prospectus_payload, allotment_payload]), patch.object(
            hkex.time, "sleep"
        ):
            docs = hkex.fetch_hkex_ipo_docs(days_back=21)

        self.assertEqual([d["stock_code"] for d in docs], ["02437", "03707"])
        self.assertEqual(docs[0]["doc_category"], "prospectus")
        self.assertEqual(docs[1]["doc_category"], "allotment")

    def test_fetch_all_merges_enrichment_and_guards_old_hkex_only(self):
        recent_date = datetime.now().strftime("%d/%m/%Y %H:%M")
        stale_date = (datetime.now() - timedelta(days=15)).strftime("%d/%m/%Y %H:%M")
        with patch.object(
            hkex,
            "fetch_aastocks_upcoming",
            return_value=[{"code": "02437", "name": "坦博尔", "industry": "", "source": "aastocks"}],
        ), patch.object(
            hkex,
            "fetch_aastocks_subscription_stats",
            return_value={
                "02437": {"subscription_multiple": 680.5, "industry": "服装与服饰"},
                "03707": {"subscription_multiple": 2868.5, "is_listed": True},
            },
        ), patch.object(
            hkex,
            "fetch_aastocks_company_detail",
            return_value={"sponsor": "中金香港", "public_lots": "5577000(10.00%)"},
        ), patch.object(
            hkex,
            "fetch_hkex_ipo_docs",
            return_value=[
                {"stock_code": "02437", "stock_name": "坦博爾", "title": "全球發售", "doc_category": "prospectus", "date": recent_date},
                {"stock_code": "03707", "stock_name": "貝斯特材", "title": "全球發售", "doc_category": "prospectus", "date": recent_date},
                {"stock_code": "09901", "stock_name": "旧新股", "title": "全球發售", "doc_category": "prospectus", "date": stale_date},
                {"stock_code": "09902", "stock_name": "新鲜招股", "title": "全球發售", "doc_category": "prospectus", "date": recent_date},
            ],
        ), patch.object(hkex, "fetch_xueqiu_ipo_list", return_value=[]):
            merged = hkex.fetch_all()

        by_code = {i["code"]: i for i in merged}
        # 02437 enriched; 03707 (listed) and 09901 (stale >7d) excluded from hkex_only; 09902 included
        self.assertEqual(set(by_code.keys()), {"02437", "09902"})
        self.assertAlmostEqual(by_code["02437"]["subscription_multiple"], 680.5)
        self.assertEqual(by_code["02437"]["sponsor"], "中金香港")
        self.assertEqual(by_code["02437"]["industry"], "服装与服饰")
        self.assertEqual(len(by_code["02437"]["hkex_docs"]), 1)

    def test_main_reraises_fetch_error_after_feishu_alert(self):
        with patch.object(main, "load_state", return_value={"ipos": {}, "hkex_docs": {}}), patch.object(
            main, "load_history", return_value={}
        ), patch.object(main, "fetch_all", side_effect=RuntimeError("network down")), patch.object(
            main, "push_error"
        ) as push_err, patch.object(main, "_write_run_stats"):
            with self.assertRaises(RuntimeError):
                main.run()
        push_err.assert_called_once()


if __name__ == "__main__":
    unittest.main()
