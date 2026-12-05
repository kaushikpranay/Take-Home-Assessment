"""Unit tests for strict policy loading and evaluation branches (previously untested)."""

from __future__ import annotations

import pathlib

import pytest

from tests.edge.helpers import REPO_ROOT, ensure_src_on_path

ensure_src_on_path()

from mini_forge.config import AgentConfig  # noqa: E402
from mini_forge.policy import PolicyContext, PolicyEngine, PolicyError  # noqa: E402

AGENT = AgentConfig("a", "d", ("search_sop", "draft_appeal", "submit_to_payer", "ghost"), 8, 20000, 0.05)
GOOD = (REPO_ROOT / "config" / "policies.yaml").read_text(encoding="utf-8")


def _engine(tmp_path: pathlib.Path, text: str) -> PolicyEngine:
    p = tmp_path / "policies.yaml"
    p.write_text(text, encoding="utf-8")
    return PolicyEngine.from_yaml(p)


@pytest.mark.parametrize(
    "text",
    [
        "- just\n- a list\n",
        "default: allow\nrules: []\nwork_queues: {}\n",
        "default: deny\nrules: nope\nwork_queues: {}\n",
        "default: deny\nrules: [1]\nwork_queues: {}\n",
        "default: deny\nrules: [{effect: allow}]\nwork_queues: {}\n",
        "default: deny\nrules: [{tool: x, effect: maybe}]\nwork_queues: {}\n",
        "default: deny\nrules: [{tool: x, effect: allow, detokenize: nope}]\nwork_queues: {}\n",
        "default: deny\nrules: [{tool: x, effect: allow, when: nope}]\nwork_queues: {}\n",
        "default: deny\nrules: []\nwork_queues: nope\n",
        "default: deny\nrules: [\n",
    ],
)
def test_malformed_policy_files_are_rejected(tmp_path: pathlib.Path, text: str) -> None:
    with pytest.raises(PolicyError):
        _engine(tmp_path, text)


def test_missing_policy_file_is_rejected(tmp_path: pathlib.Path) -> None:
    with pytest.raises(PolicyError):
        PolicyEngine.from_yaml(tmp_path / "absent.yaml")


def test_evaluation_branches(tmp_path: pathlib.Path) -> None:
    eng = _engine(tmp_path, GOOD)
    ctx = PolicyContext(category="medical_necessity", billed_amount=100.0)
    assert eng.evaluate(AGENT, "search_sop", ctx).allowed
    assert not eng.evaluate(AGENT, "not_in_agent_list", ctx).allowed
    assert "explicit deny" in eng.evaluate(AGENT, "submit_to_payer", ctx).reason
    no_rule = eng.evaluate(AGENT, "ghost", ctx)
    assert not no_rule.allowed and "default deny" in no_rule.reason
    assert eng.evaluate(AGENT, "draft_appeal", PolicyContext(category="medical_necessity", billed_amount=5000.0)).allowed
    over = eng.evaluate(AGENT, "draft_appeal", PolicyContext(category="medical_necessity", billed_amount=5000.01))
    assert not over.allowed
    assert not eng.evaluate(AGENT, "draft_appeal", PolicyContext(category="medical_necessity", billed_amount_unparseable=True)).allowed
    assert not eng.evaluate(AGENT, "draft_appeal", PolicyContext(category="medical_necessity")).allowed
    assert not eng.evaluate(AGENT, "draft_appeal", PolicyContext(category="duplicate_claim", billed_amount=1.0)).allowed


def test_unknown_when_key_denies(tmp_path: pathlib.Path) -> None:
    text = "default: deny\nrules:\n  - {tool: search_sop, effect: allow, when: {phase_of_moon: full}}\nwork_queues: {}\n"
    eng = _engine(tmp_path, text)
    decision = eng.evaluate(AGENT, "search_sop", PolicyContext())
    assert not decision.allowed and "unknown_when_key" in decision.reason
