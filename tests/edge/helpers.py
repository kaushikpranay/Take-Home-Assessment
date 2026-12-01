"""Shared utilities for Mini-Forge frozen edge-case tests."""

from __future__ import annotations

import datetime as dt
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
from typing import Any

import yaml

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent.parent
SRC_DIR = REPO_ROOT / "src"


def ensure_src_on_path() -> None:
    src_str = str(SRC_DIR)
    if src_str not in sys.path:
        sys.path.insert(0, src_str)
    root_str = str(REPO_ROOT)
    if root_str not in sys.path:
        sys.path.insert(0, root_str)


def load_labels() -> list[dict[str, Any]]:
    data = json.loads((REPO_ROOT / "labels.json").read_text(encoding="utf-8"))
    return data["labels"]


def load_policies(path: pathlib.Path | None = None) -> dict[str, Any]:
    p = path or (REPO_ROOT / "config" / "policies.yaml")
    return yaml.safe_load(p.read_text(encoding="utf-8"))


def load_agents(path: pathlib.Path | None = None) -> dict[str, Any]:
    p = path or (REPO_ROOT / "config" / "agents.yaml")
    return yaml.safe_load(p.read_text(encoding="utf-8"))


def normalize_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


def date_variants(iso_date: str) -> list[str]:
    """Return common string representations of an ISO YYYY-MM-DD date."""
    variants = [iso_date]
    try:
        parsed = dt.date.fromisoformat(iso_date)
    except ValueError:
        return variants
    variants.extend([
        parsed.strftime("%m/%d/%Y"),
        f"{parsed.month}/{parsed.day}/{parsed.year}",
        parsed.strftime("%d/%m/%Y"),
        parsed.strftime("%d-%b-%Y"),
        f"{parsed.day}-{parsed.strftime('%b')}-{parsed.year}",
        f"{parsed.strftime('%B')} {parsed.day}, {parsed.year}",
        f"{parsed.strftime('%B')} {parsed.day:02d}, {parsed.year}",
        f"{parsed.strftime('%b')} {parsed.day}, {parsed.year}",
    ])
    return list(dict.fromkeys(variants))


def name_variants(full_name: str) -> list[str]:
    variants = [full_name]
    parts = full_name.split()
    if len(parts) >= 2:
        variants.append(f"{parts[-1]}, {' '.join(parts[:-1])}")
        variants.append(f"{' '.join(parts[1:])}, {parts[0]}")
    return list(dict.fromkeys(variants))


def phi_variants(phi_dict: dict[str, str]) -> list[str]:
    out: list[str] = []
    for key, val in phi_dict.items():
        if not val:
            continue
        if key in {"date_of_birth", "date_of_service"}:
            out.extend(date_variants(val))
        elif key == "patient_name":
            out.extend(name_variants(val))
        else:
            out.append(val)
    return list(dict.fromkeys(out))


def all_real_phi_variants() -> list[str]:
    vals: list[str] = []
    for item in load_labels():
        vals.extend(phi_variants(item.get("phi", {})))
    return list(dict.fromkeys(vals))


def iter_json_strings(obj: Any) -> list[str]:
    strings: list[str] = []
    if isinstance(obj, str):
        strings.append(obj)
    elif isinstance(obj, dict):
        for v in obj.values():
            strings.extend(iter_json_strings(v))
    elif isinstance(obj, list):
        for item in obj:
            strings.extend(iter_json_strings(item))
    return strings


def read_jsonl(path: pathlib.Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    rows: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            rows.append(json.loads(line))
    return rows


def setup_workspace_copy(tmp_path: pathlib.Path) -> dict[str, pathlib.Path]:
    """Create isolated config, sops, docs, out, logs, vault dirs in tmp_path."""
    cfg_dir = tmp_path / "config"
    sops_dir = tmp_path / "sops"
    docs_dir = tmp_path / "documents"
    out_dir = tmp_path / "outbox"
    log_dir = tmp_path / "logs"
    vault_db = tmp_path / "vault" / "phi_vault.db"

    shutil.copytree(REPO_ROOT / "config", cfg_dir)
    shutil.copytree(REPO_ROOT / "sops", sops_dir)
    docs_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)
    log_dir.mkdir(parents=True, exist_ok=True)
    vault_db.parent.mkdir(parents=True, exist_ok=True)

    return {
        "config": cfg_dir,
        "sops": sops_dir,
        "documents": docs_dir,
        "outbox": out_dir,
        "logs": log_dir,
        "vault_db": vault_db,
    }


def run_cli(
    input_dir: pathlib.Path,
    out_dir: pathlib.Path,
    log_dir: pathlib.Path,
    vault_db: pathlib.Path,
    config_dir: pathlib.Path | None = None,
    sops_dir: pathlib.Path | None = None,
    agent: str = "denial_triage",
    mode: str = "mock",
    provider: str | None = None,
    extra_pythonpath: pathlib.Path | None = None,
    extra_env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    cmd = [
        sys.executable,
        str(REPO_ROOT / "run.py"),
        "--input",
        str(input_dir),
        "--config-dir",
        str(config_dir or (REPO_ROOT / "config")),
        "--sops-dir",
        str(sops_dir or (REPO_ROOT / "sops")),
        "--out-dir",
        str(out_dir),
        "--log-dir",
        str(log_dir),
        "--vault-db",
        str(vault_db),
        "--agent",
        agent,
        "--mode",
        mode,
    ]
    if provider:
        cmd.extend(["--provider", provider])

    env = os.environ.copy()
    pp_parts = [str(REPO_ROOT), str(SRC_DIR)]
    if extra_pythonpath is not None:
        pp_parts.insert(0, str(extra_pythonpath))
    if env.get("PYTHONPATH"):
        pp_parts.append(env["PYTHONPATH"])
    env["PYTHONPATH"] = os.pathsep.join(pp_parts)
    if extra_env:
        env.update(extra_env)

    return subprocess.run(cmd, cwd=REPO_ROOT, env=env, capture_output=True, text=True)


def run_eval_cli(
    labels_path: pathlib.Path,
    decisions_path: pathlib.Path,
    audit_path: pathlib.Path,
    model_requests_path: pathlib.Path,
) -> subprocess.CompletedProcess[str]:
    cmd = [
        sys.executable,
        str(REPO_ROOT / "eval.py"),
        "--labels",
        str(labels_path),
        "--decisions",
        str(decisions_path),
        "--audit",
        str(audit_path),
        "--model-requests",
        str(model_requests_path),
    ]
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join([str(REPO_ROOT), str(SRC_DIR), env.get("PYTHONPATH", "")])
    return subprocess.run(cmd, cwd=REPO_ROOT, env=env, capture_output=True, text=True)


def write_scripted_provider(tmp_path: pathlib.Path, module_name: str, code: str) -> str:
    """Write a provider module in tmp_path and return 'module_name:Provider'."""
    path = tmp_path / f"{module_name}.py"
    path.write_text(code, encoding="utf-8")
    return f"{module_name}:ScriptedProvider"
