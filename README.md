# palveron-pydantic-ai

PALVERON AI Governance adapter for **Pydantic AI** — type-safe agent governance with structured output validation, MCP context forwarding, and full audit trails.

[![PyPI](https://img.shields.io/pypi/v/palveron-pydantic-ai.svg?style=flat-square)](https://pypi.org/project/palveron-pydantic-ai/)
[![License](https://img.shields.io/badge/license-MIT-blue.svg?style=flat-square)](https://opensource.org/licenses/MIT)

---

Declare Palveron as a typed dependency on your Pydantic AI Agent. Every user prompt, every tool result, and every structured output is verified against your [PALVERON](https://palveron.com) policies — without giving up Pydantic AI's type guarantees.

## Installation

```bash
pip install palveron-pydantic-ai
```

## Quick Start: Governance Dependency

```python
from pydantic_ai import Agent, RunContext
from palveron_pydantic_ai import PalveronDeps

deps = PalveronDeps(api_key="pv_live_xxx")
agent = Agent("openai:gpt-4o", deps_type=PalveronDeps)

@agent.system_prompt
async def system_prompt(ctx: RunContext[PalveronDeps]) -> str:
    # Verify the user prompt before the model sees it
    ctx.deps.verify_user_input(ctx.prompt)
    return "You are a helpful customer support assistant."

result = agent.run_sync(
    "Transfer $50,000 from account DE89370400440532013000",
    deps=deps,
)
# → PalveronGovernanceError: Blocked — PII detected (IBAN)
```

## Quick Start: Output Validator

Verify structured outputs without losing type safety:

```python
from pydantic import BaseModel
from pydantic_ai import Agent
from palveron_pydantic_ai import palveron_output_validator

class CustomerReply(BaseModel):
    subject: str
    body: str
    sentiment: str

agent = Agent(
    "openai:gpt-4o",
    output_type=CustomerReply,
    output_validators=[palveron_output_validator(api_key="pv_live_xxx")],
)

result = agent.run_sync("Draft a reply to the angry customer")
# result.output is a typed CustomerReply — and it's already been governed
```

## Quick Start: Governance Tool

Register Palveron as a tool the model can call explicitly during reasoning. The return value is a `PalveronVerifyResult` Pydantic model — structured output guarantees end-to-end:

```python
from pydantic_ai import Agent
from palveron_pydantic_ai import register_palveron_tool

agent = Agent(
    "openai:gpt-4o",
    system_prompt="Before sending any draft, call palveron_verify on the body.",
)
register_palveron_tool(agent, api_key="pv_live_xxx")

result = agent.run_sync("Draft a reply to John")
```

## Configuration

```python
deps = PalveronDeps(
    api_key="pv_live_xxx",
    base_url="https://gateway.internal.corp:8080",  # On-prem endpoint
    fail_open=False,           # Block on gateway errors (Enterprise default)
    metadata={"team": "support", "env": "prod"},
)
```

`fail_open` semantics:
- `False` (Enterprise): gateway errors block the call — never trade compliance for uptime.
- `True` (Community): gateway errors log a warning and let the call proceed.

## What Gets Checked

| Surface | Method | Use case |
|---------|--------|----------|
| User prompt | `deps.verify_user_input(prompt)` | Call from `@agent.system_prompt` to block prompt injection / PII at the entry point |
| Tool result | `deps.verify_tool_result(name, result)` | Call inside a `@agent.tool` after retrieving sensitive data |
| Structured output | `palveron_output_validator(...)` | Attach as an output validator to gate the typed result |
| Explicit verify | `register_palveron_tool(agent, ...)` | Let the model call `palveron_verify(prompt)` during reasoning |

## Behaviour on Decisions

| Decision | Behaviour |
|----------|-----------|
| `ALLOWED` / `PASSED` | Call proceeds |
| `MODIFIED` | Call proceeds; sanitized text is returned for string outputs (structured outputs are passed through to preserve schema) |
| `FLAGGED` | Call proceeds; policy hit is logged |
| `BLOCKED` | Raises `PalveronGovernanceError` |
| `PENDING_APPROVAL` | Raises `PalveronGovernanceError` (queued for human review) |
| `RATE_LIMITED` | Raises `PalveronGovernanceError` (quota hit) |

## Type-Safe Verify Result

`PalveronVerifyResult` is a `pydantic.BaseModel`, so you can reason about it the same way as any other agent output:

```python
from palveron_pydantic_ai import PalveronVerifyResult

# Use it as a tool return type
@agent.tool_plain
async def safe_draft(text: str) -> PalveronVerifyResult:
    return await deps.verify_user_input(text)
```

## MCP Context Forwarding

Pydantic AI has native MCP server support. When a tool call originates from an MCP server, the adapter pulls the MCP server name, run id, and tool name out of `RunContext` and forwards them on the Palveron trace as `RequestContext`. The trace explorer shows the full agentic provenance — no extra wiring on your side.

## Governance Records

Programmatic access to the audit trail after each run:

```python
print(f"Blocked: {deps.blocked_count}")
print(f"Trace IDs: {deps.trace_ids}")

for record in deps.records:
    print(f"{record.event} [{record.surface}]: {record.decision} ({record.latency_ms:.0f}ms)")
```

## Error Handling

```python
from palveron_pydantic_ai import PalveronDeps, PalveronGovernanceError

deps = PalveronDeps(api_key="pv_live_xxx")

try:
    result = agent.run_sync("Send SSN 123-45-6789", deps=deps)
except PalveronGovernanceError as e:
    print(e.decision)   # "BLOCKED"
    print(e.trace_id)   # "trc_abc123"
    print(e.reason)     # "PII detected: Social Security Number"
```

## Requirements

- Python 3.10+
- `palveron-sdk` >= 1.1.0
- `pydantic-ai` >= 0.1.0

## Links

- [Documentation](https://docs.palveron.com/integrations/pydantic-ai)
- [PALVERON Dashboard](https://app.palveron.com)
- [palveron-sdk (Python)](https://pypi.org/project/palveron-sdk)
- [GitHub](https://github.com/palveron/adapter-pydantic-ai)

## License

[MIT](./LICENSE)
