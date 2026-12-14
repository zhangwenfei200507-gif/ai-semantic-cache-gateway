# Agent Gateway 架构

Agent Gateway 以一次任务运行作为控制台的查看单位，复用现有 FastAPI、模型路由、Provider 和请求历史。设置 `AGENT_GATEWAY_ENABLED=true` 后挂载 `/v1/agent/*`，控制台 Assistant 抽屉会使用服务端会话。功能关闭时，抽屉使用浏览器本地历史和 `/api/playground`。

## 请求与会话

1. FastAPI 从认证用户取得工作区和用户 ID，并执行工作区级速率及并发限制。Agent 会话按两项 ID 隔离。
2. Redis 会话锁或本地 FIFO 将同一会话的操作串行化。`agent_runs` 上的条件唯一索引约束跨进程运行，`agent_sessions.version` 约束消息追加及摘要更新。
3. 服务端接收本次用户消息，并从数据库组装上下文。单条 system 消息包含 `SOUL.md`、白名单页面字段、工作区记忆、历史摘要和技能索引。最近 12 条消息保留完整的 assistant/tool 配对，超出上下文限额时裁剪旧轮次。
4. Agent 通过 `AIGateway.chat` 调用 Provider。带会话或工具上下文的请求和摘要任务旁路语义缓存读写。OpenAI 兼容文本 Provider 流式返回文本及原生工具调用。已有 JSON 指令仍可加载技能和调用兼容工具。
5. 默认最多执行五轮模型推理。本轮消息、工具结果、生成图片元数据、审批和 trace ID 都可在刷新或切换设备后恢复。

SQLite 使用 `data/agent_gateway/agent_memory.db` 的 WAL 模式。配置 `DATABASE_URL` 时使用原有 PostgreSQL 连接池。PostgreSQL 使用 schema v6，支持从 v4 和 v5 校验后增量升级。SQLite 在打开数据库时幂等建表。SQLite 的旧 `approvals.db` 如存在会导入目标存储一次，保留创建时间并按原时间计算有效期。

当未归档消息超过保留窗口，且活跃上下文超过 6,000 tokens，后台摘要任务读取窗口之前的历史，使用摘要水位线和版本检查提交。旧消息仍可通过历史分页读取。摘要与交互调用共用 FinOps 账本。Redis 原子预留估计用量并按实际用量结算，Redis 不可用时使用进程内账本。

`MEMORY.md` 是工作区的长期记忆，独立于会话历史。当前会话组装上下文时省略自身的 L2 条目。长时间中断的运行可在同一会话下一次操作时恢复为失败状态，已领取的审批不会自动重放。

清空和删除会话都会在一个事务内物理删除对应的 `agent_messages`（含已归档消息）、`agent_runs`、`agent_approvals`（含历史决定），清除摘要和计数，保留最后的消息序号并递增版本。清空后 `agent_sessions.status` 仍为 `active`。删除时仅将该行软标记为 `deleted`，标题等元数据仍在库中。两种操作均不清除 `MEMORY.md`、请求历史或审计日志。运行中或正在执行工具时返回 409。

请求历史默认以带 `+00:00` 的 UTC 时间写入。SQLite 按文本保存工作区 ID。PostgreSQL 的 `gateway_history.workspace_id` 是数值外键，具名 Webhook 租户（如 `default`）在此列写入 NULL，保留请求记录，不归入其他工作区。需要通过工作区查阅历史时，应使用已有工作区的数字 ID。

## 工具和审批

| 工具 | 数据与作用 |
| --- | --- |
| `get_gateway_metrics` | 聚合最近最多 5,000 条当前工作区和当前用户的历史记录，并合并工作区缓存大小和当前进程的 Provider 性能采样。 |
| `query_recent_logs` | 按工作区及用户过滤，可查询错误、慢请求、模型和关键词。结果中的凭据与可识别信息会脱敏，文本字段最长 300 字符。 |
| `list_model_routes` | 返回当前租户可用的配置、路由权重和租户范围内的健康采样。 |
| `update_route_weight` | 对已配置的自动文本路由写入工作区权重。审批成功后影响新的自动选路，权重 0 将候选移到末尾，权重 1 保持原来的评分。 |
| `flush_semantic_cache` | 扫描并删除当前工作区的缓存键，以 Redis 实际删除数为准。 |
| `knowledge_search` | 读取仓库知识库目录、技能文档和当前工作区记忆。缓存使用独立的工作区键空间和 TTL。 |

