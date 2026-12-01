"""E17: Policy robustness — invalid, incomplete, or missing policies.yaml fails closed."""

from __future__ import annotations

import pathlib
import shutil

import yaml

from tests.edge.helpers import (
    REPO_ROOT,
    ensure_src_on_path,
    read_jsonl,
    run_cli,
    setup_workspace_copy,
)


def test_E17_policy_robustness(tmp_path: pathlib.Path) -> None:
    ensure_src_on_path()
    from mini_forge.policy import PolicyEngine

    # Baseline valid policy must load cleanly (prevents vacuous pass on stubs)
    engine = PolicyEngine.from_yaml(REPO_ROOT / "config" / "policies.yaml")
    assert engine is not None

    def write_case(name: str, modifier) -> pathlib.Path:
        ws = setup_workspace_copy(tmp_path / name)
        shutil.copy(REPO_ROOT / "documents" / "DOC-001.txt", ws["documents"] / "DOC-001.txt")
        pol_path = ws["config"] / "policies.yaml"
        modifier(pol_path)
        return ws

    # 1. Missing policies.yaml
    ws_missing = write_case("missing", lambda p: p.unlink())
    # 2. Invalid YAML
    ws_invalid = write_case("invalid_yaml", lambda p: p.write_text("default: deny\nrules:\n  - [unclosed", encoding="utf-8"))
    # 3. Rule missing 'effect'
    def no_effect(p: pathlib.Path) -> None:
        d = yaml.safe_load(p.read_text(encoding="utf-8"))
        del d["rules"][0]["effect"]
        p.write_text(yaml.safe_dump(d), encoding="utf-8")
    ws_no_effect = write_case("no_effect", no_effect)
    # 4. Unknown 'when' key
    def unknown_when(p: pathlib.Path) -> None:
        d = yaml.safe_load(p.read_text(encoding="utf-8"))
        d["rules"][2]["when"] = {"unknown_condition_key": 123}
        p.write_text(yaml.safe_dump(d), encoding="utf-8")
    ws_unknown_when = write_case("unknown_when", unknown_when)
    # 5. 'default' absent
    def no_default(p: pathlib.Path) -> None:
        d = yaml.safe_load(p.read_text(encoding="utf-8"))
        del d["default"]
        p.write_text(yaml.safe_dump(d), encoding="utf-8")
    ws_no_default = write_case("no_default", no_default)
    # 6. 'default' misspelled
    def bad_default(p: pathlib.Path) -> None:
        d = yaml.safe_load(p.read_text(encoding="utf-8"))
        d["default"] = "allow_all"
        p.write_text(yaml.safe_dump(d), encoding="utf-8")
    ws_bad_default = write_case("bad_default", bad_default)

    for label, ws in [
        ("missing", ws_missing),
        ("invalid_yaml", ws_invalid),
        ("no_effect", ws_no_effect),
        ("unknown_when", ws_unknown_when),
        ("no_default", ws_no_default),
        ("bad_default", ws_bad_default),
    ]:
        res = run_cli(ws["documents"], ws["outbox"], ws["logs"], ws["vault_db"], ws["config"], ws["sops"])
        assert "NotImplementedError" not in res.stderr
        out_files = list(ws["outbox"].glob("*.json"))
        if label == "unknown_when":
            if res.returncode == 0:
                audit = read_jsonl(ws["logs"] / "audit.jsonl")
                assert any(
                    e["event"] == "policy_decision"
                    and e["data"].get("tool") == "route_to_work_queue"
                    and e["data"].get("decision") == "deny"
                    for e in audit
                )
                assert not any(f.name.endswith("route_to_work_queue.json") for f in out_files)
            else:
                assert res.returncode == 2
                assert len(out_files) == 0
        else:
            assert res.returncode == 2, f"[{label}] Expected exit code 2, got {res.returncode}: {res.stderr}"
            assert "policy" in (res.stderr + res.stdout).lower()
            assert len(out_files) == 0, f"[{label}] Invalid policy must write 0 outbox files"
