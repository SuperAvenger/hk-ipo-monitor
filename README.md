# 🇭🇰 港股打新监控

全自动港股 IPO 监控、11 维量化评分、AI 投研摘要与飞书推送系统，通过 GitHub Actions 定时运行，并留存状态历史与月度评分归档。

## 当前线上机制（以 `.github/workflows/main.yml` 为准）

- **定时计划**：每日北京时间 `10:00`（UTC `0 2 * * *`），支持手动触发 `workflow_dispatch`；PR 仅运行单元测试不执行抓取或推送。
- **数据源**：AAStocks 即将上市列表为主源，港交所披露易公告与雪球为辅助源。
- **评分与分析**：Phase 1 / Phase 2 两阶段 11 维加权评分（`src/analyzer/scorer.py`）+ LLM 投研分析与规则降级（`src/analyzer/ai_analyzer.py`）。
- **推送规则**：首次发现新股（或上次未确认送达的新股）推送首发卡片；已推送股票认购倍数达到 `500` 倍且未发过热门通知时追加热门推送。
- **状态持久化**：去重状态保存于 `data/state.json` 并由 Actions 自动提交回 `main`（**严禁清空或重置该文件**，避免历史新股全量重复推送）。

> 注：`config.yaml` 中记录的多档认购阈值与暗盘开关属于扩展配置草稿，当前 `src/main.py` 仅启用新股首发与 500 倍热门追加推送。

## 月度归档

每次运行完成后，`python src/archive_run.py` 会将当次 `data/state.json` 与此前未入 Git 的 `data/history.json`（完整 11 维评分明细）一起打包至：

`archive_bundle/hk-ipo-monitor/YYYY-MM/YYYY-MM-DD/<HHMM>_run-<run_id>/{state.json, history.json, run-meta.json, delivery.json}`

- 工作流自动上传 **90 天 GitHub Actions Artifact**。
- 当配置 `ARCHIVE_REPO_TOKEN`（仅授权私有仓库 `SuperAvenger/ops-data-archive` Contents Read/Write 的细粒度 PAT）时，自动同步至集中私有归档仓。

## GitHub Secrets 配置

| Secret | 必填 | 用途 |
|---|---|---|
| `FEISHU_WEBHOOK` | 是 | 飞书群机器人 Webhook |
| `LLM_API_KEY` | 否 | LLM API Key（未配置时自动规则降级） |
| `LLM_API_BASE` | 否 | LLM API Base URL |
| `LLM_MODEL` | 否 | LLM 模型名称 |
| `ARCHIVE_REPO_TOKEN` | 否 | 私有归档仓库 `SuperAvenger/ops-data-archive` 写入 PAT |

## 本地验证（离线单测）

```bash
pip install -r requirements.txt
python -m unittest discover -s tests -v
```

## 文件结构

```text
├── .github/workflows/main.yml  # GitHub Actions 定时任务与单测门禁
├── src/
│   ├── scraper/hkex.py         # 数据采集与 state.json 读写
│   ├── analyzer/scorer.py      # 11 维量化评分引擎
│   ├── analyzer/ai_analyzer.py # LLM 投研摘要与规则降级
│   ├── notifier/feishu.py      # 飞书交互卡片推送
│   ├── archive_run.py          # 月度归档打包（含 history.json）
│   └── main.py                 # 主入口
├── data/
│   ├── state.json              # 运行状态（Git 持久化去重）
│   └── ipo_history.py          # 历史研究校准样本
├── tests/
│   ├── test_notifications.py   # 推送回执与防重单测
│   └── test_archive_run.py     # 月度归档单测
├── config.yaml                 # 扩展参数参考
└── requirements.txt            # 依赖清单
```

## 免责声明

本工具仅供研究参考，不构成投资建议。投资有风险，入市需谨慎。
