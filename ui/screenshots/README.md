# Agent Gateway 控制台界面截图图库

本目录收录 **Agent Gateway 2.0** 当前最新前端控制台的全量界面截图。所有截图均基于本地回环合成演示服务采集（历史记录、提示词、供应商元数据、费用与系统诊断均为脱敏合成数据，不包含任何真实凭据或个人账号信息）。

- **桌面端视口**：`1440 × 1150`
- **移动端视口**：`390 × 884`

## 核心工作区（Workspace）

| 视图 | 截图 | 展示内容 |
| --- | --- | --- |
| Overview（英文默认） | [桌面端](overview.png)、[移动端](overview-mobile.png) | Agent 运行概览、完成率/均值耗时/工具调用/Token/成本指标、运行状态条、近期任务与待审批列表。 |
| Overview（简体中文） | [中文切换效果](overview-zh.png) | 顶栏一键无刷新 EN / 简体中文全局切换（保护动态 Agent ID、工具名与正文不被误翻译）。 |
| Assistant · Chat | [桌面端](assistant-chat.png)、[移动端](assistant-mobile.png) | 右侧全局 Assistant 抽屉：服务端持久化会话、工具调用内联轨迹、上下文感知与流式回复。 |
| Assistant · Approvals | [桌面端](assistant-approvals.png) | PolicyGate 高危写操作挂起审批面板（参数 JSON 预览、关联运行跳转、批准/拒绝）。 |
| Assistant · Memory & Skills | [桌面端](assistant-memory.png) | 租户隔离 L2 工作区长期记忆（`MEMORY.md`）读写管理与渐进式 Skills 技能清单。 |
| Assistant · Settings | [桌面端](assistant-settings.png) | Assistant 指令设定、步数/输出 Token 上限、Token 预算配额、自动记忆与读工具审批开关。 |
| Assistant · Tool Access | [桌面端](assistant-tools.png) | 网关原生只读/写工具细粒度启用开关、策略标注与 JSON 参数 Schema 展开查看。 |
| Model Requests | [列表](requests.png)、[请求详情](request-detail.png) | 模型调用日志、缓存命中标签过滤、CSV 导出及单条请求详情抽屉（支持一键带上下文向 Assistant 提问）。 |
| Assistant Tasks | [任务与时间线](assistant-tasks.png) | 后台 Agent 运行历史列表 + Execution Timeline 执行时间线（含工具调用折叠详情、暂停/恢复/取消/重试控制）。 |
| 移动端导航 | [导航抽屉](navigation-mobile.png) | `390 × 884` 窄屏响应式侧边栏抽屉导航。 |

## 网关治理与缓存（Gateway）

| 视图 | 截图 | 展示内容 |
| --- | --- | --- |
| Models & Providers | [模型供应商](providers.png)、[新增供应商](provider-setup.png) | 默认路由展示、供应商连接状态、路由模型列表与加密密钥接入弹窗。 |
| Response Cache | [语义缓存管理](cache.png) | Exact / Semantic 双开关状态、实时缓存测试表单与可检索的 Redis 缓存条目明细。 |

## 数据分析报表（Analytics）

以下 7 个分析子视图均基于同一套合成 7 天请求历史渲染：

| 报表 | 截图 |
| --- | --- |
| Overview | [分析总览](analytics-overview.png) |
| Requests | [请求量趋势](analytics-requests.png) |
| Cache Performance | [缓存命中率与节省估算](analytics-cache-performance.png) |
| Token Usage | [Token 消耗趋势](analytics-token-usage.png) |
| Cost Analysis | [成本趋势与供应商分布](analytics-cost-analysis.png) |
| Provider Performance | [供应商性能对比表](analytics-provider-performance.png) |
| Latency | [延迟分位数分布](analytics-latency.png) |

## 工作区设置（Settings）

| 分组 | 截图 |
| --- | --- |
| General | [应用基础信息](settings-general.png) |
| AI Configuration | [默认供应商、模型与超时重试](settings-ai-configuration.png) |
| Cache Settings | [精确/语义缓存开关、相似度阈值与 TTL](settings-cache-settings.png) |
| Database | [PostgreSQL / SQLite 与 Redis 连接状态](settings-database.png) |
| Logging | [运行日志级别与文件落盘配置](settings-logging.png) |
| Security | [鉴权状态与 Token 过期时长](settings-security.png) |
| Notification | [通知钩子与 SMTP 状态](settings-notification.png) |
| About | [版本信息与已启用核心特性](settings-about.png) |

## 运维诊断与登录（Administration & Sign in）

| 视图 | 截图 | 展示内容 |
| --- | --- | --- |
| Admin Console | [平台管理台](admin.png) | 平台级只读用户/工作区/请求/Token/成本汇总、核心服务健康状态与 7 天柱状图。 |
| System Diagnostics | [系统诊断](system.png) | 应用网关、Redis HNSW 索引、Embedding、Lifecycle、Health 与 Cache Stats 实时诊断。 |
| Sign in | [登录页](login.png) | GitHub / Google OAuth 登录入口与内置语言切换按钮。 |
