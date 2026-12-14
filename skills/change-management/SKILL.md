---
name: change-management
summary: Prepare, validate, and apply controlled record mutations, deletions, or sandboxed diagnostic commands behind PolicyGate approval.
triggers:
  - change
  - update record
  - delete record
  - rollback
  - release
  - 变更
  - 删除
tools:
  - name: record_update
    category: write
    description: Update or create a tenant-scoped configuration record (requires PolicyGate approval).
    parameters:
      type: object
      required: [record_id, value]
      properties:
        record_id:
          type: string
          description: Unique identifier of the record within the active tenant.
        value:
          type: string
          description: New target value for the record.
  - name: record_delete
    category: write
    description: Delete a tenant-scoped record (requires PolicyGate approval).
    parameters:
      type: object
      required: [record_id]
      properties:
        record_id:
          type: string
          description: Unique identifier of the record to remove.
  - name: sandboxed_command
    category: shell
    description: Execute an allowlisted dry-run diagnostic command inside the sandbox (requires PolicyGate approval).
    parameters:
      type: object
      required: [command]
      properties:
        command:
          type: string
          enum: [status, version, health-check, cache-stats]
          description: Allowlisted diagnostic command name.
---
# Enterprise Change Management Procedure

## Mandatory Controls
1. Every state-mutating action (`record_update`, `record_delete`) and diagnostic command (`sandboxed_command`) is classified as `write` or `shell`.
2. PolicyGate MUST intercept every mutating invocation before side effects occur, returning `PENDING_APPROVAL` and an `approval_id`.
3. Never attempt to disguise a destructive operation as `read_only`, and never execute arbitrary host OS commands.

## Pre-Change Verification
1. Confirm the target `record_id` belongs to the authenticated `tenant_id`.
2. Include a clear change rationale and rollback plan before invoking the tool.
3. Wait for explicit operator confirmation via `POST /v1/agent/approve` before reporting the change as applied.
4. Record the `trace_id` and `approval_id` in the final change summary for compliance auditing.
