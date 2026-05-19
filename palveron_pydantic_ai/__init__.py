"""
palveron-pydantic-ai — PALVERON Governance Adapter for Pydantic AI
==================================================================

Type-safe agent governance for `pydantic-ai`. Every prompt the agent sees and
every structured output it produces is verified against your PALVERON
policies — without giving up Pydantic AI's type guarantees.

Three integration patterns:

1. **Governance dependency** (recommended) — declare Palveron as a dependency
   on your Agent and call it from system prompt / tool functions::

       from pydantic_ai import Agent, RunContext
       from palveron_pydantic_ai import PalveronDeps

       deps = PalveronDeps(api_key="pv_live_xxx")
       agent = Agent("openai:gpt-4o", deps_type=PalveronDeps)

       @agent.system_prompt
       async def system_prompt(ctx: RunContext[PalveronDeps]) -> str:
           ctx.deps.verify_user_input(ctx.prompt)  # raises on BLOCKED
           return "You are a helpful assistant."

       result = agent.run_sync("Transfer $50,000", deps=deps)

2. **Output validator** — wrap any structured output through Palveron before
   the type-checked value is returned to your caller::

       agent = Agent(
           "openai:gpt-4o",
           output_type=CustomerReply,
           output_validators=[palveron_output_validator(api_key="pv_live_xxx")],
       )

3. **Governance tool** — register Palveron as a Pydantic AI tool the model
   can call explicitly during reasoning. The return type is a Pydantic
   `BaseModel` so structured-output guarantees are preserved end-to-end::

       agent = Agent(...)
       register_palveron_tool(agent, api_key="pv_live_xxx")

The adapter forwards MCP server context (Pydantic AI's native MCP integration)
into the Palveron trace via ``RequestContext`` so the trace explorer shows the
full agentic provenance.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Generic, Optional, TypeVar

from palveron import (
    Palveron,
    PalveronError,
    RequestContext,
    VerifyRequest,
    VerifyResponse,
)

try:
    from pydantic import BaseModel
except ImportError as _e:  # pragma: no cover
    raise ImportError(
        "palveron-pydantic-ai requires pydantic>=2 (already a transitive "
        "dependency of pydantic-ai)."
    ) from _e

__version__ = "1.1.0"
__all__ = [
    "PalveronDeps",
    "PalveronGovernanceError",
    "PalveronVerifyResult",
    "GovernanceRecord",
    "palveron_output_validator",
    "register_palveron_tool",
]

logger = logging.getLogger("palveron_pydantic_ai")


# ── Errors ───────────────────────────────────────────────────


class PalveronGovernanceError(Exception):
    """Raised when PALVERON blocks input, output, or a tool result."""

    def __init__(self, message: str, decision: str, trace_id: str, reason: str):
        super().__init__(message)
        self.decision = decision
        self.trace_id = trace_id
        self.reason = reason


# ── Typed Verify Result (Pydantic Model) ─────────────────────


class PalveronVerifyResult(BaseModel):
    """Type-safe Palveron verify result the agent can reason about.

    Because it's a `pydantic.BaseModel`, you can declare this as an
    `output_type` or use it as a tool return type and keep Pydantic AI's
    structured-output guarantees end-to-end.
    """

    decision: str
    reason: str
    trace_id: str
    findings_count: int
    allowed: bool
    modified_output: Optional[str] = None
    latency_ms: float = 0.0


# ── Governance Record ────────────────────────────────────────


@dataclass(frozen=True)
class GovernanceRecord:
    """One governance check, captured for audit access."""

    event: str  # "input", "output", "tool", "system_prompt"
    surface: str  # what was checked (model name, output type, tool name)
    decision: str
    reason: str
    trace_id: str
    findings_count: int
    latency_ms: float
    blocked: bool
    modified: bool


# ── Dependency Object ────────────────────────────────────────


@dataclass
class PalveronDeps:
    """Dependency injection container for Pydantic AI agents.

    Pass it as ``deps`` on every ``Agent.run*`` call. Inside system-prompt
    functions and tools you call ``ctx.deps.verify_user_input(...)`` to gate
    progress on Palveron governance.

    Args:
        api_key: PALVERON project or agent API key.
        base_url: Gateway URL (default: https://gateway.palveron.com).
        fail_open: Allow calls when gateway is unreachable (default: False).
        metadata: Extra metadata attached to every governance trace.
    """

    api_key: str
    base_url: str = "https://gateway.palveron.com"
    fail_open: bool = False
    metadata: Optional[dict[str, Any]] = None

    _client: Palveron = field(init=False, repr=False)
    _records: list[GovernanceRecord] = field(default_factory=list, init=False, repr=False)

    def __post_init__(self) -> None:
        self._client = Palveron(api_key=self.api_key, base_url=self.base_url)

    # ── Public API ────────────────────────────────────────

    def verify_user_input(
        self,
        prompt: str,
        *,
        ctx: Optional[Any] = None,
        extra_metadata: Optional[dict[str, Any]] = None,
    ) -> PalveronVerifyResult:
        """Verify a user prompt; raises ``PalveronGovernanceError`` on a non-pass decision."""
        return self._verify_or_raise(
            text=prompt,
            event="input",
            surface="user_prompt",
            ctx=ctx,
            extra_metadata=extra_metadata,
        )

    def verify_tool_result(
        self,
        tool_name: str,
        result: Any,
        *,
        ctx: Optional[Any] = None,
    ) -> PalveronVerifyResult:
        """Verify a tool result before it re-enters the model context."""
        text = _coerce_to_text(result)
        return self._verify_or_raise(
            text=f"[ToolResult: {tool_name}] {text}",
            event="tool",
            surface=tool_name,
            ctx=ctx,
            extra_metadata={"tool": tool_name},
        )

    def verify_output(
        self,
        output: Any,
        *,
        ctx: Optional[Any] = None,
    ) -> PalveronVerifyResult:
        """Verify the agent's final structured output."""
        text = _coerce_to_text(output)
        return self._verify_or_raise(
            text=text,
            event="output",
            surface=type(output).__name__,
            ctx=ctx,
        )

    # ── Records Access ────────────────────────────────────

    @property
    def records(self) -> list[GovernanceRecord]:
        return list(self._records)

    @property
    def blocked_count(self) -> int:
        return sum(1 for r in self._records if r.blocked)

    @property
    def trace_ids(self) -> list[str]:
        return [r.trace_id for r in self._records if r.trace_id]

    def clear_records(self) -> None:
        self._records.clear()

    # ── Internal ──────────────────────────────────────────

    def _verify_or_raise(
        self,
        *,
        text: str,
        event: str,
        surface: str,
        ctx: Optional[Any] = None,
        extra_metadata: Optional[dict[str, Any]] = None,
    ) -> PalveronVerifyResult:
        merged_metadata = {
            **(self.metadata or {}),
            "source": "pydantic-ai",
            "surface": surface,
            **(extra_metadata or {}),
        }
        context = _request_context_from_pydantic_ctx(ctx)

        try:
            result = self._client.verify(
                VerifyRequest(prompt=text, metadata=merged_metadata, context=context)
            )
        except PalveronError as e:
            if self.fail_open:
                logger.warning("⚠️ PALVERON gateway error, fail-open: %s", e)
                return PalveronVerifyResult(
                    decision="ERROR", reason=str(e), trace_id="",
                    findings_count=0, allowed=True,
                )
            raise PalveronGovernanceError(
                f"Gateway error (fail-closed): {e}",
                decision="ERROR", trace_id="", reason=str(e),
            )
        except Exception as e:
            if self.fail_open:
                logger.warning("⚠️ Unexpected error in PALVERON check, fail-open: %s", e)
                return PalveronVerifyResult(
                    decision="ERROR", reason=str(e), trace_id="",
                    findings_count=0, allowed=True,
                )
            raise

        self._record(event, surface, result)

        decision_value = result.decision.value
        non_pass = {"BLOCKED": "🚫", "PENDING_APPROVAL": "⏳", "RATE_LIMITED": "🚦"}
        if decision_value in non_pass:
            logger.warning(
                "%s PALVERON %s [%s/%s] — %s (trace: %s)",
                non_pass[decision_value], decision_value, event, surface,
                result.reason, result.trace_id,
            )
            raise PalveronGovernanceError(
                f"PALVERON {decision_value}: {result.reason}",
                decision=decision_value,
                trace_id=result.trace_id,
                reason=result.reason,
            )
        if decision_value == "MODIFIED":
            logger.info(
                "✏️ PALVERON MODIFIED [%s/%s] — PII redacted (trace: %s)",
                event, surface, result.trace_id,
            )
        elif decision_value == "FLAGGED":
            logger.info(
                "🚩 PALVERON FLAGGED [%s/%s] — %s (trace: %s)",
                event, surface, result.reason, result.trace_id,
            )

        return _to_pydantic_result(result)

    def _record(self, event: str, surface: str, response: VerifyResponse) -> None:
        decision_value = response.decision.value
        self._records.append(
            GovernanceRecord(
                event=event,
                surface=surface,
                decision=decision_value,
                reason=response.reason,
                trace_id=response.trace_id,
                findings_count=len(response.findings),
                latency_ms=response.latency_ms,
                blocked=response.is_blocked,
                modified=decision_value == "MODIFIED",
            )
        )


# ── Output Validator Factory ─────────────────────────────────

T = TypeVar("T")


def palveron_output_validator(
    api_key: str,
    *,
    base_url: str = "https://gateway.palveron.com",
    fail_open: bool = False,
    metadata: Optional[dict[str, Any]] = None,
) -> Callable[..., Awaitable[Any]]:
    """Create a Pydantic AI output validator backed by PALVERON.

    Attach to an Agent via ``output_validators=[...]``. The validator runs the
    structured output through the gateway and raises
    ``PalveronGovernanceError`` on a non-pass decision so Pydantic AI surfaces
    the failure to the caller.

    Example::

        agent = Agent(
            "openai:gpt-4o",
            output_type=CustomerReply,
            output_validators=[palveron_output_validator(api_key="pv_live_xxx")],
        )
    """
    client = Palveron(api_key=api_key, base_url=base_url)
    base_meta = {**(metadata or {}), "source": "pydantic-ai", "event": "output_validator"}

    async def _validate(*args: Any, **kwargs: Any) -> Any:
        # Pydantic AI's output_validator signature evolved across versions
        # (`(ctx, output)` vs `(output)` vs `(output, ctx)`). Be robust.
        output, ctx = _unpack_validator_args(args, kwargs)
        text = _coerce_to_text(output)
        if not text:
            return output

        context = _request_context_from_pydantic_ctx(ctx)
        try:
            result = client.verify(
                VerifyRequest(prompt=text, metadata=base_meta, context=context)
            )
        except Exception as e:
            if fail_open:
                logger.warning("⚠️ PALVERON output validator error, fail-open: %s", e)
                return output
            raise PalveronGovernanceError(
                f"Gateway error (fail-closed): {e}",
                decision="ERROR", trace_id="", reason=str(e),
            )

        decision_value = result.decision.value
        non_pass = ("BLOCKED", "PENDING_APPROVAL", "RATE_LIMITED")
        if decision_value in non_pass:
            raise PalveronGovernanceError(
                f"PALVERON {decision_value}: {result.reason}",
                decision=decision_value,
                trace_id=result.trace_id,
                reason=result.reason,
            )
        if decision_value == "MODIFIED" and isinstance(output, str):
            # For string outputs we can return the sanitized string. For
            # structured outputs we leave the original intact (the caller
            # opted into structured types, mutating the schema would break it).
            return result.output
        return output

    _validate.__name__ = "palveron_output_validator"
    return _validate


# ── Tool Registration ────────────────────────────────────────


def register_palveron_tool(
    agent: Any,
    api_key: str,
    *,
    base_url: str = "https://gateway.palveron.com",
    name: str = "palveron_verify",
    metadata: Optional[dict[str, Any]] = None,
) -> None:
    """Register Palveron as an explicit Pydantic AI tool on ``agent``.

    The model can then call ``palveron_verify(prompt=...)`` during reasoning
    and reason about the typed `PalveronVerifyResult` it returns.

    Example::

        from pydantic_ai import Agent
        from palveron_pydantic_ai import register_palveron_tool

        agent = Agent("openai:gpt-4o")
        register_palveron_tool(agent, api_key="pv_live_xxx")
    """
    client = Palveron(api_key=api_key, base_url=base_url)
    base_meta = {**(metadata or {}), "source": "pydantic-ai", "event": "agent_tool"}

    async def palveron_verify(prompt: str) -> PalveronVerifyResult:
        """Verify a prompt against PALVERON governance policies."""
        result = client.verify(VerifyRequest(prompt=prompt, metadata=base_meta))
        return _to_pydantic_result(result)

    palveron_verify.__name__ = name

    # Pydantic AI exposes either `.tool_plain` (decorator) or `.tool` for
    # context-aware tools. Support both.
    tool_plain = getattr(agent, "tool_plain", None)
    if callable(tool_plain):
        tool_plain(palveron_verify)
        return
    tool = getattr(agent, "tool", None)
    if callable(tool):
        tool(palveron_verify)
        return
    raise RuntimeError(
        "agent does not expose .tool_plain() or .tool() — is this a pydantic-ai Agent?"
    )


# ── Helpers ──────────────────────────────────────────────────


def _coerce_to_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, BaseModel):
        try:
            return value.model_dump_json()
        except Exception:
            return str(value)
    if isinstance(value, (dict, list, tuple)):
        try:
            import json
            return json.dumps(value, default=str)
        except Exception:
            return str(value)
    return str(value)


