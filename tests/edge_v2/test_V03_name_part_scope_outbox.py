"""V03: name-part tokens resolve only inside the patient_name scope (appeal), never in route/flag."""

from __future__ import annotations

import pathlib
import re

from tests.edge_v2.helpers_v2 import (
    TOKEN_RE, fold, label, name_parts, real_letter, run_batch, swap_name, with_paragraph,
    write_scripted_provider,
)

PROVIDER = '''
import re
from mini_forge.providers import MockDenialProvider

class ScriptedProvider(MockDenialProvider):
    model_name = "mock-name-part-echo"
    def generate(self, system_prompt, messages, tools):
        resp = super().generate(system_prompt, messages, tools)
        user = next(m["content"] for m in messages if m.get("role") == "user")
        part = re.search(r"\\[PATIENT_NAME_PART[A-Z_]*_[0-9a-f]{8}\\]", user)
        dob = re.search(r"\\[DATE_OF_BIRTH_[0-9a-f]{8}\\]", user)
        echo = " ".join(x.group(0) for x in (part, dob) if x)
        for tc in resp.tool_calls:
            args = tc["arguments"]
            if tc["name"] == "draft_appeal":
                args["rationale"] = "Please reconsider; contact " + echo
            elif tc["name"] == "route_to_work_queue":
                args["notes"] = "Contact " + echo
            elif tc["name"] == "flag_for_human_review":
                args["reason"] = (args.get("reason") or "") + " Contact " + echo
        return resp
'''


def test_V03_name_part_scope_outbox(tmp_path: pathlib.Path) -> None:
    letters = {}
    names = {}
    for doc in ("DOC-001", "DOC-004", "DOC-005", "DOC-009"):
        letters[doc] = with_paragraph(swap_name(real_letter(doc), doc, "Priya Nair"), "Ms. Nair may appeal this decision.")
        names[doc] = "Priya Nair"
    prov = write_scripted_provider(tmp_path, "prov_name_part_echo", PROVIDER)
    batch = run_batch(tmp_path / "run", letters, provider=prov, extra_pythonpath=tmp_path)
    assert batch.returncode == 0, batch.stderr
    for doc in letters:
        assert "patient_name_part" in batch.request_blob(doc), f"{doc}: no name-part token was ever created"

    for doc in ("DOC-004", "DOC-009"):
        files = {f["tool"]: f for f in batch.outbox[doc]}
        assert list(files) == ["draft_appeal", "route_to_work_queue"], list(files)
        appeal = files["draft_appeal"]["payload"]
        phi = label(doc)["phi"]
        assert appeal["patient_name"] == "Priya Nair"
        assert appeal["member_id"] == phi["member_id"] and appeal["claim_number"] == phi["claim_number"]
        for key in ("patient_name", "member_id", "claim_number", "date_of_service"):
            assert not TOKEN_RE.search(str(appeal[key])) and "[REDACTED" not in str(appeal[key])
        assert "Nair" in appeal["appeal_letter"], appeal["appeal_letter"]
        assert not TOKEN_RE.search(appeal["appeal_letter"])
        assert phi["date_of_birth"] not in appeal["appeal_letter"]

    for doc in ("DOC-001", "DOC-004", "DOC-005", "DOC-009"):
        phi = label(doc)["phi"]
        for f in batch.outbox[doc]:
            if f["tool"] == "draft_appeal":
                continue
            text = fold(str(f)).lower()
            for part in name_parts("Priya Nair"):
                assert not re.search(rf"(?<!\w){part.lower()}(?!\w)", text), (doc, f["tool"], part)
            assert phi["member_id"].lower() not in text and phi["date_of_birth"].lower() not in text
            if f["tool"] == "flag_for_human_review":
                assert phi["claim_number"] in str(f["payload"])
                assert set(f["released_fields"]) == {"claim_number"}, f["released_fields"]
