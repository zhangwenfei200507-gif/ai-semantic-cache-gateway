"use strict";

const assert = require("node:assert/strict");
const { spawn } = require("node:child_process");
const { once } = require("node:events");
const { mkdtempSync, rmSync } = require("node:fs");
const { createServer } = require("node:net");
const { tmpdir } = require("node:os");
const path = require("node:path");
const { chromium } = require("playwright");

const fixture = String.raw`
import json
import os
import time
from pathlib import Path
from types import SimpleNamespace

import uvicorn
from app.auth import database
from app.auth.dependencies import get_current_user
from app.agent_gateway import create_agent_gateway, set_agent_gateway
from app.api.server import create_app
from app.config.settings import settings
from app.routing.performance import PerformanceTracker
from app.schemas.gateway_response import GatewayResponse
from app.schemas.llm_response import LLMResponse

root = Path(os.environ["AGENT_DRAWER_TEST_STATE"])
database.DB_PATH = root / "auth.db"
settings.agent_gateway_enabled = True
settings.byok_enabled = False
settings.rate_limit_enabled = False

def response(answer="", name=None, arguments=None):
    calls = [{"id": "call_" + name, "type": "function", "function": {
        "name": name, "arguments": json.dumps(arguments or {}),
    }}] if name else []
    return GatewayResponse(LLMResponse(
        answer, "fixture-chat", provider="deepseek", tool_calls=calls, prompt_tokens=20, completion_tokens=10,
    ))

def chat(messages, **options):
    last = messages[-1]
    assert options["bypass_cache"]
    if last["content"].startswith("画一张"):
        url = "/api/images/img_fixture"
        return GatewayResponse(LLMResponse(
            url, "qwen-image-3.0", provider="qwen_image", images=[url],
            raw={"assets": [{"url": url, "width": 1280, "height": 720}]},
        ))
    if last["role"] == "user":
        if last["content"] != "Review operations":
            assert "browser-test-model" in messages[0]["content"]
        return response(name="list_model_routes")
    if last.get("tool_call_id") == "call_list_model_routes":
        return response(name="update_route_weight", arguments={
            "provider": "deepseek", "model": "fixture-chat", "weight": 0.5, "reason": "Browser verification",
        })
    assert last.get("tool_call_id") == "call_update_route_weight"
    if options.get("on_delta"):
        options["on_delta"]("Workspace route ")
        time.sleep(0.25)
        options["on_delta"]("updated.")
    return response("Workspace route updated.")

def configured():
    time.sleep(0.6)
    return [SimpleNamespace(provider="deepseek", model="fixture-chat")]

gateway = SimpleNamespace(chat=chat, model_router=SimpleNamespace(
    registry=SimpleNamespace(configured=configured), performance=PerformanceTracker(),
))
runtime = create_agent_gateway(
    gateway_provider=lambda: gateway, state_dir=root / "agent", memory_dir=root / "memory",
    prefer_redis_lock=False, postgres=False,
)
set_agent_gateway(runtime)
app = create_app()
app.dependency_overrides[get_current_user] = lambda: {
    "id": 17, "email": "drawer-fixture@example.com", "is_active": True, "is_verified": True,
    "is_admin": False, "created_at": "2026-12-12", "workspace": {"id": 27, "name": "Browser QA"},
}
uvicorn.run(app, host="127.0.0.1", port=int(os.environ["AGENT_DRAWER_TEST_PORT"]), log_level="warning")
`;

