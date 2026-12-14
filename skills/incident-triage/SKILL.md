---
name: incident-triage
summary: Investigate production incidents, read ticket details, correlate gateway metrics, and draft remediation notifications.
triggers:
  - incident
  - outage
  - alert
  - ticket
  - triage
  - 故障
  - 告警
tools:
  - name: ticket_read
    category: read_only
    description: Fetch structured details for an enterprise incident ticket by ticket_id.
    parameters:
      type: object
      required: [ticket_id]
      properties:
        ticket_id:
          type: string
          description: Enterprise incident identifier such as INC-1042.
  - name: metrics_query
    category: read_only
    description: Inspect gateway request volume, error counters, and cache hit telemetry.
    parameters:
      type: object
      required: [metric]
      properties:
        metric:
          type: string
          description: Prometheus metric name to inspect.
  - name: webhook_notify
    category: external
    description: Send an escalation alert to an enterprise ops webhook channel (requires PolicyGate approval).
    parameters:
      type: object
      required: [channel, message]
      properties:
        channel:
          type: string
          description: Target enterprise ops channel name.
        message:
          type: string
          description: Concise incident summary and impact statement.
---
# Incident Triage Standard Operating Procedure

## Workflow
1. Always begin with **read-only evidence gathering**:
   - Call `ticket_read` to inspect the reported incident timeline, severity, affected service, and assigned owner.
   - Call `metrics_query` on `gateway_errors_total`, `gateway_provider_errors_total`, and `gateway_cache_hits_total` to verify whether upstream LLM providers or cache layers are degraded.
2. Separate **confirmed facts** from **hypotheses**:
   - State exact error counts, time window, affected tenant/workspace, and fallback provider behavior.
   - Do not claim root cause until telemetry confirms the failure mode.
3. Escalation & External Notification:
   - Only invoke `webhook_notify` when severity is P1/P2 or the operator explicitly requests notification.
   - Because `webhook_notify` is categorized as `external`, PolicyGate will pause execution and return `PENDING_APPROVAL` until a human operator confirms via `/v1/agent/approve`.
4. Post-Triage Output Format:
   - **Incident Summary**: One-paragraph impact overview.
   - **Telemetry Evidence**: Bullet list of verified metrics and ticket status.
   - **Recommended Remediation**: Ordered list of low-risk recovery actions with rollback steps.
