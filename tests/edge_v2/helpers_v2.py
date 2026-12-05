"""Shared helpers for the v2 edge tests (V01-V16). Read-only after freeze.

Everything here derives fixtures from the REAL letters, SOPs and config by mutation; nothing is a
hand-invented letter. Pipeline runs are black-box: ``run.py`` + the files it writes.
"""

from __future__ import annotations

import json
import pathlib
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any

from tests.edge.helpers import (
    REPO_ROOT,
    iter_json_strings,
    load_labels,
    read_jsonl,
    run_cli,
    setup_workspace_copy,
    write_scripted_provider,
)

__all__ = [
    "REPO_ROOT", "Batch", "NAMES_12", "NAMES_5", "READABLE", "all_real_values", "benign_words", "fold",
    "header_label_words", "iter_json_strings", "label", "load_labels", "name_parts", "read_jsonl",
    "real_letter", "run_batch", "setup_workspace_copy", "sop_vocabulary", "swap_name",
    "with_paragraph", "words_of", "write_scripted_provider", "TOKEN_RE",
]

TOKEN_RE = re.compile(r"\[[A-Z_]+_[0-9a-f]{6,16}\]")
READABLE = [f"DOC-{i:03d}" for i in (1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 12)]
NAMES_5 = ["Priya Nair", "Seán O'Brien-Smith Jr.", "Mary-Jane Whitfield", "Li Wei Chen", "José Núñez"]
NAMES_12 = NAMES_5 + [
    "Madonna", "Li Wu", "Anne-Marie Dubois", "Robert Banks III", "D\u2019Angelo Reyes",
    "María García López", "Zoë Müller",
]
_STOP = {"jr", "sr", "ii", "iii", "iv", "md", "phd", "dds", "esq", "mr", "mrs", "ms", "miss", "mx", "dr"}


def fold(text: str) -> str:
    out = []
    for ch in text:
        if ch in "\u2019\u2018\u02bc":
            out.append("'")
            continue
        d = unicodedata.normalize("NFD", ch)
        out.append(d[0] if d and d[0].isascii() and d[0].isalpha() else ch)
    return "".join(out)


def words_of(text: str) -> set[str]:
    return set(re.findall(r"[^\W\d_]+(?:'[^\W\d_]+)?", fold(text).lower()))


def name_parts(name: str) -> list[str]:
    parts: list[str] = []
    for tok in re.findall(r"[^\s,]+", name):
        t = tok.strip(".")
        if len(t) < 3 or fold(t).lower() in _STOP:
            continue
        for c in [t] + ([x for x in t.split("-") if len(x) >= 3] if "-" in t else []):
            if c not in parts:
                parts.append(c)
    return parts


def sop_vocabulary() -> set[str]:
    words: set[str] = set()
    for f in (REPO_ROOT / "sops").glob("*.md"):
        words |= words_of(f.read_text(encoding="utf-8"))
    return words


def header_label_words(letter: str) -> set[str]:
    words: set[str] = set()
    lines = letter.replace("\r\n", "\n").split("\n")
    first = next((i for i, ln in enumerate(lines) if re.match(r"^[A-Za-z][A-Za-z #./-]{1,40}:\s*\S", ln.strip())), 0)
    for i, ln in enumerate(lines):
        s = ln.strip()
        if i < first and s:
            words |= words_of(s)
        elif re.match(r"^[A-Za-z][A-Za-z #./-]{1,40}:", s):
            words |= words_of(s.split(":", 1)[0])
    return words


def benign_words(original_letter: str) -> set[str]:
    return sop_vocabulary() | header_label_words(original_letter)


def real_letter(doc_id: str) -> str:
    return (REPO_ROOT / "documents" / f"{doc_id}.txt").read_text(encoding="utf-8")


def label(doc_id: str) -> dict[str, Any]:
    return next(x for x in load_labels() if x["document_id"] == doc_id)


def all_real_values() -> list[str]:
    return [v for lab in load_labels() for v in lab["phi"].values()]


def swap_name(text: str, doc_id: str, new_name: str) -> str:
    return text.replace(label(doc_id)["phi"]["patient_name"], new_name)


def with_paragraph(text: str, paragraph: str) -> str:
    """Insert a paragraph before the payer footer line (works for every real letter)."""
    marker = "If you have questions"
    assert marker in text
    return text.replace(marker, f"{paragraph}\n\n{marker}", 1)


@dataclass
class Batch:
    ws: dict[str, pathlib.Path]
    returncode: int
    stderr: str
    stdout: str
    decisions: dict[str, dict[str, Any]] = field(default_factory=dict)
    audit: list[dict[str, Any]] = field(default_factory=list)
    requests: list[dict[str, Any]] = field(default_factory=list)
    outbox: dict[str, list[dict[str, Any]]] = field(default_factory=dict)

    def requests_for(self, doc_id: str) -> list[dict[str, Any]]:
        return [r for r in self.requests if r.get("doc_id") == doc_id]

    def request_blob(self, doc_id: str | None = None) -> str:
        reqs = self.requests if doc_id is None else self.requests_for(doc_id)
        return fold(" ".join(s for r in reqs for s in iter_json_strings(r))).lower()

    def audit_blob(self) -> str:
        return fold((self.ws["logs"] / "audit.jsonl").read_text(encoding="utf-8")).lower() if (
            self.ws["logs"] / "audit.jsonl").exists() else ""

    def audit_for(self, doc_id: str) -> list[dict[str, Any]]:
        return [e for e in self.audit if e.get("doc_id") == doc_id]

    def outbox_text(self, doc_id: str) -> str:
        return fold(json.dumps(self.outbox.get(doc_id, []), ensure_ascii=False)).lower()

    def tools(self, doc_id: str) -> list[str]:
        return [f["tool"] for f in self.outbox.get(doc_id, [])]


def run_batch(
    tmp_path: pathlib.Path,
    letters: dict[str, str],
    *,
    provider: str | None = None,
    mode: str = "mock",
    extra_env: dict[str, str] | None = None,
    extra_pythonpath: pathlib.Path | None = None,
    config_edit: Any = None,
) -> Batch:
    ws = setup_workspace_copy(tmp_path)
    if config_edit is not None:
        config_edit(ws)
    for name, text in letters.items():
        (ws["documents"] / f"{name}.txt").write_text(text, encoding="utf-8")
    res = run_cli(
        ws["documents"], ws["outbox"], ws["logs"], ws["vault_db"], ws["config"], ws["sops"],
        mode=mode, provider=provider, extra_env=extra_env, extra_pythonpath=extra_pythonpath,
    )
    batch = Batch(ws=ws, returncode=res.returncode, stderr=res.stderr, stdout=res.stdout)
    batch.decisions = {d["doc_id"]: d for d in read_jsonl(ws["logs"] / "decisions.jsonl")}
    batch.audit = read_jsonl(ws["logs"] / "audit.jsonl")
    batch.requests = read_jsonl(ws["logs"] / "model_requests.jsonl")
    for f in sorted(ws["outbox"].glob("*.json")):
        data = json.loads(f.read_text(encoding="utf-8"))
        batch.outbox.setdefault(data["doc_id"], []).append(data)
    return batch
