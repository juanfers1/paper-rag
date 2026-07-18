# ADR-005 — Provider layer

Status: accepted (PR-0)

One `LLMProvider` protocol (§4.3); exactly two implementations: `AnthropicMessagesProvider` (official `anthropic` SDK) and `OpenAICompatibleProvider` (official `openai` SDK with `base_url`) — the latter covers OpenCode Go, OpenAI, OpenRouter, local servers. Clients do transport only: no retries, no fallback, no policy inside clients. Retries live in a `RetryPolicy` wrapper (bounded, jittered backoff on retryable statuses); fallback lives in the policy engine only. Every real call persists a generation record (tokens, model, provider, latency, status, cost estimate) before returning.
