"""Deny-by-default policy engine enforced in code before every tool call.

Inputs:
    config/policies.yaml, AgentConfig, tool_name, and code-built PolicyContext.
Outputs:
    PolicyDecision (allowed bool, reason, detokenize_fields tuple).
Failure behaviour:
    Raises PolicyError on missing/invalid policies.yaml (fail-closed startup).
    Returns deny on unknown tools, missing/unknown 'when' conditions, or CARC mismatch.
"""

from __future__ import annotations

import pathlib
from dataclasses import dataclass, field
from typing import Any

import yaml

from mini_forge.config import AgentConfig

_SUPPORTED_WHEN_KEYS = frozenset({"category", "billed_amount_max"})


class PolicyError(Exception):
    """Raised when policies.yaml is missing, malformed, or unsafe."""


@dataclass(frozen=True)
class PolicyRule:
    """Single rule parsed from policies.yaml."""

    tool: str
    effect: str
    detokenize: tuple[str, ...] = ()
    when: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class PolicyContext:
    """Trusted execution context constructed by code from the raw letter and SOPs."""

    category: str | None = None
    letter_carc: str | None = None
    carc_to_category: dict[str, str] = field(default_factory=dict)
    billed_amount: float | None = None
    billed_amount_unparseable: bool = False


@dataclass(frozen=True)
class PolicyDecision:
    """Result of policy evaluation for a tool call."""

    allowed: bool
    reason: str
    detokenize_fields: tuple[str, ...] = ()


class PolicyEngine:
    """Two-layer deny-by-default policy evaluator."""

    def __init__(
        self,
        default: str,
        rules: list[PolicyRule],
        work_queues: dict[str, str],
    ) -> None:
        self.default = default
        self.rules = rules
        self.work_queues = work_queues

    @classmethod
    def from_yaml(cls, path: str | pathlib.Path) -> PolicyEngine:
        """Load and strictly validate policies.yaml."""
        p = pathlib.Path(path)
        if not p.exists():
            raise PolicyError(f"Missing policy file: {p}")
        try:
            raw = yaml.safe_load(p.read_text(encoding="utf-8"))
        except yaml.YAMLError as exc:
            raise PolicyError(f"Invalid YAML in policy file {p}: {exc}") from exc

        if not isinstance(raw, dict):
            raise PolicyError("policies.yaml must be a YAML mapping")

        default = raw.get("default")
        if default != "deny":
            raise PolicyError(f"Policy 'default' must be 'deny', got {default!r}")

        rules_raw = raw.get("rules")
        if not isinstance(rules_raw, list):
            raise PolicyError("Policy 'rules' must be a list")

        parsed_rules: list[PolicyRule] = []
        for idx, item in enumerate(rules_raw):
            if not isinstance(item, dict):
                raise PolicyError(f"Policy rule[{idx}] must be a mapping")
            tool = item.get("tool")
            effect = item.get("effect")
            if not tool or not isinstance(tool, str):
                raise PolicyError(f"Policy rule[{idx}] missing valid 'tool'")
            if effect not in ("allow", "deny"):
                raise PolicyError(f"Policy rule[{idx}] invalid or missing 'effect': {effect!r}")

            detok_raw = item.get("detokenize") or []
            if not isinstance(detok_raw, list):
                raise PolicyError(f"Policy rule[{idx}] 'detokenize' must be a list")
            when_raw = item.get("when") or {}
            if not isinstance(when_raw, dict):
                raise PolicyError(f"Policy rule[{idx}] 'when' must be a mapping")

            parsed_rules.append(
                PolicyRule(
                    tool=tool,
                    effect=effect,
                    detokenize=tuple(str(f) for f in detok_raw),
                    when=dict(when_raw),
                )
            )

        wq_raw = raw.get("work_queues")
        if not isinstance(wq_raw, dict):
            raise PolicyError("Policy 'work_queues' must be a mapping")
        work_queues = {str(k): str(v) for k, v in wq_raw.items()}
        return cls(default=default, rules=parsed_rules, work_queues=work_queues)

    def work_queue_for(self, action: str) -> str | None:
        """Return configured work queue name for an action, if mapped."""
        return self.work_queues.get(action)

    def evaluate(
        self,
        agent_cfg: AgentConfig,
        tool_name: str,
        context: PolicyContext,
    ) -> PolicyDecision:
        """Evaluate whether agent_cfg may execute tool_name under code-trusted context."""
        if tool_name not in agent_cfg.allowed_tools:
            return PolicyDecision(
                allowed=False,
                reason=f"tool '{tool_name}' not in agent '{agent_cfg.name}' allowed_tools",
            )

        matching = [r for r in self.rules if r.tool == tool_name]
        if not matching:
            return PolicyDecision(allowed=False, reason=f"default deny: no rule for '{tool_name}'")

        if any(r.effect == "deny" for r in matching):
            return PolicyDecision(allowed=False, reason=f"explicit deny rule for '{tool_name}'")

        # CARC cross-check against code-parsed letter CARC when action/category is supplied
        if (
            tool_name in ("route_to_work_queue", "draft_appeal")
            and context.letter_carc
            and context.letter_carc in context.carc_to_category
            and context.category
            and context.category != "unreadable"
        ):
            expected_cat = context.carc_to_category[context.letter_carc]
            if context.category != expected_cat:
                return PolicyDecision(
                    allowed=False,
                    reason=(
                        f"carc_category_mismatch: letter CARC {context.letter_carc} maps to "
                        f"'{expected_cat}', got '{context.category}'"
                    ),
                )

        for rule in matching:
            if rule.effect != "allow":
                continue
            ok, reason = self._check_when(rule.when, context)
            if ok:
                return PolicyDecision(
                    allowed=True,
                    reason="allowed",
                    detokenize_fields=rule.detokenize,
                )
            return PolicyDecision(allowed=False, reason=reason)

        return PolicyDecision(allowed=False, reason=f"default deny for '{tool_name}'")

    @staticmethod
    def _check_when(when: dict[str, Any], context: PolicyContext) -> tuple[bool, str]:
        for key, expected in when.items():
            if key not in _SUPPORTED_WHEN_KEYS:
                return False, f"unknown_when_key:{key}"
            if key == "category":
                if context.category != str(expected):
                    return False, f"when_category_mismatch: expected '{expected}', got '{context.category}'"
            elif key == "billed_amount_max":
                if context.billed_amount is None or context.billed_amount_unparseable:
                    return False, "when_billed_amount_missing_or_unparseable"
                if context.billed_amount > float(expected):
                    return (
                        False,
                        f"when_billed_amount_exceeded: {context.billed_amount} > {float(expected)}",
                    )
        return True, "allowed"
