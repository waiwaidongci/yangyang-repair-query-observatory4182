# 社区修理问句观测流操作演示

在新数据库中运行 `python3 -m service --db state/demo.sqlite3 demo`。输出包含逐步的动作名和结构化结果。下表按顺序列出动作与每步预期响应。

| 步骤 | 动作 | 预期响应字段 |
| --- | --- | --- |
| 1 | `create-corpus` | revision |
| 2 | `load-corpus` | accepted |
| 3 | `publish-corpus` | documents |
| 4 | `add-events` | written, duplicates |
| 5 | `checkpoint` | pending |
| 6 | `review-pool` | queries, corpus |
| 7 | `review-incident` | status |
| 8 | `submit-rewrite` | stage, corpus |
| 9 | `promote-rewrite` | version |
| 10 | `run-query` | effective, reason |
| 11 | `create-corpus` | revision |
| 12 | `load-corpus` | accepted |
| 13 | `publish-corpus` | documents |
| 14 | `run-query` | effective, reason |
| 15 | `revert-rewrites` | version |
| 16 | `run-query` | reason, policy_version |
| 17 | `start-trial` | state, percent |
| 18 | `trial-route` | group, effective, reason |
| 19 | `add-events` | written, duplicates |
| 20 | `trial-report` | expandable, groups |
