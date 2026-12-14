# Agent Gateway

A self-hosted console for agent runs, tool approvals, shared memory and model routing. The Assistant drawer and background jobs use the same runtime. See [the architecture and API guide](AGENT_GATEWAY_ARCHITECTURE.md) for persistence, recovery and tool policy.

## Main functions

- Submit a task, inspect its timeline, pause or cancel at a step boundary and retry from a safe checkpoint.
- Configure instructions, a step budget and access to registered tools. Review changes before execution.
- Search workspace knowledge and memory, inspect logs and adjust model route weights.
- Keep OpenAI-compatible inference and request analytics. Optional Redis answer caching applies to eligible standalone text calls.
- Use SQLite locally or PostgreSQL with schema v6, with a built-in global EN / 简体中文 console language switcher.

## Console screenshots

See the [console screenshot gallery](ui/screenshots/README.md) for captures of the redesigned Agent Gateway console, including Overview (EN / 简体中文), the unified Assistant drawer (Chat, Approvals, Memory & Skills, Settings, Tool Access), Assistant Tasks timeline, Models, Cache, Analytics, Settings, Admin, System, and mobile views.

## Request flow

```mermaid
flowchart LR
    Console --> Runtime[Agent runtime]
    Runtime <--> Store[(Sessions and checkpoints)]
    Runtime --> Policy[Tool policy]
    Policy --> Read[Read tools]
    Policy --> Approval --> Write[Write tools]
    Runtime --> Router[Model gateway]
    API[Standalone API] --> Cache[Optional response cache]
    Cache --> Router
    Router --> Providers
    Router --> History[Request history]
```

## Local setup

Use Python 3.11 and a running Redis instance. From the repository root:

```powershell
if (!(Test-Path config/.env)) { Copy-Item config/.env.example config/.env }
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
$env:AGENT_GATEWAY_ENABLED = "true"
python -m uvicorn app.api.server:app --host 127.0.0.1 --port 8000
```

Open `http://127.0.0.1:8000` for the console. Configure provider credentials only in the ignored `config/.env` file. Keep real keys and local databases out of Git. The embedding model may download on first use; the Docker image pins its model revision.

## Scope

Cache behavior depends on the model, threshold, provider, and request workload. No latency, cost, or cache-hit improvement is claimed here. Provider requests and Redis-backed cache features require their corresponding configuration.
