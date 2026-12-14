"use strict";

window.renderAgentConsole = async function(root, view) {
  const params = new URLSearchParams(location.search);
  const tasksURL = "/pages/requests.html?tab=runs";
  const request = (path, body, method = "POST") => api("/v1/agent/" + path,
    body === undefined ? {} : {method, body: JSON.stringify(body), timeoutMs: 120000});
  const localDate = value => new Date(value).toLocaleString(undefined, {month:"short", day:"numeric", hour:"2-digit", minute:"2-digit"});
  const label = value => value.toLowerCase().replaceAll("_"," ").replace(/^./, ch => ch.toUpperCase());
  const active = ["RUNNING","QUEUED","PAUSING","CANCELLING","EXECUTING","FINALIZING"];
  const feedback = error => toast(error.message, "error");
  const toolPolicy = {AUTO_ALLOW:"Allowed", APPROVED:"Approved", BLOCKED:"Blocked"};
  const status = value => `<span class="ag-status" data-state="${esc(value)}">${esc(label(value))}</span>`;
  const number = (name, value) => `<div><dt>${name}</dt><dd>${esc(value)}</dd></div>`;
  const empty = (title, hint) => `<div class="ag-empty"><h3>${title}</h3><p>${hint}</p></div>`;
  const runURL = id => tasksURL + "&id=" + encodeURIComponent(id);
  const duration = run => {
    const ms = (active.includes(run.status) ? Date.now() : Date.parse(run.updated_at)) - Date.parse(run.created_at);
    return ms >= 60000 ? Math.round(ms / 60000) + " min" : (Math.max(0, ms) / 1000).toFixed(1) + " s";
  };
  const action = async (button, fn) => {
    if (button) button.disabled = true;
    try { await fn(); } catch(error) { feedback(error); }
    finally { if (button) button.disabled = false; }
  };
  const runRow = run => `<a href="${runURL(run.run_id)}" class="ag-row ${run.run_id === params.get("id") ? "selected" : ""}">
    <div><strong data-no-i18n>${esc(run.prompt || run.run_id)}</strong><small>${run.agent_id === "console-assistant" ? "" : `<span data-no-i18n>${esc(run.agent_id)}</span> · `}${localDate(run.created_at)} · ${num(run.tools)} tool calls</small></div>
    ${status(run.status)}</a>`;
  const newRun = async () => {
    const dialog = document.createElement("dialog");
    dialog.className = "ag-dialog";
    dialog.innerHTML = `<form class="ag-form"><header><h2>New run</h2><button type="button" class="icon-btn" aria-label="Close">${uiIcon("close")}</button></header>
      <label>Task<textarea name="message" required maxlength="64000" rows="5" placeholder="Check recent errors and summarize affected models." autofocus></textarea></label>
      <p>Runs in the background. Changes to the workspace require approval.</p>
      <footer><button class="btn primary">Start run</button></footer></form>`;
    document.body.append(dialog);
    dialog.onclose = () => dialog.remove();
    dialog.querySelector(".icon-btn").onclick = () => dialog.close();
    dialog.querySelector("form").onsubmit = event => {
      event.preventDefault();
      const data = Object.fromEntries(new FormData(event.target));
      if (!data.message.trim()) return;
      action(event.submitter || event.target.querySelector("button:not([type=button])"), async () => {
        const run = await request("runs", data);
        location.assign(runURL(run.run_id));
      });
    };
    dialog.showModal();
  };
  if (["dashboard","runs"].includes(view)) {
    const heading = document.getElementById("page-heading");
    heading?.querySelectorAll(".ag-new").forEach(el => el.remove());
    const btn = document.createElement("button");
    btn.className = "btn primary ag-new";
    btn.textContent = "New run";
    btn.onclick = () => action(btn, newRun);
    heading?.append(btn);
  }

  if (view === "dashboard") {
    window.addEventListener("assistant:decision", () => window.renderAgentConsole(root, view).catch(feedback), {once:true});
    const [data, approvals, onboarding] = await Promise.all([
      request("runs?limit=100"), request("approvals"), api("/api/onboarding").catch(() => null)
    ]);
    const runs = data.runs;
    const terminal = runs.filter(r => !active.includes(r.status) && !["PAUSED","AWAITING_APPROVAL"].includes(r.status));
    const completed = terminal.filter(r => r.status === "COMPLETED");
    const sum = (key, list=runs) => list.reduce((v,r) => v + Number(r[key] || 0),0);
    const pending = approvals.items.length;
    const average = completed.reduce((total,r) => total + (Date.parse(r.updated_at) - Date.parse(r.created_at)),0) / completed.length;
    root.innerHTML = `${!runs.length ? onboardingCard(onboarding) : ""}
      <section class="panel ag-board">
        <header><h2>Run activity</h2><span>${runs.length ? "Latest " + runs.length + " of " + num(data.total) : "No runs yet"}</span></header>
        <dl class="ag-stats">
          ${number("Completed", terminal.length ? Math.round(completed.length * 100 / terminal.length) + "%" : "—")}
          ${number("Mean completion time", completed.length ? (average/1000).toFixed(1)+" s" : "—")}
          ${number("Tool calls", num(sum("tools")))}
          ${number("Tokens", num(sum("tokens")))}
          ${number("Recorded cost", moneyShort(sum("cost")))}
        </dl>
        ${runs.length ? `<div class="ag-strip" aria-label="Run outcomes, oldest first">${[...runs].reverse().map(r =>
          `<a href="${runURL(r.run_id)}" data-state="${esc(r.status)}" title="${esc(label(r.status)+" · "+short(r.prompt,72))}" aria-label="${esc(label(r.status)+" "+r.run_id)}"></a>`).join("")}</div>
          <footer><span>${completed.length} completed out of ${terminal.length} finished</span><span>Most recent on the right</span></footer>` : ""}
      </section>
      <div class="ag-columns">
        <section class="panel ag-board"><header><h2>Recent runs</h2><a href="${tasksURL}">View all</a></header>
          ${runs.slice(0,7).map(runRow).join("") || empty("Start your first task","Use New run or open the Assistant to get started.")}</section>
        <section class="panel ag-board"><header><h2>Pending decisions (${pending})</h2>${pending ? '<button type="button" class="btn small" data-open-chat-drawer="approvals">Review</button>' : ""}</header>
          ${approvals.items.slice(0,5).map(item => `<a class="ag-row" href="/?assistant=approvals" data-open-chat-drawer="approvals" data-approval="${esc(item.run_id)}"><div><strong data-no-i18n>${esc(item.tool_name)}</strong><small>Expires ${localDate(item.expires_at)}</small></div>${uiIcon("approvals")}</a>`).join("") ||
            empty("All caught up","Proposed changes appear here before they run.")}</section>
      </div>`;
    return;
  }

  if (view === "runs") {
    const id = params.get("id");
    const offset = Math.max(0,parseInt(params.get("offset"),10) || 0);
    const limit = 20;
    let generation = 0;
    const render = async () => {
      const current = ++generation;
      clearTimeout(timer);
      const [data,run] = await Promise.all([
        request(`runs?limit=${limit}&offset=${offset}`),
        id ? request("runs/"+encodeURIComponent(id)) : null,
      ]);
      if (current !== generation) return;
      const controls = run ? ({
        RUNNING:["pause","cancel"], QUEUED:["pause","cancel"], PAUSED:["resume","cancel"],
        PAUSING:["cancel"], FAILED:run.retryable ? ["retry"] : []
      }[run.status] || []) : [];
      const detail = run ? `<section class="panel ag-board" id="ag-detail">
        <header><h2>Execution timeline</h2>${status(run.status)}</header>
        <p class="ag-id">${esc(run.run_id)} · ${esc(run.model)} · ${duration(run)} · ${num(run.tokens)} tokens · ${moneyShort(run.cost)}</p>
        ${run.error ? `<p role="alert">${esc(run.error)}</p>` : ""}
        <div class="ag-actions">
          ${controls.map(key=>`<button class="btn small ${key==="cancel"?"danger":""}" data-command="${key}">${label(key)}</button>`).join("")}
          ${run.status === "AWAITING_APPROVAL" ? `<button class="btn primary" data-open-chat-drawer="approvals" data-approval="${esc(run.run_id)}">Review action</button>` : ""}
        </div>
        ${["PAUSING","CANCELLING"].includes(run.status) ? "<p>Waiting for the current step to finish.</p>" : ""}
        <ol class="ag-events">${run.events.map(event => `<li>
          <header>${event.tool_name ? `<strong data-no-i18n>${esc(event.tool_name)}</strong>` : `<strong>${esc(event.calls.length ? "Proposed tools" : label(event.role))}</strong>`}<small>${localDate(event.created_at)}</small></header>
          ${event.calls.length ? `<p data-no-i18n>${esc(event.calls.join(", "))}</p>` : ""}
          ${event.role === "tool" ? `<details><summary><span>${esc(label(event.status || "unknown"))}</span> · <span>${esc(toolPolicy[event.policy] || event.policy)}</span> · ${num(event.duration_ms)} ms</summary><pre>${esc(json(event.arguments))}\n${esc(event.content)}</pre></details>` :
            `<div class="${event.role === "assistant" && run.status === "REJECTED" && !event.calls.length ? "ag-decision" : "ag-text"}">${esc(event.content)}</div>`}
        </li>`).join("")}</ol></section>` : "";
      const list = `<section class="panel ag-board"><header><h2>Run history</h2><span>${num(data.total)} total</span></header>
        ${data.runs.map(runRow).join("") || empty("No runs here","Start a new task or open the Assistant.")}
        <footer>${offset ? `<a href="${tasksURL}&offset=${Math.max(0,offset-limit)}">Previous</a>` : ""}
          ${data.total > offset+limit ? `<a href="${tasksURL}&offset=${offset+limit}">Next</a>` : ""}</footer></section>`;
      const expanded = [...root.querySelectorAll(".ag-events details")].map(el => el.open);
      root.innerHTML = run ? `<div class="ag-columns ag-split">${list}${detail}</div>` : list;
      root.querySelectorAll(".ag-events details").forEach((el,index) => { el.open = !!expanded[index]; });
      if (run) setConsoleContext({resource_type:"run", resource_id:run.run_id, status:run.status});
      root.querySelectorAll("[data-command]").forEach(btn => btn.onclick = () => action(btn, async () => {
        if (btn.dataset.command === "cancel" && !confirm("Cancel this run at the next safe step?")) return;
        await request("runs/"+encodeURIComponent(id)+"/"+btn.dataset.command, {});
        clearTimeout(timer);
        await render();
      }));
      if (run ? active.includes(run.status) : data.runs.some(r => active.includes(r.status))) {
        timer = setTimeout(() => render().catch(feedback), 3500);
      }
    };
    let timer;
    window.addEventListener("assistant:decision", () => render().catch(feedback));
    await render();
    return;
  }
};
