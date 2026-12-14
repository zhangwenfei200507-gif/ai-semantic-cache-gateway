"use strict";

// Full-height views inside the console assistant. The server determines identity and workspace.
window.assistantPanels = (() => {
  const base = "/v1/agent/";
  const tasks = "/pages/requests.html?tab=runs";
  let revision = 0;
  let busy = false;

  function showCount(count) {
    revision++;
    document.querySelectorAll("[data-pending-count]").forEach(badge => {
      badge.hidden = !count;
      badge.textContent = count ? (count > 99 ? "99+" : String(count)) : "";
    });
  }

  async function refreshCount() {
    const current = ++revision;
    try {
      const {count} = await api(base + "approvals/count", {allowAuthRedirect:false});
      if (revision === current) showCount(count);
    } catch (err) {
      if (revision === current && err.status === 404) showCount(0);
    }
  }

  function watch(enabled) {
    const update = () => {
      if (enabled() && document.visibilityState === "visible") void refreshCount();
    };
    document.addEventListener("visibilitychange", update);
    window.setInterval(update, 30000);
    update();
  }

  function failure(root, err, retry) {
    root.innerHTML = `<p role="alert">${esc(err.message)}</p><button class="btn small" type="button">Retry</button>`;
    root.querySelector("button").onclick = retry;
  }

  async function inbox(root, onDecision, selected) {
    const refresh = () => inbox(root, onDecision);
    const content = document.createElement("div");
    content.innerHTML = '<p role="status">Loading…</p>';
    root.replaceChildren(content);
    try {
      const {items} = await api(base + "approvals");
      if (!content.isConnected) return;
      showCount(items.length);
      const visible = selected ? items.filter(item =>
        item.run_id === selected || item.conversation_run_id === selected) : items;
      content.innerHTML = `<div class="drawer-subpanel-head"><h3>Pending approvals</h3>
        <button class="btn small" type="button" data-refresh>Refresh</button></div>
        ${visible.map(item => `<article class="assistant-review">
          <strong data-no-i18n>${esc(item.tool_name)}</strong>
          <small>Expires ${esc(new Date(item.expires_at).toLocaleString())}</small>
          ${item.agent_id !== "console-assistant" ? `<small data-no-i18n>${esc(item.agent_id)}</small>` : ""}
          <p>${esc(item.reason.includes("requires explicit human approval via")
            ? "Review this change before it runs in your workspace." : item.reason)}</p>
          ${item.prompt_injection_detected ? '<p role="alert">Potential prompt injection detected. Verify the original request.</p>' : ""}
          <pre>${esc(JSON.stringify(item.arguments,null,2))}</pre>
          ${item.can_inspect_run ? `<a class="panel-link" href="${tasks}&id=${encodeURIComponent(item.conversation_run_id)}">Inspect run</a>` :
            item.conversation_run_id ? "<small>Run details unavailable</small>" : "<small>Standalone approval</small>"}
          <div class="assistant-actions">
            <button type="button" class="btn small" data-decision="reject" data-id="${esc(item.run_id)}">Reject</button>
            <button type="button" class="btn primary small" data-decision="approve" data-id="${esc(item.run_id)}">Approve and run</button>
          </div>
        </article>`).join("") || `<div class="assistant-empty">${uiIcon("approvals")}<strong>${selected ? "This approval is no longer pending" : "No pending approvals"}</strong><p>Write operations will appear here for review.</p></div>`}
        <div class="assistant-actions">
          ${visible.length < items.length ? '<button class="btn small" type="button" data-show-all>All pending approvals</button>' : ""}
          <a class="panel-link" href="${tasks}">View task history</a>
        </div>`;
      content.querySelector("[data-refresh]").onclick = refresh;
      content.querySelector("[data-show-all]")?.addEventListener("click", refresh);
      content.querySelectorAll("[data-decision]").forEach(button => {
        button.onclick = async () => {
          if (busy) return;
          busy = true;
          content.querySelectorAll("button").forEach(b => b.disabled = true);
          try {
            const result = await api(base + "runs/" + encodeURIComponent(button.dataset.id) + "/approve", {
              method:"POST", body:JSON.stringify({decision:button.dataset.decision}), timeoutMs:180000,
            });
            const message = {REJECTED:"Rejected", COMPLETED:"Completed", PENDING_APPROVAL:"Approval required", FAILED:"Failed"};
            toast(window.t(message[result.status] || result.status), result.status === "FAILED" ? "error" : "success");
          } catch (err) {
            toast(err.message, "error");
          } finally {
            busy = false;
            onDecision();
            if (content.isConnected) await refresh();
          }
        };
      });
    } catch (err) {
      if (content.isConnected) failure(content, err, refresh);
    }
  }

  async function settings(root, onSave, focusTools) {
    const body = document.createElement("div");
    body.innerHTML = '<p role="status">Loading…</p>';
    root.replaceChildren(body);
    try {
      const {profile, tools, limits} = await api(base + "assistant");
      if (!body.isConnected) return;
      const quota = n => n < 0 ? "∞" : n.toLocaleString();
      body.innerHTML = `<form class="assistant-settings" id="assistant-settings">
        <label><span>Assistant instructions</span>
          <textarea name="instructions" rows="3" maxlength="3000" placeholder="Summarize errors and recommend next steps.">${esc(profile.instructions)}</textarea></label>
        <div class="assistant-limits">
          <label><span>Maximum steps</span><input name="steps" required type="number" min="1" max="12" value="${profile.max_steps}"></label>
          <label><span>Output tokens per step</span><input type="number" name="tokens" min="1" max="${limits.output}" placeholder="${Math.min(1024,limits.output)}" value="${profile.max_output_tokens ?? ""}"></label>
        </div>
        <div class="assistant-quota"><span>Token budget</span><span><span>Per session</span> <b>${quota(limits.session)}</b></span>
          <span><span>Per day</span> <b>${quota(limits.daily)}</b></span></div>
        <label class="assistant-option"><input type="checkbox" name="remember" ${profile.remember?"checked":""}>
          <span>Save completed chats to shared workspace memory</span></label>
        <label class="assistant-option"><input type="checkbox" name="approve_reads" ${profile.approve_reads?"checked":""}>
          <span>Also ask before using read-only tools</span></label>
        <details class="assistant-access" ${focusTools?"open":""}>
          <summary>${uiIcon("tools")}<span>Tool access</span><b></b></summary>
          <p>Write tools always require approval. Changes apply to the next tool call, including pending approvals.</p>
          ${tools.map(tool => `<div class="assistant-tool">
            <label class="assistant-option">
              <input type="checkbox" name="tool" value="${esc(tool.name)}" ${tool.available && !profile.disabled_tools.includes(tool.name) ? "checked":""} ${tool.available?"":"disabled"}>
              <code>${esc(tool.name)}</code>
              <small>${!tool.available?"Cache off":tool.category==="read_only"?"Read only":"Approval required"}</small>
            </label>
            <p>${esc(tool.description)}</p>
            <details><summary>Parameters</summary><pre>${esc(JSON.stringify(tool.parameters,null,2))}</pre></details>
          </div>`).join("")}
        </details>
        <footer><span role="status"></span><button class="btn primary" type="submit">Save settings</button></footer>
      </form>`;
      const form = body.querySelector("form");
      const inputs = [...form.querySelectorAll('[name="tool"]')];
      const updateCount = () => {
        form.querySelector(".assistant-access b").textContent = inputs.filter(el => el.checked).length + " / " + inputs.length;
      };
      updateCount();
      form.oninput = () => {
        form.querySelector("[role=status]").textContent = "";
        updateCount();
      };
      if (focusTools) form.querySelector(".assistant-access").scrollIntoView({block:"start"});
      form.onsubmit = async event => {
        event.preventDefault();
        const fields = form.elements;
        const disabled_tools = inputs.filter(el => el.disabled ? profile.disabled_tools.includes(el.value) : !el.checked).map(el=>el.value);
        const config = {
          instructions:fields.instructions.value.trim(), max_steps:Number(fields.steps.value),
          max_output_tokens:fields.tokens.value ? Number(fields.tokens.value) : null,
          remember:fields.remember.checked, approve_reads:fields.approve_reads.checked, disabled_tools,
        };
        const submit = form.querySelector('[type="submit"]');
        if (submit.disabled) return;
        submit.disabled = true;
        const feedback = form.querySelector("[role=status]");
        try {
          await api(base + "assistant", {method:"PUT", body:JSON.stringify(config)});
          feedback.textContent = "Settings saved";
          onSave([...disabled_tools, ...inputs.filter(el => el.disabled).map(el => el.value)]);
        } catch (err) { feedback.textContent = err.message; }
        finally { submit.disabled = false; }
      };
    } catch (err) {
      if (body.isConnected) failure(body, err, () => settings(root,onSave,focusTools));
    }
  }
  return {watch, refreshCount, inbox, settings};
})();