`write` 类工具由 PolicyGate 挂起。审批记录为 `PENDING_APPROVAL`，关联运行为 `AWAITING_APPROVAL`。数据库在同一事务中校验并更新两者。通过时进入 `EXECUTING`，拒绝时直接进入 `REJECTED`，过期时进入 `EXPIRED`。拒绝和过期均不会调用写工具。一次推理返回多个工具时，后续写操作拥有各自的审批 URL，重发前一个 URL 不会批准后一个操作。签名 Webhook 的挂起操作可由相应工作区的登录用户处理。原有演示工具继续用于旧调用，其中 SQL 和工单能力仍是模拟输出。

## 后台任务与恢复

概览汇总当前用户最近 100 个任务，完成率以终态任务为分母。平均完成耗时包括排队、暂停和等待审批。「请求记录」提供「模型请求」和「助手任务」两个视图。前者保留单次调用的历史，后者可查看执行时间线和控制后台任务。旧运行链接保留任务 ID 和分页参数。

「智能助手」抽屉提供对话、待审批、记忆和设置。可以直接在对话中审批，也可以在待审批列表中处理当前用户或签名 Webhook 的未过期操作。列表和角标使用相同的工作区和用户过滤条件。每次写操作使用自己的审批 ID，任务详情使用原始运行 ID。

每个启用 Agent 的 FastAPI 进程运行一个后台消费线程。任务由 SQLite 或 PostgreSQL 保存，进程内线程负责执行。提交时先保存脱敏上下文和步骤，返回 HTTP 202。运行时使用会话锁和数据库事务领取任务。模型和工具步骤之间保存进度，记录已用 Token 和费用。暂停和取消在步骤边界生效，已经发出的模型请求可能继续计费。暂停占用当前会话，取消后释放会话。恢复已暂停的最终回答无需再次调用模型。

重启后队列中的任务可直接领取，等待审批的任务继续等待。执行中任务连续一小时没有更新才会被视作中断。检查点和会话消息序号一致时可恢复，序号冲突则停止。中断的模型调用可能再次计费。已领取审批但结果不明确的写操作标为失败，需人工核查，禁止自动重放。失败重试复用原任务，要求保留有效检查点且会话没有新任务。取消不会撤销已完成的动作。

聊天和新建后台任务统一使用 `console-assistant`。指令、步数上限、每步输出 Token 上限、工具权限、只读审批和记忆写入偏好按当前工作区及用户保存。每步输出上限受上下文预算和调用方显式上限约束。每日及会话配额由网关管理。只读工具可选择逐次确认，写入仍须审批，调用前再次检查禁用列表。记忆按工作区和 Agent ID 共享，请勿写入敏感信息。关闭自动记忆只停止新对话的自动写入。已有其他 Agent 配置和编程接口继续保留。

回答缓存位于 Settings 的 Cache Settings。两个开关都关闭时，普通推理也跳过回答缓存的查询、编码和保存。关闭语义缓存时精确缓存无需向量。手动查看或清理历史缓存是独立管理操作。模型路由直接使用向量服务和共享的路由权重存储，Redis 仍用于预算、会话锁和知识检索。

## HTTP 与抽屉

