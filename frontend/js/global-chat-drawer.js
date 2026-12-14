"use strict";

/**
 * GlobalChatDrawer — Unified, restrained right slide-over AI / Agent assistant.
 * - Mounted globally across all console pages (no standalone Playground needed).
 * - Server-backed conversations, with local history when Agent Gateway is disabled.
 * - Readable Memory Window: inspect and pin tenant-isolated MEMORY.md entries + view active progressive skills.
 * - Streams /v1/agent/chat and displays tool progress and approvals in place.
 *   with silent page/resource context injection, compact inline trace pill, and inline PolicyGate approval cards.
 */
(function () {
  if (window.__ascgDrawerInitialized) return;
  window.__ascgDrawerInitialized = true;

  const agentId = "console-assistant";
  const panels = window.assistantPanels;
  const historyLimit = 100;
  const sessionPageSize = 30;
  let drawerState = { open: false, wide: false, activeSessionId: "", sessions: [], draft: "", preferredModel: "auto" };
  let activeSubpanel = null;
  let activeController = null;
  let drawerMounted = false;
  let gatewayEnabled = null;
  let refreshing = null;
  let selection = 0;
  let sessionTotal = 0;
  let approving = false;
  let pendingRender = 0;
  let followLatest = true;
  const minWidth = 400;
  const maxWidth = () => Math.max(minWidth, Math.min(1160, window.innerWidth - 48));
  const fitWidth = value => Math.max(minWidth, Math.min(maxWidth(), Math.round(value)));
  const defaultWidth = () => fitWidth(Math.max(500, Math.min(620, window.innerWidth * .34)));
  const textSizes = [15, 16, 18];

  function storageKey(version = 3) {
    const identity = window.getConsoleIdentity?.();
    const uid = String(identity?.id || "guest");
    const wid = String(identity?.workspaceId || "0");
    return ["ascg_drawer", "v" + version, uid, wid].join("_");
  }

  function createEmptySession(model = drawerState.preferredModel, id = "") {
    return { id, title: "New conversation", model, turns: [], updatedAt: new Date().toISOString() };
  }

  const activeSession = () => drawerState.sessions.find(session => session.id === drawerState.activeSessionId);
  const endpoint = (id, suffix = "") => "/v1/agent/sessions/" + encodeURIComponent(id) + suffix;
  const newLocalId = () => window.crypto?.randomUUID?.() || (Date.now().toString(36) + Math.random().toString(36).slice(2));

  function loadState() {
    try {
      const saved = JSON.parse(localStorage.getItem(storageKey()) || localStorage.getItem(storageKey(2)) || "{}");
      drawerState.open = Boolean(saved.open);
      drawerState.wide = Boolean(saved.wide);
      if (Number.isInteger(saved.width)) drawerState.width = saved.width;
      if (textSizes.includes(saved.textSize)) drawerState.textSize = saved.textSize;
      drawerState.activeSessionId = String(saved.activeSessionId || "");
      drawerState.draft = String(saved.draft || "");
      drawerState.preferredModel = String(saved.preferredModel || "auto");
    } catch {}
  }

  function saveState() {
    const { open, wide, width, textSize, activeSessionId, draft, preferredModel } = drawerState;
    try {
      localStorage.setItem(storageKey(), JSON.stringify({ open, wide, width, textSize, activeSessionId, draft, preferredModel }));
      if (gatewayEnabled === false) {
        localStorage.setItem(storageKey(2), JSON.stringify({
          activeSessionId, sessions: drawerState.sessions.slice(0, 25).map(session => ({
            ...session, turns: session.turns.slice(-40),
          })),
        }));
      }
    } catch {}
  }

  function enableLocalFallback() {
    gatewayEnabled = false;
    try {
      const previous = JSON.parse(localStorage.getItem(storageKey(2)) || "{}");
      drawerState.sessions = (Array.isArray(previous.sessions) ? previous.sessions : []).map(session => ({
        ...session,
        turns: (session.turns || []).map(turn => ({
          ...turn, streaming: false,
          error: turn.streaming ? "Connection interrupted." : turn.error,
        })),
      }));
      drawerState.activeSessionId = previous.activeSessionId || drawerState.sessions[0]?.id || "";
    } catch {
      drawerState.sessions = [];
      drawerState.activeSessionId = "";
    }
  }

  function sessionHeader(record) {
    return {
      id: record.session_id, title: record.title, model: record.model,
      messageCount: record.message_count, updatedAt: record.updated_at,
      hasSummary: Boolean(record.summary), hasPending: Boolean(record.has_pending_approval),
    };
  }

  function restoreTurns(records, pendingApprovals) {
    const turns = [];
    const runs = new Map();
    function makeTurn(record, question = "") {
      const turn = {
        id: record.message_id || record.approval_id,
        conversationRunId: record.conversation_run_id || record.run_id, status: record.run_status,
        question, answer: "", images: [], tools: {}, traceId: record.trace_id,
      };
      turns.push(turn);
      return turn;
    }
    for (const record of records) {
      let turn = runs.get(record.run_id);
      if (record.role === "user" || !turn) {
        turn = makeTurn(record, record.role === "user" ? record.content : "");
        runs.set(record.run_id, turn);
      }
      if (record.role === "assistant" && !record.tool_calls?.length) {
        turn.answer = record.content === "[已生成图片]" ? "" : record.content;
        turn.meta = record.metadata || {};
        turn.status = turn.meta.status;
        turn.images = turn.meta.images || [];
        turn.approvedTool = turn.meta.approved_tool_execution;
      } else if (record.role === "tool") {
        turn.tools[record.tool_call_id] = {
          ...record.metadata, tool: record.tool_name, summary: record.content,
          status: record.metadata?.status || "completed",
        };
      }
      if (record.trace_id) runs.set(record.trace_id, turn);
    }
    for (const approval of pendingApprovals) {
      const turn = runs.get(approval.conversation_run_id) || runs.get(approval.run_id)
        || runs.get(approval.trace_id) || makeTurn(approval);
      setApproval(turn, {
        ...approval, pending_tool_call: {
          tool: approval.tool_name, arguments: approval.tool_arguments,
          category: approval.category, reason: approval.reason,
        },
      });
    }
    return turns;
  }

  async function loadSession(id, { beforeSeq } = {}) {
    const revision = selection;
    const target = drawerState.sessions.find(session => session.id === id);
    const data = await window.api(endpoint(id, "/messages?limit=" + historyLimit + (beforeSeq ? "&before_seq=" + beforeSeq : "")));
    if (revision !== selection) return;
    if (target && !drawerState.sessions.includes(target)) return;
    const server = sessionHeader(data.session);
    const session = target || { ...server, turns: [] };
    const records = beforeSeq ? [...data.messages, ...(session.records || [])] : data.messages;
    Object.assign(session, server, {
      turns: restoreTurns(records, data.pending_approvals || []),
      hasPending: Boolean(data.pending_approvals?.length), records,
      beforeSeq: data.messages.length === historyLimit ? data.messages[0].seq_no : null,
    });
    if (!target) drawerState.sessions.push(session);
  }

  async function refreshSessions({ more = false } = {}) {
    if (gatewayEnabled === false || activeController || approving) return;
    if (refreshing) return refreshing;
    const currentSelection = selection;
    refreshing = (async () => {
      const offset = more ? drawerState.sessions.length : 0;
      let data;
      try {
        data = await window.api("/v1/agent/sessions?agent_id=" + agentId + "&limit=" + sessionPageSize + "&offset=" + offset);
      } catch (err) {
        if (currentSelection !== selection) return;
        if (err.status !== 404 && err.status !== 405) throw err;
        enableLocalFallback();
        return;
      }
      if (currentSelection !== selection) return;
      if (gatewayEnabled !== true) {
        gatewayEnabled = true;
        panels.watch(() => gatewayEnabled);
      }
      updateSuggestions(data.disabled_tools || []);
      sessionTotal = data.total;
      const prior = new Map(drawerState.sessions.map(session => [session.id, session]));
      const page = data.sessions.map(record => {
        const header = sessionHeader(record);
        return Object.assign(prior.get(header.id) || { turns: [] }, header);
      });
      drawerState.sessions = more ? [...prior.values(), ...page.filter(session => !prior.has(session.id))] : page;
      const id = drawerState.activeSessionId || page[0]?.id;
      if (id && !more) {
        try {
          await loadSession(id);
          if (currentSelection === selection) drawerState.activeSessionId = id;
        } catch (err) {
          if (err.status !== 404) throw err;
          if (currentSelection !== selection) return;
          drawerState.activeSessionId = page[0]?.id || "";
          if (page[0]) await loadSession(page[0].id);
        }
      }
    })().finally(() => {
      refreshing = null;
      if (currentSelection === selection) updateView();
    });
    return refreshing;
  }

  function updateSuggestions(disabled) {
    disabledTools = new Set(disabled);
    const menu = document.getElementById("drawer-tool-menu");
    menu?.querySelectorAll("[data-suggestion]").forEach(button => button.remove());
    menu?.insertAdjacentHTML("beforeend", suggestionList());
  }

  function refreshOnOpen() {
    void refreshSessions().catch(err => window.toast?.(err.message || "Could not load conversations", "error"));
  }

  function escapeHtml(v) {
    return typeof window.esc === "function"
      ? window.esc(v)
      : String(v ?? "").replace(/[&<>"']/g, m => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#039;" }[m]));
  }

  const paths = {
    agent: "M3 6h3c5 0 6 12 11 12h4m-4-4 4 4-4 4M3 18h3c5 0 6-12 11-12h4m-4-4 4 4-4 4",
    history: "M3 12a9 9 0 1 0 2.5-6.2L3 8m0-5v5h5m4-1v5l3 2",
    memory: "M12 3 2 8l10 5 10-5-10-5ZM2 12l10 5 10-5M2 16l10 5 10-5",
    plus: "M12 5v14M5 12h14", close: "m6 6 12 12M6 18 18 6",
    expand: "M14 4h6v6m0-6-7 7M10 20H4v-6m0 6 7-7",
    shrink: "M20 4l-7 7m0-6v6h6M4 20l7-7m-6 0h6v6",
    down: "m6 9 6 6 6-6", send: "M12 20V4m-7 7 7-7 7 7", stop: "M6 6h12v12H6z",
    copy: "M9 9h11v12H9zM5 15H3V3h11v2",
    download: "M12 3v12m-5-5 5 5 5-5M4 16v4h16v-4",
    check: "m4 12 5 5L20 6", retry: "M3 4v6h6M3 10a9 9 0 1 1 2 8",
    tools: "M3 7h4m4 0h10M3 17h10m4 0h4M7 5h4v4H7zM13 15h4v4h-4z",
    details: "M4 13h4l3-9 4 16 2-7h3",
    trash: "M4 6h16M9 6V3h6v3m-9 0 1 15h10l1-15M10 10v7m4-7v7",
    insert: "M18 18 6 6m0 10V6h10",
    lock: "M5 10h14v11H5zM8 10V7a4 4 0 1 1 8 0v3m-4 4v3",
  };
  const icon = name => paths[name]
    ? `<svg class="ui-icon" viewBox="0 0 24 24" aria-hidden="true"><path d="${paths[name]}"/></svg>`
    : window.gatewayIcon(name);

  // Suggestions populate a draft. Only Send can start the run.
  let disabledTools = new Set();
  const suggestionTools = ["get_gateway_metrics", "query_recent_logs", "list_model_routes",
    "knowledge_search", "update_route_weight", "flush_semantic_cache"];
  const suggestions = [
    ["metrics", "Check gateway health", "Summarize my request volume, error rate, p95 latency and cache hit rate over the last 24 hours."],
    ["requests", "Investigate failed requests", "Look up my last 10 failed requests. Group them by cause and suggest fixes."],
    ["route", "Compare model routes", "List the model routes in this workspace and compare their weights and performance."],
    ["memory", "Search the knowledge base", "Search the gateway documentation for approval expiry and explain how to recover."],
    ["tools", "Adjust a route weight", "Help me adjust a model route weight. List the routes first and ask me which model and weight to use.", true],
    ["cache", "Clear the workspace cache", "Prepare to clear this workspace’s semantic cache and ask me for approval.", true],
  ];

  function suggestionList(limit = suggestions.length) {
    return suggestions.map(([glyph, label, prompt, approval], index) => disabledTools.has(suggestionTools[index]) ? "" :
      `<button type="button" class="drawer-suggestion" data-suggestion="${index}" title="${escapeHtml(prompt)}">
        ${icon(glyph)}<span>${label}</span>${approval ? `<small>${icon("lock")}Approval</small>` : ""}${icon("insert")}
      </button>`
    ).filter(Boolean).slice(0, limit).join("");
  }

  function fillDraft(value) {
    const input = document.getElementById("drawer-input");
    input.value = value;
    input.dispatchEvent(new Event("input"));
    input.focus();
  }

  function safeUrl(value) {
    if (typeof value === "string" && /^\/(?![\/\\])/.test(value)) return value;
    try {
      const url = new URL(value);
      return ["https:", "http:"].includes(url.protocol) ? url.href : "";
    } catch {
      return "";
    }
  }

  function renderMarkdown(text) {
    const raw = String(text || "");
    if (window.marked && window.DOMPurify) {
      const html = window.DOMPurify.sanitize(
        window.marked.parse(raw, { gfm: true, breaks: true }),
        {
          USE_PROFILES: { html: true },
          FORBID_TAGS: ["img", "style", "input", "form", "iframe", "button", "dialog", "textarea", "select"],
          FORBID_ATTR: ["style", "class", "id"],
          ALLOW_DATA_ATTR: false,
        }
      );
      return `<div class="drawer-prose">${html}</div>`;
    }
    return `<div class="drawer-prose"><p>${escapeHtml(raw).replace(/\n/g, "<br>")}</p></div>`;
  }

  function formatContextLabel(ctx) {
    if (!ctx) return "Workspace";
    const parts = [ctx.title || ctx.page || "Workspace"];
    if (ctx.resource_id) parts.push(String(ctx.resource_id));
    else if (ctx.query?.id) parts.push(String(ctx.query.id));
    return parts.join(" · ");
  }

  function updateContextBadge() {
    const el = document.getElementById("drawer-context-line");
    if (!el) return;
    const ctx = window.getConsoleContext ? window.getConsoleContext() : {};
    el.textContent = gatewayEnabled === false ? "Model chat" : formatContextLabel(ctx);
    el.title = JSON.stringify(ctx);
  }

  function syncHeaderCounts() {
    const title = document.getElementById("drawer-title");
    if (!title) return;
    title.textContent = "Assistant";
    updateContextBadge();
    document.getElementById("drawer-tools-btn").hidden = !gatewayEnabled;
    document.getElementById("drawer-input").placeholder = gatewayEnabled
      ? "Ask the gateway agent…" : "Message the assistant…";
    const sessionsBtn = document.getElementById("drawer-sessions-btn");
    document.getElementById("drawer-tabs").hidden = !gatewayEnabled;
    document.querySelectorAll("#drawer-tabs button").forEach(button => {
      const selected = button.dataset.panel === (["memory","settings","approvals"].includes(activeSubpanel) ? activeSubpanel : "chat");
      button.setAttribute("aria-pressed", String(selected));
    });
    if (sessionsBtn) sessionsBtn.setAttribute("aria-expanded", String(activeSubpanel === "sessions"));
    document.getElementById("drawer-display-btn").setAttribute("aria-expanded", String(activeSubpanel === "display"));
  }

  function syncReadingLayout() {
    const drawer = document.getElementById("global-chat-drawer");
    const handle = document.getElementById("drawer-resizer");
    const width = drawerState.wide ? maxWidth() : fitWidth(drawerState.width || defaultWidth());
    drawer.style.setProperty("--drawer-width", width + "px");
    drawer.style.setProperty("--reading-size", (drawerState.textSize || 16) + "px");
    handle.setAttribute("aria-valuemin", minWidth);
    handle.setAttribute("aria-valuemax", maxWidth());
    handle.setAttribute("aria-valuenow", width);
    handle.setAttribute("aria-valuetext", width + " pixels");
    handle.dataset.width = width + " px";
    const input = drawer.querySelector("#drawer-input");
    if (input.value) {
      input.style.height = "auto";
      input.style.height = Math.min(input.scrollHeight, 150) + "px";
    }
  }

  function bindResizer(drawer) {
    const handle = drawer.querySelector("#drawer-resizer");
    let drag = null;
    function resize(width, persist = true) {
      drawerState.width = width == null ? undefined : fitWidth(width);
      drawerState.wide = false;
      if (persist) {
        syncDrawerOpenUi();
        saveState();
      } else syncReadingLayout();
    }
    handle.onpointerdown = event => {
      if (event.button !== 0 || drag) return;
      handle.setPointerCapture(event.pointerId);
      drag = { x: event.clientX, width: drawer.getBoundingClientRect().width };
      drawer.classList.add("resizing");
    };
    handle.onpointermove = event => {
      if (!drag || !handle.hasPointerCapture(event.pointerId)) return;
      resize(drag.width + drag.x - event.clientX, false);
    };
    handle.onlostpointercapture = () => {
      drag = null;
      drawer.classList.remove("resizing");
      syncDrawerOpenUi();
      saveState();
    };
    handle.ondblclick = () => resize(null);
    handle.onkeydown = event => {
      const width = drawer.getBoundingClientRect().width;
      const step = event.shiftKey ? 80 : 20;
      const changes = { ArrowLeft: width + step, ArrowRight: width - step, Home: minWidth, End: maxWidth(), Enter: null };
      if (!Object.hasOwn(changes, event.key)) return;
      event.preventDefault();
      resize(changes[event.key]);
    };
    window.addEventListener("resize", syncReadingLayout);
    drawer.addEventListener("transitionend", event => {
      if (event.target === drawer && event.propertyName === "width") syncReadingLayout();
    });
  }

  function syncDrawerOpenUi() {
    const drawer = document.getElementById("global-chat-drawer");
    const backdrop = document.getElementById("chat-drawer-backdrop");
    const trigger = document.getElementById("open-chat-drawer");
    if (!drawer) return;
    drawer.inert = !drawerState.open;
    document.querySelector(".nav-assistant")?.setAttribute("aria-expanded", String(drawerState.open));
    document.documentElement.classList.toggle("assistant-open", drawerState.open);
    if (!drawerState.open) {
      drawer.querySelector("dialog[open]")?.close();
      document.getElementById("drawer-tool-menu").hidden = true;
      document.getElementById("drawer-tools-btn").setAttribute("aria-expanded", "false");
    }
    drawer.classList.toggle("open", drawerState.open);
    drawer.classList.toggle("wide", drawerState.wide);
    syncReadingLayout();
    drawer.setAttribute("aria-hidden", String(!drawerState.open));
    backdrop?.classList.toggle("open", drawerState.open);
    trigger?.setAttribute("aria-expanded", String(drawerState.open));
    const expandBtn = document.getElementById("drawer-expand-btn");
    if (expandBtn) {
      expandBtn.title = drawerState.wide ? "Restore width" : "Expand width";
      expandBtn.setAttribute("aria-label", expandBtn.title);
      expandBtn.innerHTML = icon(drawerState.wide ? "shrink" : "expand");
    }
  }

  function setDrawerOpen(open, { focusInput = true } = {}) {
    drawerState.open = Boolean(open);
    saveState();
    syncDrawerOpenUi();
    updateContextBadge();
    if (drawerState.open) refreshOnOpen();
    else document.getElementById("open-chat-drawer")?.focus({ preventScroll: true });
    if (drawerState.open && focusInput && !activeSubpanel) {
      setTimeout(() => drawerState.open && document.getElementById("drawer-input")?.focus(), 40);
    }
  }

  function updateView({ persist = true } = {}) {
    if (persist) saveState();
    const input = document.getElementById("drawer-input");
    const select = document.getElementById("drawer-model-select");
    if (input && input.value !== drawerState.draft) input.value = drawerState.draft;
    if (select) {
      select.value = activeSession()?.model || drawerState.preferredModel;
      if (!select.value) select.value = "auto";
    }
    void renderSubpanel();
    renderMessages();
    syncComposerBusy();
    syncHeaderCounts();
  }

  async function startNewSession() {
    if (activeController || approving) return;
    try {
      await refreshSessions();
      const model = activeSession()?.model || drawerState.preferredModel;
      let fresh;
      if (gatewayEnabled) {
        const record = await window.api("/v1/agent/sessions", {
          method: "POST",
          body: JSON.stringify({ agent_id: agentId, model }),
        });
        fresh = { ...sessionHeader(record), turns: [] };
        sessionTotal += 1;
      } else {
        fresh = createEmptySession(model, "sess_" + newLocalId());
      }
      ++selection;
      drawerState.sessions.unshift(fresh);
      drawerState.activeSessionId = fresh.id;
      drawerState.draft = "";
      activeSubpanel = null;
      updateView();
    } catch (err) {
      window.toast?.(err.message || "Could not create conversation", "error");
    }
  }

  async function switchSession(sessionId) {
    if (activeController || approving) return;
    const revision = ++selection;
    const prior = drawerState.activeSessionId;
    drawerState.activeSessionId = sessionId;
    activeSubpanel = null;
    updateView();
    try {
      if (gatewayEnabled) await loadSession(sessionId);
    } catch (err) {
      if (revision !== selection) return;
      drawerState.activeSessionId = prior;
      window.toast?.(err.message || "Could not load conversation", "error");
    }
    if (revision === selection) updateView();
  }

  async function deleteSession(sessionId) {
    if (activeController || approving || !window.confirm("Delete this conversation and its history?")) return;
    try {
      if (gatewayEnabled) {
        await window.api(endpoint(sessionId), { method: "DELETE" });
        sessionTotal = Math.max(0, sessionTotal - 1);
      }
      drawerState.sessions = drawerState.sessions.filter(session => session.id !== sessionId);
      if (drawerState.activeSessionId === sessionId) {
        const next = drawerState.sessions[0]?.id || "";
        if (next) await switchSession(next);
        else drawerState.activeSessionId = "";
      }
      updateView();
    } catch (err) {
      window.toast?.(err.message || "Could not delete conversation", "error");
    }
  }

  async function clearSession() {
    const session = activeSession();
    if (!session || activeController || approving || !window.confirm("Clear this conversation's messages and pending actions?")) return;
    try {
      if (gatewayEnabled) {
        await window.api(endpoint(session.id, "/clear"), { method: "POST" });
        await loadSession(session.id);
      } else {
        session.turns = [];
      }
      updateView();
    } catch (err) {
      window.toast?.(err.message || "Could not clear conversation", "error");
    }
  }

  function resetDrawer({ removeStored = false } = {}) {
    ++selection;
    activeController?.abort();
    activeController = null;
    gatewayEnabled = null;
    drawerState = { open: false, wide: false, activeSessionId: "", sessions: [], draft: "", preferredModel: "auto" };
    activeSubpanel = null;
    if (removeStored) {
      localStorage.removeItem(storageKey());
      localStorage.removeItem(storageKey(2));
    } else saveState();
    syncDrawerOpenUi();
    updateView({ persist: !removeStored });
  }

  function notifyDecision() {
    void panels.refreshCount();
    window.dispatchEvent(new Event("assistant:decision"));
  }

  function selectPanel(name, approval) {
    const focusTools = name === "tools";
    if (focusTools) name = "settings";
    activeSubpanel = name === "chat" ? null : name;
    void renderSubpanel({focusTools, approval});
  }

  async function renderSubpanel({focusTools = false, approval} = {}) {
    const panel = document.getElementById("drawer-subpanel");
    if (!panel) return;
    syncHeaderCounts();
    const full = ["settings","approvals","memory"].includes(activeSubpanel);
    document.getElementById("drawer-composer").hidden = full;
    document.getElementById("drawer-messages").hidden = full;
    panel.classList.toggle("assistant-page", full);
    if (full && panel.dataset.view === activeSubpanel) return;
    panel.dataset.view = activeSubpanel || "";
    panel.scrollTop = 0;
    if (!activeSubpanel) {
      panel.hidden = true;
      panel.innerHTML = "";
      return;
    }
    panel.hidden = false;

    if (activeSubpanel === "settings") {
      return panels.settings(panel, updateSuggestions, focusTools);
    }
    if (activeSubpanel === "approvals") {
      return panels.inbox(panel, () => {
        notifyDecision();
        refreshOnOpen();
      }, approval);
    }
    if (activeSubpanel === "display") {
      panel.innerHTML = `
        <div class="drawer-reading-options">
          <span>Text size</span>
          <div role="group" aria-label="Text size">
            ${textSizes.map((size, index) => `<button type="button" data-size="${size}"
              aria-pressed="${(drawerState.textSize || 16) === size}">${["Small", "Default", "Large"][index]}</button>`).join("")}
          </div>
        </div>
        <button type="button" id="drawer-reset-width" class="drawer-msg-action">${icon("retry")}Reset width</button>`;
      panel.querySelectorAll("[data-size]").forEach(button => {
        button.onclick = () => {
          drawerState.textSize = Number(button.dataset.size);
          panel.querySelectorAll("[data-size]").forEach(item => item.setAttribute("aria-pressed", String(item === button)));
          syncReadingLayout();
          saveState();
        };
      });
      panel.querySelector("#drawer-reset-width").onclick = () => {
        drawerState.width = undefined;
        drawerState.wide = false;
        syncDrawerOpenUi();
        saveState();
      };
      return;
    }

    if (activeSubpanel === "sessions") {
      const session = activeSession();
      const currentId = session?.id;
      panel.innerHTML = `
        <div class="drawer-subpanel-head">
          <span>Chats (${gatewayEnabled ? sessionTotal : drawerState.sessions.length})</span>
          <div class="drawer-session-actions">
            ${session ? '<button type="button" class="btn small" id="drawer-clear-session">Clear context</button>' : ""}
            <button type="button" class="btn small" id="drawer-sub-new">New chat</button>
          </div>
        </div>
        <div class="drawer-session-list">
          ${drawerState.sessions
            .map(
              s => `
            <div class="drawer-session-item ${s.id === currentId ? "active" : ""}">
              <button type="button" class="drawer-session-copy" data-switch-session="${escapeHtml(s.id)}" aria-current="${s.id === currentId}">
                <span class="drawer-session-title">${escapeHtml(s.title)}</span>
                <span class="drawer-session-meta">${escapeHtml(s.messageCount == null ? (s.turns.length + " turns") : (s.messageCount + " messages"))} · ${escapeHtml(new Date(s.updatedAt).toLocaleDateString())}</span>
                ${s.hasSummary ? '<span class="drawer-session-mark">Summarized</span>' : ""}
                ${s.hasPending ? '<span class="drawer-session-mark">Approval pending</span>' : ""}
              </button>
              <button type="button" class="drawer-session-del" data-del-session="${escapeHtml(s.id)}" title="Delete conversation" aria-label="Delete conversation">${icon("trash")}</button>
            </div>`
            )
            .join("")}
        </div>
        ${gatewayEnabled && drawerState.sessions.length < sessionTotal ? '<button class="btn small" id="drawer-more-sessions">Load more conversations</button>' : ""}`;
      panel.querySelector("#drawer-sub-new").onclick = startNewSession;
      const clear = panel.querySelector("#drawer-clear-session");
      if (clear) clear.onclick = clearSession;
      const more = panel.querySelector("#drawer-more-sessions");
      if (more) more.onclick = () => refreshSessions({ more: true }).catch(err => window.toast?.(err.message, "error"));
      panel.querySelectorAll("[data-switch-session]").forEach(el => {
        el.onclick = ev => {
          if (ev.target.closest("[data-del-session]")) return;
          switchSession(el.dataset.switchSession);
        };
      });
      panel.querySelectorAll("[data-del-session]").forEach(btn => {
        btn.onclick = ev => {
          ev.stopPropagation();
          deleteSession(btn.dataset.delSession);
        };
      });
      return;
    }

    if (activeSubpanel === "memory") {
      panel.innerHTML = `
        <div class="drawer-subpanel-head">
          <span>Workspace memory</span>
          <button type="button" class="btn small" id="drawer-mem-refresh">Refresh</button>
        </div>
        <p class="memory-notice">Shared across this workspace. Do not store secrets.</p>
        <form class="drawer-memory-form" id="drawer-memory-form">
          <textarea id="drawer-memory-input" rows="2" maxlength="8000" placeholder="Pin a persistent fact for this workspace…" required></textarea>
          <button type="submit" class="btn primary small">Pin</button>
        </form>
        <div id="drawer-memory-body" class="drawer-memory-list"><span style="font-size:12px;color:var(--muted)">Loading memory…</span></div>
        <div class="drawer-subpanel-head" style="margin-top:4px"><span>Available skills</span></div>
        <div id="drawer-skills-body" class="drawer-skills-chips"><span style="font-size:11px;color:var(--muted)">Loading…</span></div>`;

      panel.querySelector("#drawer-mem-refresh").onclick = () => loadMemoryAndSkills(panel);
      panel.querySelector("#drawer-memory-form").onsubmit = async ev => {
        ev.preventDefault();
        const field = panel.querySelector("#drawer-memory-input");
        const content = field.value.trim();
        if (!content) return;
        try {
          await window.api("/v1/agent/memory", {
            method: "POST",
            body: JSON.stringify({
              agent_id: "console-assistant",
              session_id: activeSession()?.id || "manual",
              content,
              tags: ["pinned", window.getConsoleContext?.().page || "console"],
            }),
          });
          field.value = "";
          window.toast?.("Pinned to workspace MEMORY.md", "success");
          await loadMemoryAndSkills(panel);
        } catch (err) {
          window.toast?.(err.message || "Failed to save memory", "error");
        }
      };
      await loadMemoryAndSkills(panel);
    }
  }

  async function loadMemoryAndSkills(panel) {
    const memRoot = panel.querySelector("#drawer-memory-body");
    const skillsRoot = panel.querySelector("#drawer-skills-body");
    try {
      const [memData, skillData] = await Promise.all([
        window.api("/v1/agent/memory?agent_id=console-assistant&limit=100", { allowAuthRedirect: false }),
        window.api("/v1/agent/skills", { allowAuthRedirect: false }),
      ]);
      const items = memData?.items || [];
      if (memRoot) {
        memRoot.innerHTML = items.length
          ? items
              .map(
                item => `
            <div class="drawer-memory-item">
              <div class="drawer-memory-item-meta">
                <time>${escapeHtml(new Date(item.created_at).toLocaleString())}</time>
                <span>${escapeHtml((item.tags || []).join(", "))}</span>
              </div>
              <div data-no-i18n>${escapeHtml(item.content)}</div>
            </div>`
              )
              .join("")
          : '<span style="font-size:12px;color:var(--muted)">No workspace memory saved yet. Conversations and pinned notes appear here automatically.</span>';
      }
      const skills = skillData?.skills || [];
      if (skillsRoot) {
        skillsRoot.innerHTML = skills.length
          ? skills
              .map(
                sk => `<span class="drawer-skill-chip" title="${escapeHtml(sk.summary)}">${escapeHtml(sk.name)}</span>`
              )
              .join("")
          : '<span style="font-size:11px;color:var(--muted)">No skills loaded</span>';
      }
    } catch (err) {
      if (memRoot) memRoot.innerHTML = `<span style="font-size:12px;color:var(--muted)">Agent memory unavailable (${escapeHtml(err.message)})</span>`;
      if (skillsRoot) skillsRoot.innerHTML = "";
    }
  }

  function buildTracePill(turn) {
    const meta = turn.meta || {};
    const skills = meta.disclosure_metrics?.loaded_skills || [];
    const tools = meta.tool_executions || [];
    const memories = meta.memory_hits || [];
    const hasAgentActivity =
      Boolean(turn.conversationRunId) || Boolean(meta.model) ||
      skills.length > 0 ||
      tools.length > 0 ||
      memories.length > 0 ||
      turn.status === "APPROVAL_REQUIRED" ||
      Boolean(turn.approvedTool) ||
      Boolean(meta.disclosure_metrics?.reduction_pct);

    if (!turn.streaming && !hasAgentActivity && !turn.error) return "";

    const states = {
      PAUSED: "Paused", PAUSING: "Pausing", CANCELLING: "Stopping", QUEUED: "Queued",
      RUNNING: "Working…", EXECUTING: "Executing", EXPIRED: "Expired", ERROR: "Failed",
      AWAITING_APPROVAL: "Approval required", APPROVAL_REQUIRED: "Approval required", REJECTED: "Rejected", DENIED: "Blocked",
      MAX_STEPS_REACHED: "Step limit reached", FAILED: "Failed", CANCELLED: "Stopped",
    };
    const status = turn.streaming ? "Working…" : states[turn.status] || "Completed";
    const warning = status !== "Completed";
    const details = [];
    if (tools.length) details.push(`${tools.length} tool${tools.length === 1 ? "" : "s"}`);
    if (memories.length) details.push(`${memories.length} memor${memories.length === 1 ? "y" : "ies"}`);

    const kind = turn.status === "APPROVAL_REQUIRED" ? "Proposed action"
      : tools.length ? "Tool calls"
      : turn.images?.length ? "Image generation"
      : turn.streaming ? "In progress" : "Model response";
    const rows = [["Run type", kind], ["Status", status]];
    if (meta.cache_bypassed) rows.push(["Response cache", "Skipped for this Agent session"]);
    const run = turn.conversationRunId || meta.run_id;
    if (run) rows.push(["Run", '<a class="panel-link" href="/pages/requests.html?tab=runs&amp;id=' +
      encodeURIComponent(run) + '">View execution timeline</a>']);
    const reduction = Number(meta.disclosure_metrics?.reduction_pct);
    if (Number.isFinite(reduction)) rows.push(["Prompt savings", `${reduction.toFixed(1)}%`]);
    if (meta.usage?.total_tokens) rows.push(["Tokens", escapeHtml(meta.usage.total_tokens)]);
    if (meta.model) {
      rows.push(["Model", `<code>${escapeHtml(meta.provider ? `${meta.provider} · ${meta.model}` : meta.model)}</code>`]);
    }
    if (meta.trace_id || turn.traceId) {
      rows.push(["Trace", `<code>${escapeHtml(meta.trace_id || turn.traceId)}</code>`]);
    }
    if (meta.lock) {
      rows.push([
        "Session lock",
        `<code>#${escapeHtml(meta.lock.sequence_no)} · ${escapeHtml(meta.lock.wait_ms)}ms (${escapeHtml(meta.lock.backend)})</code>`,
      ]);
    }
    if (skills.length) rows.push(["Disclosed skill", `<code>${escapeHtml(skills.join(", "))}</code>`]);
    if (tools.length) rows.push(["Tool steps", `<code>${escapeHtml(tools.map(t => t.tool).join(", "))}</code>`]);
    if (turn.pendingToolCall && turn.status === "APPROVAL_REQUIRED") {
      rows.push(["Pending tool", `<code>${escapeHtml(turn.pendingToolCall.tool)}</code>`]);
    }
    if (memories.length) rows.push(["Memory recalled", `${memories.length} workspace ${memories.length === 1 ? "entry" : "entries"}`]);
    if (turn.approvedTool?.approved_by) rows.push(["Approved by", escapeHtml(turn.approvedTool.approved_by)]);
    if (meta.quota) {
      rows.push(["Daily quota", `<code>${escapeHtml(meta.quota.daily_used)} / ${escapeHtml(meta.quota.daily_quota)} tokens</code>`]);
    }

    return `
      <details class="drawer-trace" data-trace="${escapeHtml(turn.id)}">
        <summary title="Run details" aria-label="Run details · ${kind} · ${status}">
          <span class="drawer-run-icon ${warning ? "pending" : ""}">${icon(warning ? "details" : "check")}</span>
          <span class="drawer-run-label">${escapeHtml(warning ? status : meta.model || "Run details")}</span>
          ${details.length ? `<span class="drawer-run-count">${details.join(" · ")}</span>` : ""}${icon("down")}
        </summary>
        <div class="drawer-trace-body">${rows.map(([k, v]) => `<div class="drawer-trace-row"><span>${escapeHtml(k)}</span><span>${v}</span></div>`).join("")}</div>
      </details>`;
  }

  function buildApprovalCard(turn) {
    if (turn.status === "APPROVAL_REQUIRED" && turn.approvalId) {
      const tc = turn.pendingToolCall || {};
      const expires = turn.expiresAt ? new Date(turn.expiresAt) : null;
      const expired = expires && expires <= new Date();
      const disabled = approving || expired ? " disabled" : "";
      const title = tc.tool === "update_route_weight" ? "Update route weight"
        : tc.tool === "flush_semantic_cache" ? "Clear workspace cache" : tc.tool || "Tool request";
      const reason = tc.reason?.includes("requires explicit human approval via")
        ? "Review this change before it runs in your workspace." : tc.reason;
      return `
        <div class="drawer-approval" role="region" aria-label="Tool approval required">
          <div class="drawer-approval-head">
            <span>${escapeHtml(title)}</span>
            <span class="drawer-approval-tag">${icon("lock")}${escapeHtml(tc.category || "write")}</span>
          </div>
          <div>${escapeHtml(reason || "Review this operation before it runs.")}</div>
          <div class="drawer-approval-args">
            <div class="drawer-trace-row"><span>Tool</span><code>${escapeHtml(tc.tool)}</code></div>
            ${Object.entries(tc.arguments || {}).map(([key, value]) => `<div class="drawer-trace-row"><span>${escapeHtml(key)}</span><code>${escapeHtml(JSON.stringify(value))}</code></div>`).join("")}
          </div>
          <div class="drawer-approval-actions">
            <button type="button" class="btn primary small" data-drawer-approve="${escapeHtml(turn.id)}"${disabled}>${icon("check")}Approve</button>
            <button type="button" class="btn small" data-drawer-reject="${escapeHtml(turn.id)}"${disabled}>Reject</button>
            ${expires ? `<div class="drawer-approval-expiry">${expired ? "Expired" : "Expires " + escapeHtml(expires.toLocaleTimeString())}</div>` : ""}
          </div>
        </div>`;
    }
    if (turn.approvedTool && !Object.keys(turn.tools || {}).length) {
      return `
        <div class="drawer-approval resolved">
          <div class="drawer-approval-head">
            <span>${turn.approvedTool.status === "error" ? "Approved operation failed" : "Approved operation completed"} · <code>${escapeHtml(turn.approvedTool.tool)}</code></span>
          </div>
        </div>`;
    }
    return "";
  }

  function visibleAnswer(turn) {
    // The gateway also returns one private URL per line for API clients.
    // Keep the original answer for conversational context and hide only duplicates.
    const images = new Set((turn.images || []).map(safeUrl).filter(Boolean));
    if (!images.size) return turn.answer || "";
    return String(turn.answer || "").split("\n").filter(line =>
      !images.has(safeUrl(line.trim())) && line.trim() !== "[已生成图片]"
    ).join("\n").trim();
  }

  function buildImagesBlock(turn) {
    return (turn.images || []).map(safeUrl).filter(Boolean).map((url, index) => {
      const asset = turn.meta?.image_assets?.find(item => item.url === url);
      const local = /^\/api\/images\/[\w-]+$/.test(url);
      const download = local ? url + "/download" : url;
      const resolution = asset?.width && asset?.height ? escapeHtml(`${asset.width} × ${asset.height}`) : "";
      const dimensions = Number.isInteger(asset?.width) && Number.isInteger(asset?.height)
        ? `width="${asset.width}" height="${asset.height}"` : "";
      return `<figure class="drawer-image-wrap">
        <button type="button" class="drawer-preview" aria-label="Preview image ${index + 1}" title="Preview image">
          <img src="${escapeHtml(url)}" alt="Generated image ${index + 1}" ${dimensions} loading="lazy">
          <span>${icon("expand")}</span>
        </button>
        <figcaption>
          <a class="drawer-msg-action" href="${escapeHtml(download)}" ${local ? "download" : 'target="_blank" rel="noopener noreferrer"'}>${icon(local ? "download" : "expand")}${local ? "Download" : "Open original"}</a>
          <button type="button" class="drawer-msg-action" data-image-link="${escapeHtml(url)}">${icon("copy")}Copy link</button>
          <small>${resolution}</small>
        </figcaption>
      </figure>`;
    }).join("");
  }

  async function copyContent(btn, value) {
    if (!value || btn.dataset.copied) return;
    try {
      await navigator.clipboard.writeText(value);
      const label = btn.innerHTML;
      btn.dataset.copied = "true";
      btn.innerHTML = icon("check") + "Copied";
      setTimeout(() => {
        delete btn.dataset.copied;
        btn.innerHTML = label;
      }, 1600);
    } catch {
      window.toast?.("Clipboard access unavailable", "error");
    }
  }

  function buildToolProgress(turn) {
    return Object.entries(turn.tools || {}).map(([id, tool]) => {
      const running = tool.status === "running";
      const rejected = tool.status === "rejected" ||
        (turn.status === "REJECTED" && tool.policy === "BLOCKED" && tool.status === "error");
      const failed = !rejected && tool.status === "error";
      const label = tool.label || tool.tool || "Tool";
      const outcome = rejected ? "Rejected" : failed ? "Failed" : tool.policy === "APPROVED" ? "Approved" : "Completed";
      const state = running ? label : `${outcome} · ${tool.tool || label}`;
      const marker = running ? "" : rejected ? "–" : failed ? "!" : "✓";
      const summary = `
        <span class="drawer-tool-icon ${running ? "running" : ""}" aria-hidden="true">${marker}</span>
        <span>${escapeHtml(state)}</span>
        ${tool.duration_ms == null ? "" : `<small>${Math.round(tool.duration_ms)} ms</small>`}`;
      return tool.summary
        ? `<details class="drawer-tool-progress" data-tool-progress="${escapeHtml(id)}"><summary>${summary}</summary><pre>${escapeHtml(tool.summary)}</pre></details>`
        : `<div class="drawer-tool-progress" role="status">${summary}</div>`;
    }).join("");
  }

  function renderMessages({ preserveScroll = false, streaming = false } = {}) {
    const container = document.getElementById("drawer-messages");
    if (!container) return;
    const session = activeSession();
    if (!session?.turns.length) {
      container.innerHTML = `
        <div class="drawer-empty">
          <div class="drawer-emblem">${icon("agent")}</div>
          <h3>${gatewayEnabled ? "What should we check?" : "How can I help?"}</h3>
          <p>${gatewayEnabled ? "I can inspect your gateway and propose changes. You approve each write." : gatewayEnabled === false ? "Chat with a model. Agent tools and workspace memory are off." : "Connecting to your workspace…"}</p>
          ${gatewayEnabled ? `<div class="drawer-starters">${suggestionList(3)}</div>` : ""}
        </div>`;
      return;
    }

    const expandedTraces = new Set([...container.querySelectorAll("[data-trace][open]")].map(el => el.dataset.trace));
    const bottomGap = container.scrollHeight - container.scrollTop - container.clientHeight;
    const expanded = new Set([...container.querySelectorAll("[data-tool-progress][open]")].map(item => item.dataset.toolProgress));
    const older = session.beforeSeq ? '<button type="button" class="btn small" id="drawer-older-messages">Load earlier messages</button>' : "";
    container.innerHTML = older + session.turns
      .map(turn => {
        const answer = visibleAnswer(turn);
        const reply = turn.status === "REJECTED"
          ? `<p class="drawer-decision">${escapeHtml(answer)}</p>`
          : answer ? renderMarkdown(answer) : "";
        const actions =
          !turn.streaming && (answer || turn.error)
            ? `<div class="drawer-msg-actions">
                ${answer ? `<button type="button" class="drawer-msg-action" data-drawer-copy="${escapeHtml(turn.id)}">${icon("copy")}Copy</button>` : ""}
                ${turn.error ? `<button type="button" class="drawer-msg-action" data-drawer-retry="${escapeHtml(turn.id)}">${icon("retry")}Retry</button>` : ""}
              </div>`
            : "";
        const body = buildToolProgress(turn) + (turn.error
          ? `<div class="drawer-error" role="alert">${escapeHtml(turn.error)}</div>${actions}`
          : `${buildTracePill(turn)}${buildApprovalCard(turn)}${buildImagesBlock(turn)}${reply}${actions}`);
        return `
          <article class="drawer-turn">
            ${turn.question ? `<div class="drawer-user-msg">${escapeHtml(turn.question)}</div>` : ""}
            <div class="drawer-assistant-msg">${body}</div>
          </article>`;
      })
      .join("");

    container.querySelectorAll("[data-drawer-approve]").forEach(btn => {
      btn.onclick = () => resolveApproval(btn.dataset.drawerApprove, "approve", btn);
    });
    container.querySelectorAll("[data-tool-progress]").forEach(item => {
      item.open = expanded.has(item.dataset.toolProgress);
    });
    container.querySelectorAll("[data-trace]").forEach(item => {
      item.open = expandedTraces.has(item.dataset.trace);
    });
    const loadOlder = container.querySelector("#drawer-older-messages");
    if (loadOlder) loadOlder.onclick = async () => {
      if (activeController || approving) return;
      loadOlder.disabled = true;
      try {
        await loadSession(session.id, { beforeSeq: session.beforeSeq });
        renderMessages({ preserveScroll: true });
      } catch (err) {
        loadOlder.disabled = false;
        window.toast?.(err.message || "Could not load earlier messages", "error");
      }
    };
    container.querySelectorAll("[data-drawer-reject]").forEach(btn => {
      btn.onclick = () => resolveApproval(btn.dataset.drawerReject, "reject", btn);
    });
    container.querySelectorAll("[data-drawer-copy]").forEach(btn => {
      btn.onclick = () => {
        const turn = activeSession()?.turns.find(x => x.id === btn.dataset.drawerCopy);
        if (turn) copyContent(btn, visibleAnswer(turn));
      };
    });
    container.querySelectorAll("[data-drawer-retry]").forEach(btn => {
      btn.onclick = () => {
        const t = activeSession().turns.find(x => x.id === btn.dataset.drawerRetry);
        if (!t) return;
        fillDraft(t.question);
      };
    });

    if (!streaming) followLatest = !preserveScroll;
    if (preserveScroll) container.scrollTop = container.scrollHeight - container.clientHeight - bottomGap;
    else if (followLatest) container.scrollTop = container.scrollHeight;
  }

  function syncComposerBusy() {
    const busy = Boolean(activeController);
    const sendBtn = document.getElementById("drawer-send-btn");
    const status = document.getElementById("drawer-footer-status");
    if (sendBtn) {
      sendBtn.disabled = !busy && (approving || Boolean(activeSession()?.hasPending));
      sendBtn.title = busy ? "Stop watching" : "Send message (Enter)";
      sendBtn.setAttribute("aria-label", busy ? "Stop watching" : "Send message");
      sendBtn.innerHTML = icon(busy ? "stop" : "send");
    }
    if (status) {
      const session = activeSession();
      status.textContent = busy ? "Streaming…" : session?.hasPending ? "Approval pending" : session?.hasSummary ? "Context summarized" : "";
    }
  }

  function buildAuthHeaders() {
    const headers = {
      Accept: "text/event-stream, application/json",
      "Content-Type": "application/json",
    };
    const token =
      localStorage.getItem("ascg_access_token") ||
      sessionStorage.getItem("ascg_access_token") ||
      "";
    if (token) headers.Authorization = `Bearer ${token}`;
    const csrf = document.cookie
      .split(";")
      .map(x => x.trim())
      .find(x => x.startsWith("ascg_csrf_token="));
    if (csrf) headers["X-CSRF-Token"] = decodeURIComponent(csrf.slice("ascg_csrf_token=".length));
    return headers;
  }

  function buildConversationMessages(session, question) {
    const history = [];
    for (const turn of session.turns.slice(-12)) {
      if (turn.streaming || turn.error) continue;
      if (turn.images && turn.images.length) {
        history.push({ role: "user", content: turn.question });
        history.push({
          role: "assistant",
          content: `[已生成图片] 原提示词：${turn.question}`,
        });
      } else if (turn.answer) {
        history.push({ role: "user", content: turn.question });
        history.push({ role: "assistant", content: turn.answer });
      }
    }
    history.push({ role: "user", content: question });
    return history;
  }

  function setApproval(turn, payload) {
    turn.status = "APPROVAL_REQUIRED";
    turn.approvalId = payload.approval_id;
    turn.runId = payload.run_id;
    turn.expiresAt = payload.expires_at;
    turn.pendingToolCall = payload.pending_tool_call;
    turn.traceId = payload.trace_id || turn.traceId;
    turn.meta = { ...turn.meta, quota: payload.quota || turn.meta?.quota };
    turn.streaming = false;
  }

  function renderFrame() {
    if (pendingRender) return;
    pendingRender = requestAnimationFrame(() => {
      pendingRender = 0;
      renderMessages({ streaming: true });
    });
  }

  async function readEvents(response, onEvent) {
    if (!response.ok) {
      const error = await response.json().catch(() => ({}));
      const detail = error.detail?.detail || error.detail || "Request failed (" + response.status + ")";
      throw Object.assign(new Error(typeof detail === "string" ? detail : JSON.stringify(detail)), { status: response.status });
    }
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    let completed = false;
    try {
      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        let boundary;
        while ((boundary = /\r?\n\r?\n/.exec(buffer))) {
          const frame = buffer.slice(0, boundary.index);
          buffer = buffer.slice(boundary.index + boundary[0].length);
          const lines = frame.split(/\r?\n/);
          const event = lines.find(line => line.startsWith("event:"))?.slice(6).trim();
          const data = lines.filter(line => line.startsWith("data:")).map(line => line.slice(5).trimStart()).join("\n");
          if (!event || !data) continue;
          const payload = JSON.parse(data);
          onEvent(event, payload);
          if (["done", "approval_required", "error"].includes(event)) completed = true;
        }
      }
      if (!completed) throw new Error("Connection interrupted. Reopen the conversation to check the run.");
    } finally {
      reader.releaseLock();
    }
  }

  function applyFrame(session, turn, event, payload) {
    if (event === "session_meta") {
      session.title = payload.title || session.title;
      session.id = payload.session_id;
      session.hasSummary = payload.summary_active;
      turn.runId = payload.run_id;
      turn.conversationRunId = payload.run_id;
      drawerState.activeSessionId = session.id;
      saveState();
    } else if (event === "trace") {
      turn.meta = { ...turn.meta, ...payload };
      turn.traceId = payload.trace_id || turn.traceId;
    } else if (event === "tool_call" || event === "tool_result") {
      const id = payload.tool_call_id;
      turn.tools[id] = {
        ...turn.tools[id], ...payload, status: event === "tool_call" ? "running" : payload.status,
      };
    } else if (event === "skill_loaded") {
      const loaded = turn.meta?.disclosure_metrics?.loaded_skills || [];
      turn.meta = { ...turn.meta, disclosure_metrics: { loaded_skills: [...loaded, payload.skill] } };
    } else if (event === "approval_required") {
      setApproval(turn, payload);
      session.hasPending = true;
      void panels.refreshCount();
    } else if (event === "delta") {
      turn.answer = payload.reset ? "" : turn.answer + String(payload.content || "");
    } else if (event === "done") {
      turn.status = payload.status || "COMPLETED";
      turn.traceId = payload.trace_id || turn.traceId;
      turn.images = payload.images || [];
      turn.answer = payload.answer ?? turn.answer;
      turn.meta = { ...turn.meta, ...payload };
      turn.approvedTool = payload.approved_tool_execution;
      turn.streaming = false;
      turn.approvalId = null;
      session.hasPending = false;
      session.hasSummary = session.hasSummary || payload.summarization_scheduled;
    } else if (event === "error") {
      turn.status = "ERROR";
      turn.error = typeof payload.detail === "string" ? payload.detail : "Gateway request failed";
      turn.streaming = false;
    }
    renderFrame();
  }

  async function resolveApproval(turnId, decision) {
    const session = activeSession();
    const turn = session?.turns.find(item => item.id === turnId);
    if (!turn?.approvalId || approving || activeController) return;
    approving = true;
    renderMessages();
    try {
      const payload = { decision, reason: decision === "reject" ? "Rejected in Console Assistant" : "Confirmed in Console Assistant" };
      if (turn.runId && gatewayEnabled) {
        const response = await fetch("/v1/agent/runs/" + encodeURIComponent(turn.runId) + "/approve", {
          method: "POST", credentials: "same-origin", headers: buildAuthHeaders(),
          body: JSON.stringify(payload),
        });
        turn.streaming = true;
        turn.error = null;
        turn.status = "STREAMING";
        await readEvents(response, (event, data) => applyFrame(session, turn, event, data));
        if (turn.error) window.toast?.(turn.error, "error");
      } else {
        const result = await window.api("/v1/agent/approve", {
          method: "POST", timeoutMs: 180000,
          body: JSON.stringify({ ...payload, approval_id: turn.approvalId }),
        });
        applyFrame(session, turn, "done", result);
      }
    } catch (err) {
      if (!gatewayEnabled) turn.status = "APPROVAL_REQUIRED";
      window.toast?.(err.message || "Approval request failed", "error");
    } finally {
      turn.streaming = false;
      if (gatewayEnabled) {
        try { await loadSession(session.id); }
        catch (err) { window.toast?.(err.message || "Could not reload conversation", "error"); }
      }
      approving = false;
      updateView();
      notifyDecision();
    }
  }

  let submitting = false;
  async function sendDrawerMessage() {
    if (activeController) {
      activeController.abort();
      return;
    }
    if (submitting || approving) return;
    const input = document.getElementById("drawer-input");
    const question = (input?.value || drawerState.draft || "").trim();
    if (!question) return;

    submitting = true;
    let turn = null;
    let session = null;
    let controller = null;
    const sendSelection = selection;
    try {
      if (gatewayEnabled === null) await refreshSessions();
      if (sendSelection !== selection) return;
      session = activeSession();
      if (session?.hasPending) {
        window.toast?.("Decide the pending operation before continuing this conversation.", "error");
        return;
      }
      if (!session) {
        session = createEmptySession(
          drawerState.preferredModel,
          gatewayEnabled ? "" : "sess_" + newLocalId(),
        );
        drawerState.sessions.unshift(session);
        drawerState.activeSessionId = session.id;
      }
      const pageContext = window.getConsoleContext?.() || {};
      const preferredModel = session.model || drawerState.preferredModel;
      const fallbackMessages = gatewayEnabled ? null : buildConversationMessages(session, question);
      turn = {
        id: "turn_" + newLocalId(), question, answer: "", images: [],
        status: "STREAMING", streaming: true, meta: {}, tools: {},
      };
      if (!session.turns.length) session.title = question.slice(0, 80);
      session.turns.push(turn);
      session.updatedAt = new Date().toISOString();
      drawerState.draft = "";
      if (input) {
        input.value = "";
        input.style.height = "auto";
      }
      controller = new AbortController();
      activeController = controller;
      updateView();
      if (gatewayEnabled) {
        const response = await fetch("/v1/agent/chat", {
          method: "POST",
          credentials: "same-origin",
          headers: buildAuthHeaders(),
          signal: controller.signal,
          body: JSON.stringify({
            agent_id: agentId, ...(session.id ? { session_id: session.id } : {}),
            model: preferredModel, message: question, stream: true, page_context: pageContext,
          }),
        });
        await readEvents(response, (event, data) => applyFrame(session, turn, event, data));
        if (turn.error && session.id) {
          // A second tab may have created an approval or deleted the session.
          try {
            await loadSession(session.id);
            if (!session.turns.some(item => item.question === question && item.error)) {
              const latest = session.turns.at(-1);
              if (latest?.question === question && !latest.status) latest.error = turn.error;
              else window.toast?.(turn.error, "error");
            }
          } catch (err) {
            if (err.status === 404) drawerState.sessions = drawerState.sessions.filter(item => item !== session);
            window.toast?.(turn.error, "error");
          }
        }
      } else {
        const legacy = await window.api("/api/playground", {
          method: "POST", signal: controller.signal, timeoutMs: 90000,
          body: JSON.stringify({ model: preferredModel, messages: fallbackMessages, user: String(window.getConsoleIdentity?.().id || "") }),
        });
        const response = legacy.response || legacy;
        const llm = response.llm || {};
        applyFrame(session, turn, "done", {
          answer: llm.answer || response.answer || "", images: llm.images || llm.raw?.images || [],
          image_assets: llm.raw?.assets || [], model: llm.model || response.model, provider: llm.provider || response.provider,
        });
      }
    } catch (err) {
      if (!turn) {
        window.toast?.(err.message || "Request failed", "error");
      } else {
        turn.status = controller?.signal.aborted ? "CANCELLED" : "ERROR";
        turn.error = controller?.signal.aborted ? "Stopped watching. Reopen this chat to check the run." : err.message;
      }
    } finally {
      if (turn) turn.streaming = false;
      if (activeController === controller) activeController = null;
      submitting = false;
      if (sendSelection === selection) updateView();
    }
  }

  async function loadDrawerModels(selectEl) {
    try {
      const data = await window.api("/api/routing/models", { allowAuthRedirect: false });
      const availableModels = (data?.models || []).filter(m => m && m.enabled !== false && m.model);
      const opts = ['<option value="auto">Auto routing</option>'].concat(
        availableModels.map(
          m =>
            `<option value="${escapeHtml(m.model)}">${escapeHtml(
              (m.provider === "qwen_image" ? "Qwen" : m.provider) + " · " + m.model
            )}</option>`
        )
      );
      selectEl.innerHTML = opts.join("");
      const curModel = activeSession()?.model || drawerState.preferredModel;
      selectEl.value = curModel;
      if (!selectEl.value) {
        selectEl.value = "auto";
      }
    } catch {}
  }

  function mountGlobalChatDrawer() {
    if (drawerMounted) {
      updateContextBadge();
      return;
    }
    drawerMounted = true;
    loadState();

    document.body.insertAdjacentHTML(
      "beforeend",
      `
      <div class="chat-drawer-backdrop" id="chat-drawer-backdrop"></div>
      <aside class="chat-drawer" id="global-chat-drawer" role="dialog" aria-label="Gateway Assistant" aria-modal="true" aria-hidden="true" inert>
        <div id="drawer-resizer" tabindex="0" role="separator" aria-orientation="vertical"
          aria-label="Assistant width" aria-controls="drawer-messages" title="Drag to resize · Double-click to reset"></div>
        <header class="drawer-header">
          <div class="drawer-emblem">${icon("agent")}</div>
          <div class="drawer-title-wrap">
            <h2 class="drawer-title" id="drawer-title">Assistant</h2>
            <span class="drawer-context-line" id="drawer-context-line">Workspace</span>
          </div>
          <div class="drawer-header-actions">
            <button type="button" class="drawer-icon-btn" id="drawer-display-btn" aria-controls="drawer-subpanel" aria-expanded="false" title="Reading preferences" aria-label="Reading preferences">Aa</button>
            <button type="button" class="drawer-icon-btn" id="drawer-sessions-btn" aria-controls="drawer-subpanel" aria-expanded="false" title="Chat history" aria-label="Chat history">${icon("history")}</button>
            <button type="button" class="drawer-icon-btn" id="drawer-new-btn" title="New conversation" aria-label="New conversation">${icon("plus")}</button>
            <button type="button" class="drawer-icon-btn" id="drawer-expand-btn" title="Expand width" aria-label="Toggle width">${icon("expand")}</button>
            <button type="button" class="drawer-icon-btn" id="drawer-close-btn" title="Close (Esc)" aria-label="Close assistant">${icon("close")}</button>
          </div>
        </header>
        <div class="assistant-tabs" id="drawer-tabs" role="group" aria-label="Assistant" hidden>
          <button type="button" id="drawer-chat-btn" data-panel="chat" aria-controls="drawer-messages">Chat</button>
          <button type="button" id="drawer-approvals-btn" data-panel="approvals" aria-controls="drawer-subpanel"><span>Pending</span><b class="pending-badge" data-pending-count hidden></b></button>
          <button type="button" id="drawer-memory-btn" data-panel="memory" aria-controls="drawer-subpanel">Notes</button>
          <button type="button" id="drawer-settings-btn" data-panel="settings" aria-controls="drawer-subpanel">Preferences</button>
        </div>
        <section class="drawer-subpanel" id="drawer-subpanel" hidden></section>
        <div class="drawer-messages" id="drawer-messages" role="log" aria-live="polite"></div>
        <form class="drawer-composer" id="drawer-composer">
          <div class="drawer-input-wrap">
            <textarea class="drawer-input" id="drawer-input" rows="1" maxlength="12000" aria-label="Message" placeholder="Ask the assistant…"></textarea>
            <div class="drawer-footer-meta">
              <label class="drawer-model-wrap" title="Choose a model">
                ${icon("route")}
                <select class="drawer-model-select" id="drawer-model-select" aria-label="Model">
                  <option value="auto">Auto routing</option>
                </select>
                ${icon("down")}
              </label>
              <button type="button" class="drawer-tools-btn" id="drawer-tools-btn" aria-controls="drawer-tool-menu" aria-expanded="false" hidden>${icon("tools")}Tools</button>
              <span id="drawer-footer-status" role="status"></span>
              <button type="submit" class="drawer-send-btn" id="drawer-send-btn" title="Send" aria-label="Send message">${icon("send")}</button>
            </div>
          </div>
          <section class="drawer-tool-menu" id="drawer-tool-menu" aria-label="Agent tools" hidden>
            <strong>Agent tools</strong>
            <p>Choose a prompt to edit before sending. <button class="panel-link" type="button" id="drawer-access">Manage access</button></p>
            ${suggestionList()}
          </section>
        </form>
        <dialog class="drawer-lightbox" aria-label="Image preview">
          <img alt="Generated image preview">
          <button type="button" aria-label="Close preview">${icon("close")}</button>
        </dialog>
      </aside>`
    );

    const drawer = document.getElementById("global-chat-drawer");
    bindResizer(drawer);
    const messages = document.getElementById("drawer-messages");
    messages.addEventListener("scroll", () => {
      followLatest = messages.scrollHeight - messages.scrollTop - messages.clientHeight < 40;
    }, { passive: true });
    // Image dimensions can arrive after a restored conversation has rendered.
    const alignLatest = () => {
      if (followLatest) messages.scrollTop = messages.scrollHeight;
    };
    messages.addEventListener("load", alignLatest, true);
    new ResizeObserver(alignLatest).observe(messages);
    const toolButton = document.getElementById("drawer-tools-btn");
    const toolMenu = document.getElementById("drawer-tool-menu");
    const preview = drawer.querySelector(".drawer-lightbox");
    const previewImage = preview.querySelector("img");
    preview.onclick = event => {
      if (event.target !== previewImage) preview.close();
    };
    preview.onclose = () => previewImage.removeAttribute("src");

    function showTools(show) {
      toolMenu.hidden = !show;
      toolButton.setAttribute("aria-expanded", String(show));
      if (show) {
        activeSubpanel = null;
        void renderSubpanel();
        (toolMenu.querySelector("button") || toolMenu.querySelector("a"))?.focus();
      }
    }

    drawer.addEventListener("click", event => {
      if (event.target.closest('a.panel-link[href^="/pages/requests.html"]') && !event.ctrlKey && !event.metaKey) {
        setDrawerOpen(false, {focusInput:false});
        return;
      }
      const suggestion = event.target.closest("[data-suggestion]");
      if (suggestion && gatewayEnabled) {
        showTools(false);
        const prompt = suggestions[suggestion.dataset.suggestion][2];
        fillDraft([drawerState.draft.trimEnd(), prompt].filter(Boolean).join("\n"));
      } else if (toolButton.contains(event.target)) {
        showTools(toolMenu.hidden);
      } else if (!toolMenu.contains(event.target)) {
        showTools(false);
      }
      const image = event.target.closest(".drawer-preview");
      if (image) {
        const target = image.querySelector("img");
        previewImage.width = target.naturalWidth || 960;
        previewImage.src = target.src;
        preview.showModal();
      }
      const copyLink = event.target.closest("[data-image-link]");
      if (copyLink) copyContent(copyLink, new URL(copyLink.dataset.imageLink, location.href).href);
    });
    drawer.addEventListener("focusin", event => {
      if (!toolMenu.hidden && !toolMenu.contains(event.target) && !toolButton.contains(event.target)) showTools(false);
    });
    drawer.addEventListener("keydown", event => {
      if (preview.open) return;
      if (event.key === "Escape" && (!toolMenu.hidden || activeSubpanel)) {
        event.stopPropagation();
        if (!toolMenu.hidden) {
          showTools(false);
          toolButton.focus();
        } else {
          document.getElementById("drawer-" + activeSubpanel + "-btn").focus();
          activeSubpanel = null;
          void renderSubpanel();
        }
      }
      if (event.key !== "Tab") return;
      const focusable = [...drawer.querySelectorAll("a[href], button, summary, textarea, input, select, [tabindex='0']")]
        .filter(el => !el.disabled && el.getClientRects().length);
      const first = focusable[0], last = focusable.at(-1);
      if (event.shiftKey && event.target === first || !event.shiftKey && event.target === last) {
        event.preventDefault();
        (event.shiftKey ? last : first).focus();
      }
    });

    const trigger = document.getElementById("open-chat-drawer");
    if (trigger) trigger.onclick = () => setDrawerOpen(!drawerState.open);
    document.getElementById("chat-drawer-backdrop").onclick = () => setDrawerOpen(false, { focusInput: false });
    document.getElementById("drawer-close-btn").onclick = () => setDrawerOpen(false, { focusInput: false });
    document.getElementById("drawer-new-btn").onclick = () => {
      startNewSession();
      document.getElementById("drawer-input")?.focus();
    };
    document.querySelectorAll("#drawer-tabs button").forEach(btn => {
      btn.onclick = () => selectPanel(btn.dataset.panel);
    });
    document.getElementById("drawer-access").onclick = () => {
      showTools(false);
      selectPanel("tools");
      document.getElementById("drawer-settings-btn").focus();
    };
    for (const name of ["display", "sessions"]) {
      document.getElementById("drawer-" + name + "-btn").onclick = () => {
        activeSubpanel = activeSubpanel === name ? null : name;
        void renderSubpanel();
      };
    }
    document.getElementById("drawer-expand-btn").onclick = () => {
      drawerState.wide = !drawerState.wide;
      saveState();
      syncDrawerOpenUi();
    };

    const modelSelect = document.getElementById("drawer-model-select");
    if (modelSelect) {
      modelSelect.onchange = () => {
        drawerState.preferredModel = modelSelect.value || "auto";
        const session = activeSession();
        if (session) session.model = drawerState.preferredModel;
        saveState();
      };
      void loadDrawerModels(modelSelect);
    }

    const input = document.getElementById("drawer-input");
    input.value = drawerState.draft;
    input.oninput = () => {
      drawerState.draft = input.value;
      input.style.height = "auto";
      input.style.height = Math.min(input.scrollHeight, 150) + "px";
      saveState();
    };
    input.onkeydown = event => {
      if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
        event.preventDefault();
        sendDrawerMessage();
      }
    };
    document.getElementById("drawer-composer").onsubmit = event => {
      event.preventDefault();
      sendDrawerMessage();
    };

    document.addEventListener("keydown", event => {
      if (preview.open) return;
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "j") {
        event.preventDefault();
        setDrawerOpen(!drawerState.open);
      } else if (event.key === "Escape" && drawerState.open) {
        setDrawerOpen(false, { focusInput: false });
      }
    });

    window.addEventListener("ascg:context-change", updateContextBadge);

    syncDrawerOpenUi();
    syncHeaderCounts();
    updateContextBadge();
    renderMessages();
    syncComposerBusy();
    refreshOnOpen();
  }

  window.mountGlobalChatDrawer = mountGlobalChatDrawer;
  window.openGlobalChatDrawer = function (options = {}) {
    if (options.context && window.setConsoleContext) {
      window.setConsoleContext(options.context);
    }
    const target = options.panel || "chat";
    selectPanel("chat");
    setDrawerOpen(true, {focusInput:target === "chat"});
    if (target !== "chat") {
      Promise.resolve(refreshing).then(() => {
        if (!gatewayEnabled || !drawerState.open) return;
        selectPanel(target, options.approval);
        document.getElementById("drawer-" + activeSubpanel + "-btn")?.focus();
      }).catch(() => {});
    }
    if (options.prefill) fillDraft(options.prefill);
  };
  window.resetGlobalChatDrawer = resetDrawer;
})();
