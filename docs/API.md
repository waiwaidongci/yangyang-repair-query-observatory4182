# HTTP 接口

| 方法 | 路径 | 响应 |
| --- | --- | --- |
| GET | /health | 数据库就绪状态与 WAL 模式 |
| GET | /v1/actions | 可执行的业务动作名 |
| POST | /v1/actions/{action} | 执行 JSON 对象并返回 result 及 replayed |
| GET | /v1/audit?limit=25 | 最近已提交动作，limit 可取 1–100 |

POST 请求使用 application/json 和固定 Content-Length，最多 256 KiB。错误返回
`{"error":{"code":"…","message":"…"}}`。400 表示请求格式错误，404 表示路由或动作
不存在，409 表示状态冲突，422 表示业务参数非法，503 表示暂时不可用。

只有明确声明可重放的动作才使用 Idempotency-Key。业务读取始终重新读取状态或权限。
审计接口只返回动作、时间和输入摘要。

## 试跑动作

| 动作 | 输入要点 | 结果 |
| --- | --- | --- |
| `start-trial` | trial, source, proposal, percent | state, corpus |
| `trial-route` | source, query, search | enrolled, group, effective, reason |
| `trial-report` | trial, start, end, minimum | expandable, blockers, groups, indices |
| `expand-trial` | trial, percent, start, end | percent, evidence |
| `stop-trial` | trial | state |

`trial-route` 读取当前索引后回放：改写组丢掉原有命中时返回原词，`reason` 为
`trial_fallback`；未被分入试跑的搜索返回 `not_enrolled` 且仍用原查询。回传事件
携带 `trial`、`group`、`corpus`、`effective` 与 `fallback`，`add-events` 按行校验
索引存在、试跑对应且用词与实际分组一致。`trial-report` 只在当前索引两组样本都
达到 `minimum` 且改写组零结果率更低时报 `expandable`。