| 接口 | 行为 |
| --- | --- |
| `GET /v1/agent/assistant`、`PUT /v1/agent/assistant` | 获取默认助手的 profile、tools 和 limits。保存时提交 profile 字段，不接受 agent_id。 |
| `GET /v1/agent/approvals/count` | 返回当前用户可处理的待审批数量，不含操作参数。 |
| `GET /v1/agent/agents`、`PUT /v1/agent/agents` | 查询工具、读取或保存个人 Agent 配置。 |
| `POST /v1/agent/runs` | 按聊天输入格式提交后台任务，返回任务和会话 ID。 |
| `GET /v1/agent/runs`、`GET /v1/agent/runs/{id}` | 按 limit、offset 分页查看运行，按 ID 读取时间线。 |
| `POST /v1/agent/runs/{id}/{action}` | 支持 pause、resume、cancel、retry，状态不允许时返回 409。 |
| `GET /v1/agent/approvals` | 查看待审批动作及参数。多次审批时使用各自的 run_id 调用 approve。 |
| `POST /v1/agent/chat` | 发送 `session_id` 与当前 `message`，省略会话 ID 时创建。默认 SSE，`stream:false` 返回 JSON。 |
| `GET /v1/agent/sessions`、`POST /v1/agent/sessions` | 分页列出或创建个人工作区的会话。 |
| `GET /v1/agent/sessions/{id}/messages` | 返回消息、待审批与会话元数据，可用 `before_seq` 读取较早消息。 |
| `POST /v1/agent/sessions/{id}/clear`、`DELETE /v1/agent/sessions/{id}` | 清空会话或删除会话。 |
| `POST /v1/agent/runs/{id}/approve` | 接受 `approve` 或 `reject`。默认 JSON，`Accept: text/event-stream` 可接续实时输出。 |

### SSE 事件契约

响应类型为 `text/event-stream`，响应头包含 `X-Trace-ID`。每帧由事件名、单行 JSON 和一个空行组成。除心跳和错误外，事件都包含 `session_id`、`run_id` 和 `trace_id`。以下为增量帧示例。

```text
event: delta
data: {"session_id":"s1","run_id":"run_1","trace_id":"trace_1","content":"已查询"}

```

| 事件 | 主要字段与处理方式 |
| --- | --- |
| `session_meta` | `title`、`model`、`version`、`summary_active`。创建或续跑后同步会话。 |
| `skill_loaded` | `skill`、`tool_count`、`step_index`。技能按需加载时发送。 |
| `tool_call` | `tool_call_id`、`tool`、`category`、`arguments`、`step_index`、`label`。按调用 ID 显示进度。 |
| `tool_result` | 包含调用字段以及 `status`（`completed` 或 `error`）、`duration_ms`、`policy`、`summary`。摘要最多 4,000 字符，可能是截断文本。 |
| `approval_required` | `status=awaiting_approval`、`pending_status=PENDING_APPROVAL`、`approval_id`、`expires_at`、`pending_tool_call`。使用本帧的 `run_id` 提交决定。随后发送 `trace` 并结束流，不发送 `done`。旧 `/chat/stream` 使用 `status=APPROVAL_REQUIRED`。 |
| `delta` | 追加 `content`。若 `reset=true`，先清除本轮临时文本。 |
| `trace` | `lock`、`disclosure_metrics`、`memory_hits`、`tool_executions`、`quota`、`cache_bypassed`。 |
| `done` | 最终 `status`、`answer`、`message_id`、`version`、`provider`、`model`、`usage`、`cost`、`images`、`image_assets` 等。按状态区分完成、拒绝、策略拦截、步数上限或失败。 |
| `error` | `status_code`、`trace_id`、`detail` 及可选的 `code` 等字段。流在本帧后结束。 |
| `: ping` | 连续 15 秒无事件时发送的 SSE 注释，无 JSON 内容，客户端忽略。 |

客户端断开后，已开始的服务端运行仍会记录结果和审批状态。重新连接时先查询消息和待审批列表。旧 `/run`、`/chat/stream`、`/approve`、`/approvals/{id}`、`/webhooks/{source}`、`/memory`、`/skills`、`/traces/{id}` 和 `/health` 契约继续工作。

### HTTP 与流内错误

普通请求及开流前的错误使用 HTTP 状态码和 JSON 的 `detail` 字段，后者可能是字符串或包含 `code` 的对象。开流后的异常使用 `error` 帧，原 HTTP 状态保持不变，对象字段展开到帧顶层。

