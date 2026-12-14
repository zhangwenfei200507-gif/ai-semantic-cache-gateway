---
name: finops-audit
summary: Audit tenant token budgets, semantic cache hit savings, model routing cost efficiency, and quota circuit-breaker alerts.
triggers:
  - finops
  - cost
  - budget
  - quota
  - token
  - 预算
  - 配额
  - 成本
tools:
  - name: metrics_query
    category: read_only
    description: Inspect gateway request, cache hit, and token efficiency metrics.
    parameters:
      type: object
      required: [metric]
      properties:
        metric:
          type: string
          description: Target FinOps or gateway metric name.
  - name: knowledge_search
    category: read_only
    description: Look up internal model pricing tables and FinOps optimization playbooks.
    parameters:
      type: object
      required: [query]
      properties:
        query:
          type: string
          description: Pricing or quota policy search query.
---
# FinOps Cost & Token Budget Audit Guide

## Audit Methodology
1. **Cache Efficiency Review**:
   - Inspect exact vs semantic cache hit ratios via `metrics_query` (`gateway_cache_hits_total`, `gateway_cache_misses_total`).
   - Flag workloads with low semantic similarity thresholds (`CACHE_THRESHOLD`) or uncacheable high-variance prompts.
2. **Model Routing Attribution**:
   - Compare traffic routed to cost-efficient models (`deepseek-chat`) vs high-reasoning models (`gpt-5-nano` / `gpt-4o-mini`).
   - Verify progressive skill disclosure is active so first-turn prompts avoid injecting full skill manuals unnecessarily.
3. **Quota Circuit-Breaker Posture**:
   - Review `daily_tokens` and `session_tokens` budgets in `config/policy.yaml`.
   - Ensure bursty webhook agents have strict per-session caps so runaway loops trip HTTP 429 before incurring unbounded provider spend.
4. **Report Format**:
   - Present current daily/session utilization, estimated monthly savings opportunities, and concrete quota adjustment recommendations.