def _to_pydantic_result(response: VerifyResponse) -> PalveronVerifyResult:
    decision = response.decision.value
    return PalveronVerifyResult(
        decision=decision,
        reason=response.reason,
        trace_id=response.trace_id,
        findings_count=len(response.findings),
        allowed=response.is_allowed,
        modified_output=response.output if decision == "MODIFIED" else None,
        latency_ms=response.latency_ms,
    )


def _unpack_validator_args(
    args: tuple[Any, ...], kwargs: dict[str, Any]
) -> tuple[Any, Optional[Any]]:
    """Pydantic AI's output-validator signature has shifted; normalise it.

    Returns (output, ctx-or-None).
    """
    if "output" in kwargs:
        return kwargs["output"], kwargs.get("ctx") or kwargs.get("context")
    if not args:
        return None, None
    if len(args) == 1:
        return args[0], None
    first, second = args[0], args[1]
    # If the first arg has `.deps` or `.usage`, it's the RunContext.
    if hasattr(first, "deps") or hasattr(first, "usage"):
        return second, first
    return first, second


def _request_context_from_pydantic_ctx(ctx: Any) -> Optional[RequestContext]:
    """Pull MCP / session / depth fields off a Pydantic AI RunContext."""
    if ctx is None:
        return None
    mcp_server = getattr(ctx, "mcp_server", None)
    if mcp_server is None:
        deps = getattr(ctx, "deps", None)
        mcp_server = getattr(deps, "mcp_server", None) if deps is not None else None
    session_id = (
        getattr(ctx, "session_id", None)
        or getattr(ctx, "run_id", None)
        or getattr(ctx, "request_id", None)
    )
    chain_depth = getattr(ctx, "tool_call_id", None)
    return RequestContext(
        mcp_server=mcp_server if isinstance(mcp_server, str) else None,
        tool_name=getattr(ctx, "tool_name", None) if isinstance(getattr(ctx, "tool_name", None), str) else None,
        chain_depth=None,
        source_system="pydantic-ai",
        session_id=session_id if isinstance(session_id, str) else None,
    )