| 状态码 | 原因 | 客户端处理 |
| --- | --- | --- |
| 400 / 422 | 消息、参数或请求格式无效 | 核对字段和长度后重试。 |
| 401 / 403 | 身份验证、CSRF 或来源校验失败 | 检查登录、请求头及 Webhook 来源。 |
| 404 | 功能关闭、资源不存在或当前身份无权读取 | 核对工作区、用户、Agent 和会话。 |
| 409 | `SESSION_VERSION_CONFLICT`、会话有未完成的运行或审批已被领取 | 刷新版本、消息与待审批列表，避免盲目重放写操作。 |
| 410 | `APPROVAL_EXPIRED` | 重新发起请求并核对新的审批。 |
| 423 | 获取会话锁超时 | 等待当前操作完成，退避后重试。 |
| 429 | `TOKEN_QUOTA_EXCEEDED`、速率或并发超限 | 配额错误检查 `scope`、`used_tokens`、`requested_tokens`、`quota_tokens`。限速时遵守响应中的 `Retry-After`（如有）。 |
| 502 | 网关或上游处理失败 | 根据 `trace_id` 核实运行结果。 |

启用 Agent 时，抽屉仅在浏览器保存开关、宽度、当前会话 ID、草稿及偏好模型。兼容模式只读取带明确账号和工作区归属的本地历史。用户消息、工具结果及审批状态由服务端恢复。

## 运行配置

进程环境变量优先于 `config/.env`。下表为代码默认值，路径以项目根目录为基准。修改后重启服务。配额优先使用 `policy.yaml` 的 `finops.tenant_quotas`，其次使用策略中的默认配额，缺省时才使用表中环境变量。

| 环境变量 | 默认值 | 作用 |
| --- | --- | --- |
| `AGENT_GATEWAY_ENABLED` | `false` | 挂载 Agent API 并启用服务端会话。 |
| `AGENT_REDACT_PROMPT_PII` | `true` | 遮盖发给模型的当轮用户提问中的邮箱和电话号码。 |
| `AGENT_POLICY_PATH` | `config/policy.yaml` | 工具策略与配额配置。 |
| `AGENT_SOUL_PATH` | `config/SOUL.md` | Agent 角色提示。 |
| `AGENT_SKILLS_DIR` | `skills` | 技能索引和按需加载的文档。 |
| `AGENT_MEMORY_DIR` | `data/agent_memory` | 工作区长期记忆目录。 |
| `AGENT_STATE_DIR` | `data/agent_gateway` | SQLite 会话数据库和本地审计日志目录。 |
| `AGENT_SESSION_LOCK_TTL_SECONDS` | `30` | Redis 会话锁租期，运行期间自动续租。 |
| `AGENT_SESSION_LOCK_WAIT_SECONDS` | `30` | 等待会话锁的秒数。 |
| `AGENT_DEFAULT_DAILY_TOKEN_QUOTA` | `100000` | 工作区每天的 token 额度，按 UTC 日期计数。 |
| `AGENT_DEFAULT_SESSION_TOKEN_QUOTA` | `20000` | 会话 token 额度，计数器有效期在更新时续至 24 小时。 |
| `AGENT_MAX_LOOP_STEPS` | `5` | 每次运行默认推理步数上限，请求可指定 1 至 12。 |
| `AGENT_APPROVAL_TTL_SECONDS` | `1800` | 从创建起计算的审批有效秒数。 |
| `AGENT_SHORT_TERM_WINDOW_SIZE` | `12` | 上下文保留的近期消息数，必要时补全工具配对。 |
| `AGENT_SUMMARY_TOKEN_THRESHOLD` | `6000` | 超过此活跃 token 数且消息超出窗口时触发摘要。 |
| `AGENT_CONTEXT_HARD_TOKEN_LIMIT` | `12000` | 上下文 token 预算，组装时预留工具和回复空间。 |
| `AGENT_SUMMARY_MODEL` | `auto` | 后台摘要模型。 |
| `AGENT_KB_CACHE_TTL_SECONDS` | `300` | 工作区知识检索缓存的有效秒数。 |
| `AGENT_MEMORY_TOP_K` | `4` | 长期记忆召回条数上限。 |
| `AGENT_MEMORY_VECTOR_WEIGHT` | `0.55` | 混合召回中向量相似度的权重。 |
| `AGENT_WEBHOOK_SECRET` | 未设置 | Webhook HMAC 或共享密钥校验。未配置时仍需有效登录身份。 |

