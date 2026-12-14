---
name: data-governance
summary: Verify tenant data isolation, audit readable memory ledgers, inspect compliance traces, and flag policy violations.
triggers:
  - governance
  - compliance
  - privacy
  - tenant
  - audit
  - 合规
  - 审计
  - 隔离
tools:
  - name: knowledge_search
    category: read_only
    description: Retrieve data governance standards, retention policies, and tenant isolation checklists.
    parameters:
      type: object
      required: [query]
      properties:
        query:
          type: string
          description: Compliance or governance topic to query.
  - name: ticket_read
    category: read_only
    description: Inspect a compliance review or security audit ticket.
    parameters:
      type: object
      required: [ticket_id]
      properties:
        ticket_id:
          type: string
          description: Compliance ticket identifier.
---
# Data Governance & Compliance Verification Playbook

## Mandatory Checks
1. **Multi-Tenant Isolation**:
   - Confirm every agent session lock uses the composite key `tenantId:agentId:sessionId`.
   - Confirm readable memory files are stored strictly under `data/agent_memory/<tenant_id>/<agent_id>/MEMORY.md` with no cross-tenant reads.
   - Confirm pending approval records and trace queries filter strictly by the authenticated `tenant_id`.
2. **Auditability & Traceability**:
   - Every agent loop turn, memory recall, skill disclosure, PolicyGate decision, approval grant/reject, and FinOps circuit-breaker trip MUST carry a unified `trace_id`.
   - Verify no raw API keys, passwords, or session tokens appear in audit logs or memory files.
3. **Compliance Deliverable**:
   - Produce a structured pass/fail compliance checklist referencing concrete `trace_id` values and remediation owners for any gap found.
