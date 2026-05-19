# Changelog

All notable changes to `palveron-pydantic-ai` will be documented in this file.

This project follows [Semantic Versioning](https://semver.org/).

## [1.1.0] — 2026-05-19

### Added
- Initial public release of `palveron-pydantic-ai` on PyPI.
- `PalveronDeps` — a dataclass dependency you pass on every `Agent.run*` call.
  Inside system-prompt functions and tools you call `ctx.deps.verify_user_input(...)`,
  `ctx.deps.verify_tool_result(...)`, or `ctx.deps.verify_output(...)` to gate
  progress on Palveron governance — Pydantic AI's typed `RunContext[PalveronDeps]`
  pattern preserves IDE autocomplete end-to-end.
- `palveron_output_validator(api_key)` — drop-in `output_validators=[...]` entry
  for any Agent. Verifies structured outputs through the gateway and raises
  `PalveronGovernanceError` on a non-pass decision so Pydantic AI surfaces the
  failure to the caller.
- `register_palveron_tool(agent, api_key)` — registers Palveron as an explicit
  Pydantic AI tool so the model can call `palveron_verify(prompt=...)` during
  reasoning. The return type is the `PalveronVerifyResult` Pydantic model, so
  structured-output guarantees survive the round trip.
- `PalveronVerifyResult` — a `pydantic.BaseModel` exposing `decision`,
  `reason`, `trace_id`, `findings_count`, `allowed`, `modified_output`,
  `latency_ms`. Use as a tool return type or output type.
- MCP context forwarding: when a tool call originates from an MCP server,
  `RunContext.mcp_server` / `run_id` / `tool_name` flow onto the trace as
  `RequestContext`. The trace explorer shows the full agentic provenance.
- `PENDING_APPROVAL` and `RATE_LIMITED` decisions halt the agent the same way
  as `BLOCKED` (Sprint 87 HTTP semantics — 200/202/403/429 all surface as
  governance decisions).
- `FLAGGED` decisions log at info level so the policy hit is visible without
  halting execution.
- `GovernanceRecord` audit trail with `records`, `blocked_count`, and
  `trace_ids` accessors for programmatic post-run inspection.
- Robust output-validator argument unpacking — works with current and prior
  Pydantic AI signature shapes (`(ctx, output)`, `(output)`, `(output, ctx)`).
- Full type hints (PEP 561 compliant via `py.typed`).
