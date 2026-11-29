# 服务接口

`GET /api/plan?capacity=20` 返回默认快照下的完整方案。`POST /api/plan` 支持提交本地记录，`packet` 内仅含 `observations` 和 `outcomes` 列表。

`GET /api/summary` 返回简读版。`GET /api/decisions/<case_id>` 回读对应测量与标准化特征。`GET /api/compare?capacity=20&against=0` 显示两档额度的逐单状态变更。

以下模块证据可通过 `/api/modules/` 下的相同名称访问。

- `kiln_lots`
- `glaze_factors`
- `shade_tree`
- `cone_validation`
- `recipe_drift`
- `refire_budget`

`GET /api/decisions.csv` 导出本次候选。`POST /api/releases` 接受规划请求的原参数及 `expected_generation`、`run_id`。重试同一个运行标识返回原版本，试图用过期版本登记其他方案返回 409。

## 入训测量版次台账

`GET /api/plan` 返回体的 `signal_ranges.training_ledger` 给出训练冻结时刻的回执配对结果：

- `entries`：每条实际入训样本的 `case_id`、`measurement_revision`、`receipt_day`、`value`、`batch_id`，试算结果可逐条回查实际入训的测量版次；
- `excluded`：未入训回执的原因码与笔数，含 `REVISION_UNRESOLVED`（多版试片回执漏填版次）、`SAME_DAY_CONFLICT`（同版同日矛盾）、`FROZEN_LATE`（冻结后迟到）、`BATCH_RERUN`（同批重跑去重）、`CASE_NOT_VISIBLE`（试片版次不可见）；
- `freeze_day`、`training_support`、`receipt_seen`、`measurement_versions_seen` 为冻结日、入训条数与回执/版次计数。

`POST /api/plan` 的 `outcomes` 行除原有字段外，可选携带 `measurement_revision`（1 至 10000 的整数；留空表示回执没写测量版次）和 `batch_id`（同批重跑标识）。不带这两个字段的历史回执按无版次回执处理，口径与旧档案兼容。