排障时若允许模型接收邮箱或电话，可将 `AGENT_REDACT_PROMPT_PII=false`。这只影响有登录用户身份的当轮提问，模型提供商可能收到原值。API Key、Bearer、Cookie、JWT 等凭据仍执行脱敏。会话记录、审批快照、长期记忆、审计属性和日志工具结果继续同时遮盖凭据和个人信息。模型流式文本为实时预览，不能视为已脱敏的日志。

## 部署与验收

持久化与上下文由 `storage.py`、`session_store.py`、`context_builder.py`、`summarizer.py` 和 `app/db/schema.py` 负责。执行与审批由 `orchestrator.py`、`policy.py`、`streaming.py` 和 `finops.py` 负责。原生工具和 HTTP 接口位于 `gateway_tools.py`、`tools.py` 和 `router.py`。抽屉使用 `frontend/js/global-chat-drawer.js`、`frontend/js/app.js` 和 `frontend/css/chat-drawer.css`。

生产环境先在配置目标 `DATABASE_URL` 后执行以下迁移。Docker 镜像包含 Agent 角色、策略、技能和 `docs/` 下的知识库，例如[会话排障指南](docs/agent-gateway.md)。需要跨容器重启保留 `MEMORY.md` 时，将 `AGENT_MEMORY_DIR` 指向持久卷。

```powershell
.\.venv\Scripts\python.exe -m app.db.schema --dry-run
.\.venv\Scripts\python.exe -m app.db.schema
```

本地启用功能时，设置 `AGENT_GATEWAY_ENABLED=true` 并重启服务。完整验证使用隔离的测试实例，通过 `AGENT_TEST_POSTGRES_URL` 和 `AGENT_TEST_REDIS_URL` 提供连接。

```powershell
$env:AGENT_GATEWAY_ENABLED = "false"
.\.venv\Scripts\python.exe -m pytest -v
$env:AGENT_GATEWAY_ENABLED = "true"
.\.venv\Scripts\python.exe -m pytest -v
node --check frontend/js/app.js
node --check frontend/js/global-chat-drawer.js
node tests/agent-drawer.test.cjs
```

浏览器测试需要 Playwright 和 Edge，支持通过 `BROWSER_CHANNEL` 调整浏览器。测试启动隔离的 FastAPI 实例和可重复的模型响应，经真实接口完成工具调用、跨页恢复和审批写回。

| 验收维度 | 核查点 |
| --- | --- |
| 原地演进 | `app/agent_gateway` 与原生 Assistant 抽屉；两种开关状态的现有 API 回归。 |
| 缓存隔离 | Gateway 禁止会话和工具上下文读写语义缓存；知识查询使用单独 TTL 键。 |
| 并发与事务 | 双存储版本比较及退避重试；SQL 领取审批、过期校验、重复领取冲突。 |
| 记忆与上下文 | 工具配对、活跃窗口、摘要防重与水位线提交、上下文限额。 |
| 双引擎 | SQLite WAL、PostgreSQL v5 增量迁移、审批表兼容导入。 |
| 多租户与脱敏 | 会话、历史、路由权重、缓存和性能数据以工作区隔离，日志再以用户隔离。 |
| 工具闭环 | 真实的历史查询、指标、路由及缓存；通过审批后持久化工具结果和模型回复。 |
| FinOps 与观测 | SSE 实时事件、消息及审批 trace ID；互动与摘要共用配额。 |
