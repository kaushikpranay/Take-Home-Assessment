"""Configuration loaders for Mini-Forge agents and model pricing.

Inputs:
    YAML files under config/ (agents.yaml, pricing.yaml).
Outputs:
    Typed AgentConfig and PricingConfig objects.
Failure behaviour:
    Raises ConfigError on missing files, malformed YAML, or missing required fields.
"""

from __future__ import annotations

import pathlib
from dataclasses import dataclass
from typing import Any

import yaml


class ConfigError(Exception):
    """Raised when configuration files are missing or invalid."""


@dataclass(frozen=True)
class AgentConfig:
    """Configuration for a pre-approved agent from agents.yaml."""

    name: str
    description: str
    allowed_tools: tuple[str, ...]
    max_steps: int
    max_tokens_per_run: int
    max_cost_usd_per_run: float


@dataclass(frozen=True)
class ModelPrice:
    """Per-million token prices in USD."""

    input_per_1m_usd: float
    output_per_1m_usd: float


@dataclass(frozen=True)
class PricingConfig:
    """Pricing catalogue loaded from config/pricing.yaml."""

    default: ModelPrice
    models: dict[str, ModelPrice]

    def compute_cost(self, model: str, prompt_tokens: int, completion_tokens: int) -> float:
        """Compute USD cost for a single model call."""
        if model in self.models:
            price = self.models[model]
        elif model.startswith("mock"):
            price = self.models.get("mock", ModelPrice(0.0, 0.0))
        else:
            price = self.default
        cost = (
            (max(0, prompt_tokens) / 1_000_000.0) * price.input_per_1m_usd
            + (max(0, completion_tokens) / 1_000_000.0) * price.output_per_1m_usd
        )
        return round(cost, 8)


def _load_yaml_dict(path: pathlib.Path, label: str) -> dict[str, Any]:
    if not path.exists():
        raise ConfigError(f"Missing {label} file: {path}")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ConfigError(f"Invalid YAML in {label} ({path}): {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"{label} must be a YAML mapping: {path}")
    return data


def load_agents_config(path: pathlib.Path) -> dict[str, AgentConfig]:
    """Load pre-approved agents from agents.yaml."""
    raw = _load_yaml_dict(path, "agents.yaml")
    agents_raw = raw.get("agents")
    if not isinstance(agents_raw, dict) or not agents_raw:
        raise ConfigError("agents.yaml must contain a non-empty 'agents' mapping")

    result: dict[str, AgentConfig] = {}
    for name, cfg in agents_raw.items():
        if not isinstance(cfg, dict):
            raise ConfigError(f"Agent '{name}' config must be a mapping")
        allowed = cfg.get("allowed_tools")
        if not isinstance(allowed, list):
            raise ConfigError(f"Agent '{name}' must define 'allowed_tools' list")
        try:
            max_steps = int(cfg.get("max_steps", 8))
            max_tokens = int(cfg.get("max_tokens_per_run", 20000))
            max_cost = float(cfg.get("max_cost_usd_per_run", 0.05))
        except (TypeError, ValueError) as exc:
            raise ConfigError(f"Invalid numeric limits for agent '{name}': {exc}") from exc

        result[str(name)] = AgentConfig(
            name=str(name),
            description=str(cfg.get("description", "")),
            allowed_tools=tuple(str(t) for t in allowed),
            max_steps=max_steps,
            max_tokens_per_run=max_tokens,
            max_cost_usd_per_run=max_cost,
        )
    return result


def load_pricing_config(path: pathlib.Path) -> PricingConfig:
    """Load token pricing from pricing.yaml (falling back to zero mock pricing if absent)."""
    if not path.exists():
        zero = ModelPrice(0.0, 0.0)
        # Conservative non-zero default so a missing file can never make live calls look free.
        return PricingConfig(default=ModelPrice(3.0, 15.0), models={"mock": zero})

    raw = _load_yaml_dict(path, "pricing.yaml")
    def_raw = raw.get("default", {})
    default_price = ModelPrice(
        input_per_1m_usd=float(def_raw.get("input_per_1m_usd", 0.0)),
        output_per_1m_usd=float(def_raw.get("output_per_1m_usd", 0.0)),
    )
    models: dict[str, ModelPrice] = {}
    for model_name, m_raw in (raw.get("models") or {}).items():
        if isinstance(m_raw, dict):
            models[str(model_name)] = ModelPrice(
                input_per_1m_usd=float(m_raw.get("input_per_1m_usd", default_price.input_per_1m_usd)),
                output_per_1m_usd=float(m_raw.get("output_per_1m_usd", default_price.output_per_1m_usd)),
            )
    return PricingConfig(default=default_price, models=models)
