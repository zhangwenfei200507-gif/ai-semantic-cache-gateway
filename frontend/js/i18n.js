/* Global EN / 简体中文 switcher and lossless live DOM translator.
 * Default language remains English ("en") so existing tests and defaults stay intact.
 * Persists user preference in localStorage under "ascg_lang" ("en" | "zh").
 */
"use strict";

(function () {
  if (window.__ascgI18nInitialized) return;
  window.__ascgI18nInitialized = true;

  const STORAGE_KEY = "ascg_lang";
  const SKIP_TEXT_TAGS = new Set(["SCRIPT", "STYLE", "NOSCRIPT", "CODE", "PRE", "TEXTAREA", "INPUT", "SVG", "KBD", "TITLE"]);
  const SKIP_ATTR_TAGS = new Set(["SCRIPT", "STYLE", "NOSCRIPT", "CODE", "PRE", "SVG", "KBD", "TITLE"]);
  const SKIP_SELECTOR = "[data-no-i18n], .mono, .drawer-user-msg, .drawer-prose, .drawer-approval-args, .ag-text, .ag-id, .code-block";
  const ATTRS = ["placeholder", "title", "aria-label"];

  const DICT = {
    // Brand & Navigation
    "Agent Gateway": "Agent 网关",
    "Agent Gateway dashboard": "Agent 网关概览",
    "Operations console": "运维控制台",
    "AI Semantic Cache Gateway": "AI 语义缓存网关",
    "Skip to content": "跳至正文",
    "Workspace": "工作区",
    "Agent setup": "智能体配置",
    "Gateway": "网关管理",
    "Administration": "管理",
    "Overview": "概览",
    "Runs": "运行记录",
    "Approvals": "审批中心",
    "Agents": "智能体",
    "Tools": "工具",
    "Approved": "已批准",
    "Allowed": "自动放行",
    "Blocked": "已拦截",
    "Memory": "工作区记忆",
    "Cache": "语义缓存",
    "Requests": "请求记录",
    "Request history": "请求记录",
    "Model requests": "模型请求",
    "Assistant tasks": "助手任务",
    "Review model requests and follow assistant tasks from start to finish.": "查看模型请求、助手任务及工具执行过程。",
    "Chat": "对话",
    "Pending": "待审批",
    "Notes": "记忆",
    "Preferences": "设置",
    "Pending approvals": "待审批操作",
    "All pending approvals": "查看全部待审批操作",
    "This approval is no longer pending": "此操作已处理或已过期",
    "View task history": "查看助手任务",
    "Assistant instructions": "助手指令",
    "Maximum steps": "最大执行步数",
    "Output tokens per step": "每步输出 Token 上限",
    "Token budget": "Token 配额",
    "Per session": "每会话",
    "Per day": "每天",
    "Also ask before using read-only tools": "调用只读工具前也需要我确认",
    "Tool access": "工具权限",
    "Save settings": "保存设置",
    "Settings saved": "设置已保存",
    "Shared across this workspace. Do not store secrets.": "工作区成员可见，请勿写入密钥或隐私信息。",
    "This assistant requires approval for read-only tools.": "已设置为调用只读工具前需要确认。",
    "Summarize scoped gateway requests, latency, cache and cost.": "汇总请求量、延迟、缓存与费用。",
    "Find recent requests by status, latency, model or keyword.": "按状态、延迟、模型或关键词查找最近请求。",
    "List configured model routes, weights and workspace health.": "查看模型路由、权重和工作区健康状态。",
    "Update one automatic text route's weight after approval.": "经审批后调整文本模型的路由权重。",
    "Clear this workspace's semantic cache after approval.": "经审批后清理当前工作区的语义缓存。",
    "Search gateway docs, runbooks and workspace memory.": "搜索网关文档、操作手册和工作区记忆。",
    "Read current gateway metrics.": "读取当前网关指标。",
    "Models": "模型配置",
    "Providers": "模型供应商",
    "Analytics": "数据分析",
    "System": "系统诊断",
    "Admin": "平台管理",
    "Settings": "系统设置",
    "Sign out": "退出登录",
    "Administrator": "管理员",
    "Workspace member": "工作区成员",
    "Gateway operational": "网关运行正常",
    "Check gateway status": "请检查网关状态",
    "Status unavailable": "状态暂不可用",
    "Open navigation": "打开导航菜单",
    "Close navigation": "关闭导航菜单",
    "Refresh page": "刷新页面",
    "Assistant": "智能助手",
    "Gateway Agent": "网关智能体",
    "Toggle Assistant": "展开/收起智能助手",

    // Page subtitles
    "Track agent activity and review actions that need your decision.": "追踪智能体运行活动，并处理需要您审批的操作。",
    "Follow a task from the first message through tool calls and results.": "从首条消息起全程追踪任务的工具调用与执行结果。",
    "Review the exact changes an agent wants to make.": "审阅智能体发起的高危写操作及精确变更参数。",
    "Configure your agents and set limits for each task.": "配置智能体指令、最大推理步数与记忆偏好。",
    "Choose which gateway tools each agent can use.": "管理每个智能体可访问的网关原生工具权限。",
    "Review and add notes shared by an agent across this workspace.": "查看并维护当前工作区内智能体共享的长期记忆。",
    "Inspect stored responses and manage cache entries.": "查看已缓存的响应记录并管理缓存条目。",
    "Find a request and inspect its result, usage and cache outcome.": "检索历史请求，查看响应结果、Token 用量与缓存命中详情。",
    "Connect model providers and manage which models the gateway can use.": "接入模型供应商并管理网关可用的模型清单。",
    "Review recorded usage, cost and latency across your requests.": "分析请求的 Token 消耗、成本节省与延迟趋势。",
    "Inspect gateway services, Redis and runtime diagnostics.": "查看网关核心服务、Redis 与运行时健康诊断。",
    "Monitor platform users, workspaces and service health.": "监控平台用户、工作区分布与服务运行状态。",
    "Manage your workspace configuration and defaults.": "管理当前工作区的默认参数与策略配置。",

    // Login & Onboarding
    "Sign in": "登录",
    "Open your Agent Gateway workspace.": "进入您的 Agent 网关工作区。",
    "Run agents with control over every change.": "可控运行智能体，每一步变更均可审阅。",
    "Connect models, follow tool calls and approve workspace changes.": "统一接入多模型、追踪工具轨迹，并审批工作区写操作。",
    "Prompt": "提示词",
    "Agent tools": "智能体工具",
    "Continue with GitHub": "使用 GitHub 登录",
    "Continue with Google": "使用 Google 登录",
    "Sign-in was cancelled.": "已取消登录。",
    "Sign-in could not be completed. Please try again.": "登录未完成，请稍后重试。",
    "Getting started": "快速上手",
    "Getting started steps": "快速上手步骤",
    "Welcome to Agent Gateway": "欢迎使用 Agent 网关",
    "Connect your first AI provider and start using your gateway in minutes.": "接入首个模型供应商，即可开始使用网关。",
    "Finish connecting your provider": "完成供应商连接",
    "Your provider is saved securely. Test the connection to start sending requests.": "供应商配置已保存。请先测试连接，再发送请求。",
    "Verify Provider Connection": "验证供应商连接",
    "Your gateway is ready": "网关已就绪",
    "Open the global Assistant drawer (Ctrl+J / ⌘J) to send your first request, then explore usage and analytics.": "打开智能助手（Ctrl+J / ⌘J）发送首条请求，随后即可查看用量和分析数据。",
    "Connect Provider": "接入模型供应商",
    "Add your Provider and verify the connection.": "添加模型供应商并验证连接。",
    "Verify Connection": "验证连接",
    "Test in Playground": "在智能助手中测试",
    "Send your first request with your own key.": "使用自己的密钥发送首条请求。",
    "Explore Analytics": "查看数据分析",
    "Review usage, latency and cache performance.": "查看用量、延迟和缓存表现。",
    "View Analytics": "查看分析",
    "Add Your First Provider": "添加首个模型供应商",
    "Open Assistant": "打开智能助手",
    "Current": "当前步骤",
    "Locked": "未解锁",
    "Open": "前往",

    // Overview / Runs / Approvals / Agents / Tools / Memory
    "New run": "新建运行",
    "Start run": "开始运行",
    "Run activity": "运行概览",
    "No runs yet": "暂无运行记录",
    "Completed": "已完成",
    "Mean completion time": "平均完成耗时",
    "Tool calls": "工具调用次数",
    "Tokens": "Token 用量",
    "Recorded cost": "记录成本",
    "Most recent on the right": "最新记录在右侧",
    "Recent runs": "最近运行",
    "View all": "查看全部",
    "Start your first task": "开始您的首个任务",
    "Use New run or open the Assistant to get started.": "点击「新建运行」或打开右侧智能助手即可开始。",
    "Review": "去审阅",
    "All caught up": "全部已处理",
    "Proposed changes appear here before they run.": "智能体发起的写操作将在执行前出现在此处等待审批。",
    "Execution timeline": "执行时间线",
    "Run history": "运行历史",
    "No runs here": "暂无运行历史",
    "Start a new task or open the Assistant.": "可发起新任务或打开右侧智能助手。",
    "Review action": "去审批操作",
    "Waiting for the current step to finish.": "正在等待当前推理/工具步骤安全结束。",
    "Proposed tools": "计划调用的工具",
    "Task": "任务描述",
    "Agent": "智能体",
    "Runs in the background. Changes to the workspace require approval.": "任务将在后台执行；任何工作区写变更均需人工审批。",
    "Check recent errors and summarize affected models.": "检查近期错误请求并汇总受影响的模型。",
    "No pending approvals": "暂无待审批操作",
    "Write operations will appear here for review.": "高危写操作会在此挂起等待您的确认。",
    "Inspect run": "查看运行详情",
    "Standalone approval": "独立审批",
    "Run details unavailable": "无法查看关联运行详情",
    "Run not found in this account.": "当前账号下找不到该任务。",
    "Approve and run": "批准并执行",
    "Approve": "批准",
    "Reject": "拒绝",
    "Potential prompt injection detected. Verify the original request.": "检测到疑似提示词注入风险，请仔细核对原始请求。",
    "Agent settings": "智能体设置",
    "Create agent": "创建智能体",
    "Cancel new agent": "取消新建",
    "New agent": "新建智能体",
    "New agent ID": "新智能体 ID",
    "Instructions": "角色与行为指令",
    "Summarize errors and recommend next steps.": "汇总异常日志并给出下一步排查建议。",
    "Maximum model steps": "最大模型推理步数",
    "Save completed chats to shared workspace memory": "自动将已完成对话写入工作区共享记忆",
    "Manage tools": "管理工具权限",
    "Save agent": "保存智能体",
    "Available skills": "可用技能",
    "Agent settings saved": "智能体设置已保存",
    "Choose a different agent ID": "请更换一个未占用的智能体 ID",
    "Write tools always require approval. Changes apply to the next tool call, including pending approvals.": "写工具始终需要人工审批。权限变更会作用于下一次工具调用（包含挂起中的审批）。",
    "Parameters": "参数结构",
    "Read only": "只读",
    "Approval required": "需要审批",
    "Cache off": "缓存已关闭",
    "Save tool access": "保存工具权限",
    "Shared note": "共享记忆笔记",
    "Add a preference or operational note.": "添加工作区偏好设置或运维排查备忘。",
    "Visible across this workspace. Leave out credentials and private information.": "当前工作区共享可见，请勿填写密钥或个人隐私信息。",
    "Add memory": "添加记忆",
    "Recent memories": "近期记忆",
    "No memories yet": "暂无记忆条目",
    "Add a shared note or enable memory in Agents.": "您可以手动添加笔记，或在智能体设置中开启自动记忆。",

    // Run & Approval Statuses
    "Running": "运行中",
    "Queued": "排队中",
    "Paused": "已暂停",
    "Pausing": "暂停中",
    "Cancelling": "取消中",
    "Cancelled": "已取消",
    "Awaiting approval": "待审批",
    "Executing": "执行中",
    "Finalizing": "收尾中",
    "Failed": "失败",
    "Rejected": "已拒绝",
    "The proposed tool action was rejected.": "已拒绝此操作，工具未执行。",
    "Expired": "已过期",
    "Denied": "已拦截",
    "Max steps reached": "达到最大步数",
    "Pause": "暂停",
    "Resume": "恢复",
    "Cancel": "取消",
    "Retry": "重试",
    "User": "用户",
    "Tool": "工具",

    // Global Assistant Drawer
    "Model chat": "模型对话",
    "Reading preferences": "阅读显示设置",
    "Chat history": "历史会话",
    "Workspace memory and skills": "工作区记忆与技能",
    "New conversation": "新建对话",
    "Expand width": "加宽面板",
    "Restore width": "恢复默认宽度",
    "Close (Esc)": "关闭 (Esc)",
    "Close assistant": "关闭智能助手",
    "Close": "关闭",
    "Ask the gateway agent…": "向网关智能体提问…",
    "Ask the gateway agent...": "向网关智能体提问…",
    "Message the assistant…": "向智能助手发消息…",
    "Ask the assistant…": "向智能助手提问…",
    "Choose a model": "选择模型",
    "Auto routing": "自动路由",
    "Send": "发送",
    "Stop": "停止",
    "Send message": "发送消息",
    "Text size": "字体大小",
    "Small": "小",
    "Default": "默认",
    "Large": "大",
    "Conversations": "会话列表",
    "Clear context": "清空上下文",
    "New chat": "新建对话",
    "Load more conversations": "加载更多会话",
    "Load earlier messages": "加载更早消息",
    "Delete conversation": "删除对话",
    "Workspace memory": "工作区记忆",
    "Refresh": "刷新",
    "Pin": "固定",
    "Pin a persistent fact for this workspace…": "固定一条当前工作区的持久知识…",
    "Loading…": "加载中…",
    "Loading tenant memory…": "正在加载工作区记忆…",
    "No workspace memory saved yet.": "暂未保存任何工作区记忆。",
    "No skills loaded": "暂未加载技能",
    "Pinned to workspace MEMORY.md": "已固定到工作区 MEMORY.md",
    "Choose a prompt to edit before sending.": "选择一条快捷指令，编辑后发送。",
    "Manage access": "管理权限",
    "Check gateway health": "检查网关健康指标",
    "Investigate failed requests": "排查失败请求",
    "Compare model routes": "对比模型路由与权重",
    "Search the knowledge base": "检索网关知识库",
    "Adjust a route weight": "调整模型路由权重",
    "Clear the workspace cache": "清理工作区语义缓存",
    "Approval": "需审批",
    "Tool approval required": "需要工具执行审批",
    "Action requires approval:": "操作需要审批：",
    "PolicyGate paused this operation pending confirmation.": "策略门禁已暂停此操作，等待您的确认。",
    "Approval expired": "审批已过期",
    "Approval pending": "有待审批操作",
    "Context summarized": "上下文已压缩摘要",
    "Streaming…": "流式响应中…",
    "Thinking…": "思考中…",
    "Summarized": "已摘要",
    "Copy": "复制",
    "Copied": "已复制",
    "Download": "下载",
    "Copy link": "复制链接",
    "View execution timeline": "查看执行时间线",
    "Skipped for this Agent session": "Agent 会话自动跳过语义缓存",
    "Image generation": "图像生成",
    "Checking configured model routes": "正在检查已配置的模型路由",
    "Reading gateway metrics": "正在读取网关指标",
    "Searching recent request logs": "正在检索近期请求日志",
    "Searching gateway knowledge": "正在检索网关知识库",
    "Updating the approved route weight": "正在更新已批准的路由权重",
    "Clearing the approved workspace cache": "正在清理已批准的工作区缓存",
    "Run details": "运行详情",
    "Model": "模型",
    "Trace": "链路追踪",
    "Session lock": "会话锁",
    "Disclosed skill": "已加载技能",
    "Executed tool": "已执行工具",
    "Memory recalled": "召回记忆",
    "Daily quota": "每日配额",
    "Ask about gateway requests, models, cache, or workspace operations.": "询问网关请求、模型路由、语义缓存或执行受控的运维操作。",
    "Approved operation completed": "已批准操作执行完成",
    "Approved operation failed": "已批准操作执行失败",

    // Requests / Models / Cache / Analytics / Settings / Admin
    "Recorded Requests": "已记录请求",
    "Up to 500 recent requests": "最近最多 500 条请求",
    "Used Tokens": "已消耗 Token",
    "Recorded usage": "历史记录用量",
    "Saved Tokens": "节省 Token",
    "Estimated cache savings": "缓存节省估算",
    "Total Cost": "总成本",
    "Calculated from provider pricing": "按供应商定价计算",
    "Request History": "请求历史",
    "Search request, question, provider…": "搜索请求 ID、提问内容或供应商…",
    "All cache types": "全部缓存类型",
    "Exact": "精确命中",
    "Semantic": "语义命中",
    "Miss": "未命中",
    "Bypassed": "已旁路",
    "Exact hit": "精确命中",
    "Semantic hit": "语义命中",
    "Unspecified hit": "未分类命中",
    "No outcome": "无结果",
    "All statuses": "全部状态",
    "Success": "成功",
    "Error": "错误",
    "Export CSV": "导出 CSV",
    "Clear History": "清空历史",
    "History cleared": "请求历史已清空",
    "Request": "请求 ID",
    "Question": "提问",
    "Provider": "供应商",
    "Used": "消耗",
    "Saved": "节省",
    "Cost": "成本",
    "Action": "操作",
    "View": "查看",
    "Previous": "上一页",
    "Next": "下一页",
    "No matching request history": "暂无匹配的请求记录",
    "Loading requests…": "正在加载请求历史…",
    "Loading providers…": "正在加载模型供应商…",
    "Loading settings…": "正在加载设置…",
    "Loading cache…": "正在加载缓存信息…",
    "Loading analytics…": "正在加载分析数据…",
    "Loading system diagnostics…": "正在加载系统诊断…",
    "Loading admin console…": "正在加载管理控制台…",
    "Gateway settings": "网关设置",
    "Configuration": "配置管理",
    "General": "常规设置",
    "AI Configuration": "AI 模型配置",
    "Cache Settings": "缓存设置",
    "Database": "数据库",
    "Logging": "日志设置",
    "Security": "安全设置",
    "Notifications": "通知设置",
    "About": "关于",
    "Manage the live gateway behavior and inspect connected services.": "管理网关实时运行参数并查看已连接的基础服务。",
    "Add Provider": "添加供应商",
    "Save": "保存",
    "Save Changes": "保存更改",
    "Test": "测试连接",
    "Testing…": "测试中…",
    "Delete": "删除",
    "Edit": "编辑",
    "Enabled": "已启用",
    "Disabled": "已禁用",
    "No cached answers yet": "暂无已缓存回答",
    "Clear Cache": "清理缓存",
    "Cache cleared": "缓存已清理",
  };

  const PATTERNS = [
    [/^Latest (\d+) of (.+)$/, "最近 $1 / 共 $2 条"],
    [/^(\d+) completed out of (\d+) finished$/, "已完成 $1 / 共结束 $2 次"],
    [/^Category '(.+)' requires explicit human approval via \/v1\/agent\/approve$/, "此类操作（$1）需要人工审批。"],
    [/^Pending decisions \((\d+)\)$/, "待审批决策 ($1)"],
    [/^Chats \((\d+)\)$/, "会话 ($1)"],
    [/^Policy (.+)$/, "策略版本 $1"],
    [/^Expires (.+)$/, "过期时间 $1"],
    [/^Completed · (.+)$/, "已完成 · $1"],
    [/^Approved · (.+)$/, "已批准 · $1"],
    [/^Rejected · (.+)$/, "已拒绝 · $1"],
    [/^Failed · (.+)$/, "失败 · $1"],
    [/^(\d+) tool calls?$/, "$1 次工具调用"],
    [/^(\d+) tools?$/, "$1 个工具"],
    [/^(\d+) skills?$/, "$1 项技能"],
    [/^(\d+) memor(?:y|ies)$/, "$1 条记忆"],
    [/^(\d+) messages?$/, "$1 条消息"],
    [/^(\d+) turns?$/, "$1 轮对话"],
    [/^(.+) total$/, "共 $1 条"],
    [/^(\d+) loaded$/, "已加载 $1 项"],
    [/^(\d+) shown$/, "已显示 $1 条"],
    [/^Page (\d+) \/ (\d+) · (\d+) records$/, "第 $1 / $2 页 · 共 $3 条记录"],
    [/^Switch to (light|dark|sakura) theme$/, (_, t) => {
      const names = { light: "浅色", dark: "深色", sakura: "樱花" };
      return `切换为${names[t] || t}主题`;
    }],
    [/^Toggle Assistant \((.+)\)$/, "展开/收起智能助手 ($1)"],
    [/^Context: (.+)$/, (_, rest) => "上下文：" + translateText(rest)],
    [/^(.+) · Agent Gateway$/, (_, p) => translateText(p) + " · Agent 网关"],
  ];

  const origText = new WeakMap();
  const origAttrs = new WeakMap();
  let currentLang = readSavedLang();
  let observer = null;
  let applying = false;

  function readSavedLang() {
    try {
      const saved = localStorage.getItem(STORAGE_KEY);
      if (saved === "zh" || saved === "en") return saved;
    } catch {}
    return "en";
  }

  function translateSegment(trimmed) {
    if (!trimmed) return trimmed;
    if (Object.hasOwn(DICT, trimmed)) return DICT[trimmed];
    for (const [re, replacement] of PATTERNS) {
      if (re.test(trimmed)) return trimmed.replace(re, replacement);
    }
    // Handle middot-joined composite strings such as "qa-reviewer · Dec 13, 19:20 · 2 tool calls"
    if (trimmed.includes(" · ")) {
      const parts = trimmed.split(" · ");
      let changed = false;
      const mapped = parts.map(part => {
        const next = translateSegment(part.trim());
        if (next !== part.trim()) changed = true;
        return next;
      });
      if (changed) return mapped.join(" · ");
    }
    return trimmed;
  }

  function translateText(raw) {
    if (typeof raw !== "string") return raw;
    const match = /^(\s*)([\s\S]*?)(\s*)$/.exec(raw);
    if (!match || !match[2]) return raw;
    const translated = translateSegment(match[2]);
    return translated === match[2] ? raw : match[1] + translated + match[3];
  }

  function shouldSkipText(el) {
    if (!el || el.nodeType !== 1) return false;
    if (SKIP_TEXT_TAGS.has(el.tagName)) return true;
    return Boolean(el.closest && el.closest(SKIP_SELECTOR));
  }

  function shouldSkipAttrs(el) {
    if (!el || el.nodeType !== 1) return false;
    if (SKIP_ATTR_TAGS.has(el.tagName)) return true;
    return Boolean(el.closest && el.closest(SKIP_SELECTOR));
  }

  function processTextNode(node) {
    const parent = node.parentElement;
    if (!parent || shouldSkipText(parent)) return;
    if (!origText.has(node)) {
      origText.set(node, node.nodeValue);
    }
    const base = origText.get(node);
    const target = currentLang === "zh" ? translateText(base) : base;
    if (node.nodeValue !== target) {
      node.nodeValue = target;
    }
  }

  function processElementAttrs(el) {
    if (!el || el.nodeType !== 1 || shouldSkipAttrs(el)) return;
    let map = origAttrs.get(el);
    for (const attr of ATTRS) {
      if (!el.hasAttribute(attr)) continue;
      if (!map) {
        map = {};
        origAttrs.set(el, map);
      }
      if (!(attr in map)) {
        map[attr] = el.getAttribute(attr);
      }
      const base = map[attr];
      const target = currentLang === "zh" ? translateText(base) : base;
      if (el.getAttribute(attr) !== target) {
        el.setAttribute(attr, target);
      }
    }
  }

  function walk(root) {
    if (!root) return;
    if (root.nodeType === 3) {
      processTextNode(root);
      return;
    }
    if (root.nodeType === 1) {
      if (shouldSkipAttrs(root)) return;
      processElementAttrs(root);
    }
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT);
    let node = walker.nextNode();
    while (node) {
      if (node.nodeType === 3) {
        processTextNode(node);
      } else if (node.nodeType === 1) {
        processElementAttrs(node);
      }
      node = walker.nextNode();
    }
  }

  let baseDocTitle = document.title;

  function syncTitle() {
    if (currentLang === "zh") {
      document.title = translateText(baseDocTitle);
    } else {
      document.title = baseDocTitle;
    }
  }

  function syncLangButtons() {
    document.querySelectorAll("#lang-toggle, [data-lang-toggle]").forEach(btn => {
      const nextIsZh = currentLang !== "zh";
      const text = nextIsZh ? "中" : "EN";
      if (btn.textContent !== text) btn.textContent = text;
      const label = nextIsZh ? "切换为简体中文" : "Switch to English";
      if (btn.title !== label) btn.title = label;
      if (btn.getAttribute("aria-label") !== label) btn.setAttribute("aria-label", label);
      const pressed = String(currentLang === "zh");
      if (btn.getAttribute("aria-pressed") !== pressed) btn.setAttribute("aria-pressed", pressed);
    });
  }

  function applyLanguage(lang, { persist = true } = {}) {
    const normalized = lang === "zh" ? "zh" : "en";
    currentLang = normalized;
    if (persist) {
      try {
        localStorage.setItem(STORAGE_KEY, normalized);
      } catch {}
    }
    document.documentElement.lang = normalized === "zh" ? "zh-CN" : "en";
    document.documentElement.dataset.lang = normalized;

    applying = true;
    try {
      syncTitle();
      if (document.body) walk(document.body);
      syncLangButtons();
    } finally {
      applying = false;
    }
    window.dispatchEvent(new CustomEvent("ascg:lang-change", { detail: { lang: normalized } }));
    return normalized;
  }

  function startObserver() {
    if (observer || !document.body) return;
    observer = new MutationObserver(mutations => {
      if (applying) return;
      applying = true;
      try {
        for (const m of mutations) {
          if (m.type === "characterData") {
            const node = m.target;
            if (node.parentElement && !shouldSkipText(node.parentElement)) {
              // Capture updated English source text if overwritten by app JS
              const val = node.nodeValue;
              if (currentLang === "en" || translateText(val) !== val) {
                origText.set(node, val);
              }
              if (currentLang === "zh") processTextNode(node);
            }
          } else if (m.type === "attributes" && m.target.nodeType === 1) {
            const el = m.target;
            if (!shouldSkipAttrs(el) && ATTRS.includes(m.attributeName)) {
              const val = el.getAttribute(m.attributeName);
              if (val != null) {
                let map = origAttrs.get(el);
                if (!map) {
                  map = {};
                  origAttrs.set(el, map);
                }
                if (currentLang === "en" || translateText(val) !== val) {
                  map[m.attributeName] = val;
                }
                if (currentLang === "zh") processElementAttrs(el);
              }
            }
          } else if (m.type === "childList") {
            for (const added of m.addedNodes) {
              if (added.nodeType === 1 || added.nodeType === 3) {
                if (currentLang === "zh") walk(added);
                else if (added.nodeType === 1) {
                  if (added.id === "lang-toggle" || added.querySelector?.("#lang-toggle")) {
                    syncLangButtons();
                  }
                }
              }
            }
          }
        }
        syncLangButtons();
      } finally {
        applying = false;
      }
    });
    observer.observe(document.body, {
      subtree: true,
      childList: true,
      characterData: true,
      attributes: true,
      attributeFilter: ATTRS,
    });
  }

  window.getLanguage = () => currentLang;
  window.applyLanguage = lang => applyLanguage(lang, { persist: true });
  window.toggleLanguage = () => applyLanguage(currentLang === "zh" ? "en" : "zh", { persist: true });
  window.t = text => (currentLang === "zh" ? translateText(String(text ?? "")) : String(text ?? ""));

  function boot() {
    baseDocTitle = document.title;
    startObserver();
    applyLanguage(currentLang, { persist: false });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot, { once: true });
  } else {
    boot();
  }
})();
