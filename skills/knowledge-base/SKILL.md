---
name: knowledge-base
summary: Search internal engineering runbooks, gateway architecture docs, and onboarding procedures using read-only lookup.
triggers:
  - docs
  - runbook
  - architecture
  - knowledge
  - faq
  - 文档
  - 知识库
tools:
  - name: knowledge_search
    category: read_only
    description: Query internal runbooks, API contracts, and operational documentation.
    parameters:
      type: object
      required: [query]
      properties:
        query:
          type: string
          description: Search keywords for internal documentation.
---
# Internal Knowledge Base Lookup Procedure

## Guidelines
1. Formulate focused, keyword-rich queries for `knowledge_search` rather than copying entire conversation logs.
2. Prioritize authoritative architecture references:
   - OpenAI-compatible `/v1/chat/completions` gateway contract
   - Redis exact & HNSW semantic cache isolation rules (`workspace_id`, `cache_scope`)
   - BYOK encrypted provider credentials and workspace isolation
   - Agent Gateway feature flag (`AGENT_GATEWAY_ENABLED`) and `/v1/agent/*` endpoints
3. Cite the matched runbook section titles and note clearly when documentation does not cover an operational edge case.
4. Never fabricate API keys, internal hostnames, or undocumented environment variables.