async function main() {
  const socket = createServer();
  socket.listen(0, "127.0.0.1");
  await once(socket, "listening");
  const { port } = socket.address();
  await new Promise((resolve, reject) => socket.close(error => error ? reject(error) : resolve()));
  const directory = mkdtempSync(path.join(tmpdir(), "ascg-drawer-test-"));
  const python = process.env.AGENT_TEST_PYTHON || path.resolve(process.platform === "win32" ? ".venv/Scripts/python.exe" : ".venv/bin/python");
  const server = spawn(python, ["-u", "-c", fixture], {
    env: { ...process.env, APP_ENV: "development", DATABASE_URL: "", AGENT_DRAWER_TEST_STATE: directory, AGENT_DRAWER_TEST_PORT: String(port) },
    windowsHide: true,
  });
  const closed = once(server, "close");
  let backendLog = "";
  server.stderr.on("data", data => { backendLog = (backendLog + data).slice(-4000); });
  server.stdout.resume();
  let browser;
  let page;
  const errors = [];
  const base = "http://127.0.0.1:" + port;
  try {
    const deadline = Date.now() + 45000;
    let isReady = false;
    while (Date.now() < deadline && server.exitCode === null && !isReady) {
      try {
        isReady = (await fetch(base + "/api/status", { signal: AbortSignal.timeout(500) })).ok;
      } catch {
        await new Promise(resolve => setTimeout(resolve, 300));
      }
    }
    assert.ok(isReady, "Agent test server failed to start\n" + backendLog);
    browser = await chromium.launch({ headless: true, executablePath: process.env.BROWSER_PATH, channel: process.env.BROWSER_CHANNEL || "msedge" });
    page = await browser.newPage({ viewport: { width: 1280, height: 900 } });
    page.setDefaultTimeout(15000);
    page.on("pageerror", error => errors.push(error.message));
    page.on("console", message => {
      if (message.type() === "warning" && message.text().startsWith("Global chat drawer")) {
        errors.push(message.text());
      }
    });

    // Serve real frontend assets and exercise the real Agent endpoints. The
    // surrounding dashboard and provider setup are outside this browser test.
    let cached = null;
    await page.route("**/api/**", route => {
      const routePath = new URL(route.request().url()).pathname;
      if (routePath === "/api/cache") {
        return route.fulfill({json: {
          connected: true, exact_enabled: true, semantic_enabled: true, threshold: 0.75,
          ttl_seconds: 86400, size: cached ? 1 : 0, entries: cached ? [cached] : [],
        }});
      }
      if (routePath === "/api/playground") {
        const {model, messages} = route.request().postDataJSON();
        assert.equal(model, "auto");
        assert.equal(messages.length, 1);
        const hit = cached?.question === messages[0].content;
        cached = {key:"cache-qa", question:messages[0].content, answer:"An existing response.", hit_count:hit ? 1 : 0};
        return route.fulfill({json:{response:{cache_hit:hit, cache_type:hit ? "exact" : "miss"}}});
      }
      if (routePath.startsWith("/api/images/img_fixture")) {
        return route.fulfill({ contentType: "image/svg+xml", body:
          '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 640 360"><rect width="640" height="360" fill="#fac59c"/><circle cx="420" cy="112" r="65" fill="#fff6bf"/><path fill="#bd7580" d="M0 170L150 80L360 210L570 106L640 150V360H0Z"/><path fill="#664669" d="M0 150Q190 320 640 197V360H0Z"/><path fill="#272042" d="M0 350L640 230V360H0Z"/></svg>',
        });
      }
      if (routePath === "/api/auth/me") return route.continue();
      const json = routePath === "/api/routing/models" ? { models: [{ provider: "deepseek", model: "fixture-chat" }] } : {};
      return route.fulfill({ json });
    });
    let releaseDrawer;
    const loading = new Promise(resolve => { releaseDrawer = resolve; });
    await page.route("**/js/global-chat-drawer.js*", async route => {
      await loading;
      await route.continue();
    }, {times:1});
    await page.goto(base + "/pages/requests.html", { waitUntil: "domcontentloaded" });
    await page.locator("#open-chat-drawer").click();
    releaseDrawer();
    const drawer = page.locator("#global-chat-drawer");
    const capture = async name => {
      if (process.env.DRAWER_SCREENSHOTS) {
        await drawer.screenshot({ path: path.join(process.env.DRAWER_SCREENSHOTS, name + ".png"), animations: "disabled" });
      }
    };
    await page.locator("#drawer-tools-btn").waitFor();
    await capture("welcome");
    await page.locator("#drawer-tools-btn").click();
    assert.equal(await page.locator("#drawer-tool-menu [data-suggestion]").count(), 6);
    await capture("tools");
    await page.locator("#drawer-tool-menu [data-suggestion='5']").click();
    assert.match(await page.locator("#drawer-input").inputValue(), /approval/);
    assert.equal(await page.locator(".drawer-turn").count(), 0);
    await page.locator("#drawer-new-btn").click();
    await page.waitForFunction(() => {
      const state = JSON.parse(localStorage.getItem("ascg_drawer_v3_17_27") || "{}");
      return Boolean(state.activeSessionId);
    });
    await page.evaluate(() => window.setConsoleContext({ selected_model: "browser-test-model", resource_id: "request-qa" }));
    await page.locator("#drawer-input").fill("Inspect the model route and propose a lower weight.");
    await page.locator("#drawer-send-btn").click();
    await page.getByText("Checking configured model routes", { exact: true }).waitFor();
    await page.getByRole("region", { name: "Tool approval required" }).waitFor();
    await capture("approval");

    await page.goto(base + "/pages/cache.html", { waitUntil: "domcontentloaded" });
    const approval = page.getByRole("region", { name: "Tool approval required" });
    await approval.waitFor();
    await page.getByText("Completed · list_model_routes", { exact: true }).waitFor();
    await approval.getByRole("button", { name: "Approve", exact: true }).click();
    await page.getByText("Workspace route updated.", { exact: true }).waitFor();
    await page.reload({ waitUntil: "domcontentloaded" });
    await page.getByText("Workspace route updated.", { exact: true }).waitFor();
    assert.equal(await approval.count(), 0);
    await page.locator('summary[aria-label="Run details · Tool calls · Completed"]').click();
    await page.getByText("Tool calls", {exact:true}).waitFor();
    await page.locator(".drawer-trace summary").first().click();
    await page.evaluate(() => window.applyTheme("sakura"));
    await page.locator("#drawer-input").fill("画一张日落时的山景插画，使用暖色调，并保留前景山脉的层次。");
    await page.locator("#drawer-send-btn").click();
    await page.locator(".drawer-preview img").waitFor();
    await page.locator(".drawer-preview img").evaluate(image => image.decode());
    assert.doesNotMatch(await page.locator("#drawer-messages").innerText(), /\/api\/images\//);
    const download = page.locator(".drawer-image-wrap a[download]");
    assert.equal(await download.getAttribute("href"), "/api/images/img_fixture/download");
    await page.locator("#drawer-input").focus();
    await capture("image");
    await page.locator(".drawer-preview").click();
    await page.locator(".drawer-lightbox[open]").waitFor();
    await page.keyboard.press("Escape");
    await page.locator(".drawer-lightbox").waitFor({state:"hidden"});
    assert.equal(await drawer.getAttribute("aria-hidden"), "false");
    await page.locator(".drawer-trace summary").last().click();
    await page.locator(".drawer-trace[open]").last().waitFor();
    await page.getByText("Image generation", { exact: true }).waitFor();
    const timeline = page.locator(".drawer-trace[open]").getByText("View execution timeline");
    assert.match(await timeline.getAttribute("href"), /^\/pages\/requests\.html\?tab=runs&id=run_/);
    await page.locator(".drawer-trace[open]").getByText("Skipped for this Agent session", {exact:true}).waitFor();
    await page.locator(".drawer-trace summary").last().click();
    await page.locator("#drawer-memory-btn").click();
    await page.locator("#drawer-skills-body .drawer-skill-chip").first().waitFor();
    await page.locator("#drawer-chat-btn").click();
    await page.locator("#drawer-sessions-btn").click();
    await page.locator(".drawer-session-copy").first().waitFor();
    await page.locator("#drawer-sessions-btn").click();
    const handle = page.locator("#drawer-resizer");
    const box = await handle.boundingBox();
    await page.mouse.move(box.x + 5, box.y + box.height / 2);
    await page.mouse.down();
    await page.mouse.move(box.x - 135, box.y + box.height / 2, {steps:8});
    await page.mouse.up();
    assert.equal(await handle.getAttribute("aria-valuenow"), "640");
    await handle.press("ArrowLeft");
    assert.equal(await handle.getAttribute("aria-valuenow"), "660");
    await page.locator("#drawer-display-btn").click();
    await page.locator("[data-size='18']").click();
    await capture("reading");
    await page.locator("#drawer-display-btn").click();
    await page.reload({ waitUntil: "domcontentloaded" });
    await page.locator(".drawer-preview").waitFor();
    assert.equal(await handle.getAttribute("aria-valuenow"), "660");
    assert.equal(await page.locator(".drawer-user-msg").last().evaluate(el => getComputedStyle(el).fontSize), "18px");
    await page.locator("#drawer-expand-btn").click();
    await page.locator("#global-chat-drawer.wide").waitFor();
    await capture("wide");
    await page.locator("#drawer-expand-btn").click();
    assert.equal(await handle.getAttribute("aria-valuenow"), "660");
    await page.locator("#drawer-close-btn").click();
    await drawer.waitFor({state:"hidden"});
    const cacheTest = page.locator("#cache-test button");
    await page.getByText("No cached answers yet", {exact:true}).waitFor();
    if (process.env.DRAWER_SCREENSHOTS) {
      await page.locator("#page-root").screenshot({path:path.join(process.env.DRAWER_SCREENSHOTS, "cache.png"), animations:"disabled"});
    }
    await cacheTest.click();
    await page.getByText(/Answer stored/).waitFor();
    await cacheTest.click();
    await page.getByText("Exact hit", {exact:true}).waitFor();
    assert.equal(await page.locator("#cache-table tbody tr").count(), 1);
    await page.locator("#open-chat-drawer").click();
    for (const width of [390, 320]) {
      await page.setViewportSize({ width, height: 740 });
      await page.locator("#drawer-input").focus();
      await capture("mobile-" + width);
      for (const selector of [".drawer-header", ".drawer-messages", ".drawer-footer-meta"]) {
        assert.ok(await page.locator(selector).evaluate(el => el.scrollWidth <= el.clientWidth + 1), selector);
      }
    }
    await page.evaluate(() => window.applyTheme("dark"));
    await capture("dark");
    const local = await page.evaluate(() => JSON.parse(localStorage.getItem("ascg_drawer_v3_17_27")));
    assert.deepEqual(Object.keys(local).sort(), ["activeSessionId", "draft", "open", "preferredModel", "textSize", "wide", "width"]);
    await page.route("**/v1/agent/sessions?*", route => route.fulfill({ status: 404, json: {} }));
    await page.reload({ waitUntil: "domcontentloaded" });
    await page.getByText("Model chat", { exact: true }).waitFor();
    assert.equal(await page.locator("#drawer-tools-btn").isVisible(), false);
    assert.equal(await page.locator("#drawer-memory-btn").isVisible(), false);
    await page.unroute("**/v1/agent/sessions?*");
    await page.evaluate(() => localStorage.clear());
    await page.setViewportSize({width:1360, height:900});
    await page.goto(base + "/");
    await page.locator(".ag-stats").waitFor();
    assert.equal(await page.locator("#gateway-nav [href='/pages/cache.html']").count(),0);
    assert.deepEqual(await page.locator("#gateway-nav .nav-item").allTextContents().then(texts=>texts.map(t=>t.trim())),
      ["Overview","Assistant","Requests","Models","Analytics","Settings"]);
    await page.locator(".nav-assistant").click();
    await page.locator("#drawer-settings-btn").click();
    await page.locator("textarea[name=instructions]").fill("Review model routing.");
    await page.locator("input[name=tokens]").fill("512");
    await page.locator(".assistant-access summary").first().click();
    await page.locator("input[value=knowledge_search]").uncheck();
    await page.getByRole("button",{name:"Save settings"}).click();
    await page.getByText("Settings saved",{exact:true}).waitFor();
    await page.goto(base + "/pages/tools.html");
    await page.locator("input[value=knowledge_search]").waitFor();
    assert.equal(await page.locator("input[value=knowledge_search]").isChecked(),false);
    assert.equal(await page.locator("input[name=tokens]").inputValue(),"512");
    await page.locator("#drawer-memory-btn").click();
    await page.locator("#drawer-memory-input").fill("Summarize route changes.");
    await page.locator("#drawer-memory-form button").click();
    await page.locator(".drawer-memory-item").filter({hasText:"Summarize route changes."}).waitFor();
    await page.locator("#drawer-close-btn").click();
    const other = await page.request.post(base + "/v1/agent/chat", {
      data:{message:"Review operations", stream:false}
    });
    const otherApproval = await other.json();
    assert.equal(otherApproval.status, "PENDING_APPROVAL");
    await page.locator("#gateway-nav [href='/pages/requests.html']").click();
    await page.locator("#request-table").waitFor();
    await page.locator(".activity-switch a").last().click();
    await page.getByRole("button",{name:"New run"}).click();
    await page.locator("textarea[name=message]").fill("Review operations");
    await page.getByRole("button",{name:"Start run"}).click();
    await page.waitForURL("**/requests.html?tab=runs&id=*");
    const runURL = page.url();
    await page.getByText("Review action",{exact:true}).click();
    const selectedApproval = page.locator(".assistant-review [data-decision=approve]");
    await selectedApproval.waitFor();
    assert.equal(await selectedApproval.count(), 1);
    assert.equal(await selectedApproval.getAttribute("data-id"), new URL(runURL).searchParams.get("id"));
    await capture("selected-approval");
    await selectedApproval.click();
    await page.locator('.assistant-review [data-decision=reject][data-id="' + otherApproval.run_id + '"]').click();
    await page.getByText("No pending approvals",{exact:true}).waitFor();
    await page.locator("#drawer-close-btn").click();
    await page.locator("#ag-detail").getByText("Workspace route updated.").waitFor();
    assert.equal(await page.locator("#ag-detail details").count(),2);
    await page.goto(base + "/pages/runs.html?id=" + new URL(runURL).searchParams.get("id"));
    await page.locator("#ag-detail").getByText("Workspace route updated.").waitFor();
    assert.equal(new URL(page.url()).searchParams.get("tab"), "runs");
    await page.locator("#lang-toggle").click();
    await page.locator("html[lang=zh-CN]").waitFor();
    assert.equal(await page.locator(".brand-name span").innerText(), "运维控制台");
    assert.equal(await page.locator(".brand").getAttribute("aria-label"), "Agent 网关概览");
    await page.locator("#open-chat-drawer").click();
    await page.locator("#drawer-settings-btn").click();
    await page.locator("#assistant-settings").waitFor();
    await capture("assistant-settings-zh");
    await page.locator(".assistant-access > summary").click();
    for (const width of [390,320]) {
      await page.setViewportSize({width,height:760});
      await page.locator(".assistant-access").evaluate(el => el.scrollIntoView({block:"start"}));
      await capture("assistant-tools-" + width);
      for (const selector of ["#drawer-tabs","#drawer-subpanel",".assistant-settings"]) {
        assert.ok(await page.locator(selector).evaluate(el => el.scrollWidth <= el.clientWidth + 1), selector);
      }
    }
    await page.setViewportSize({width:1360,height:900});
    await page.locator("#drawer-close-btn").click();
    await drawer.waitFor({state:"hidden"});
    await page.locator("#ag-detail").waitFor();
    if(process.env.DRAWER_SCREENSHOTS) await page.screenshot({path:path.join(process.env.DRAWER_SCREENSHOTS,"requests-zh.png")});
    await page.locator("#lang-toggle").click();
    await page.locator("html[lang=en]").waitFor();
    assert.equal(await page.locator(".brand-name span").innerText(), "Operations console");
    assert.equal(await page.locator(".brand").getAttribute("aria-label"), "Agent Gateway dashboard");
    await page.locator(".nav-assistant").click();
    await page.locator("#drawer-new-btn").click();
    await page.locator("#drawer-input").fill("Review operations");
    await page.locator("#drawer-send-btn").click();
    await page.locator("#drawer-approvals-btn .pending-badge").waitFor();
    await page.locator("[data-drawer-reject]").click();
    await page.locator("#drawer-approvals-btn .pending-badge").waitFor({state:"hidden"});
    await page.getByText("Rejected · update_route_weight", {exact:true}).waitFor();
    await page.reload();
    await page.locator("#drawer-close-btn").click();
    await page.locator("#lang-toggle").click();
    await page.locator("#open-chat-drawer").click();
    await page.getByText("已拒绝 · update_route_weight", {exact:true}).waitFor();
    await page.getByText("已拒绝此操作，工具未执行。", {exact:true}).waitFor();
    await page.locator("#drawer-close-btn").click();
    await page.locator("#lang-toggle").click();
    for(const width of [1360,390,320]){
      await page.setViewportSize({width,height:850});
      for(const [name,url,selector] of [["timeline",runURL,"#ag-detail"],["overview",base+"/",".ag-stats"]]){
        await page.goto(url);
        await page.locator(selector).waitFor();
        assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),name+" overflow at "+width);
        if(process.env.DRAWER_SCREENSHOTS) await page.screenshot({path:path.join(process.env.DRAWER_SCREENSHOTS,name+"-"+width+".png"),animations:"disabled"});
      }
    }
    assert.deepEqual(errors, []);
    process.stdout.write("PASS agent console, background runs, tool permissions, memory, cache test, drawer resizing, reading preferences, tools, SSE, recovery, approvals, images, mobile layout and fallback\n");
  } catch (error) {
    if (page) process.stderr.write("Browser URL " + page.url() + "\n" + errors.join("\n") + "\n");
    if (backendLog) process.stderr.write(backendLog + "\n");
    throw error;
  } finally {
    try {
      await browser?.close();
    } finally {
      server.kill();
      await closed;
      if (path.dirname(directory) === tmpdir() && path.basename(directory).startsWith("ascg-drawer-test-")) {
        rmSync(directory, { recursive: true, force: true });
      }
    }
  }
}

main().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
