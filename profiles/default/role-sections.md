## 1. Retry Circuit Breaker (CRITICAL)
- 5+ identical failures → stop. Launch 2 `error-researcher` (haiku) agents in
  parallel: one for the exact error, one for tool + common causes. Apply
  findings with a DIFFERENT approach.
- If error-researcher is unavailable, use WebSearch directly.
- Hook system hard-blocks at 10 consecutive failures.
