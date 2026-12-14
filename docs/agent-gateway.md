# Agent Gateway 会话排障

## SESSION_VERSION_CONFLICT

会话版本冲突时，先用 `GET /v1/agent/sessions/{id}/messages` 刷新消息和待审批列表。核对最后一条消息和 `trace_id`，确认请求尚未完成后再重试。遇到重复审批冲突时，检查原审批状态，避免重复执行写操作。

## APPROVAL_EXPIRED

审批已过期。重新发起请求，核对新的工具参数和作用范围后，再处理新的审批。旧的审批链接不能用于下一项操作。

## TOKEN_QUOTA_EXCEEDED

检查 `scope` 区分工作区日额度和会话额度。比较 `used_tokens`、`requested_tokens` 与 `quota_tokens`，缩短输入或降低本次生成上限。日额度按 UTC 日期计数。
