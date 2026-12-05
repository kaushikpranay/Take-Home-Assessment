"""Approved-only SOP indexer and BM25 + bigram retriever.

Inputs:
    Directory of SOP markdown files with YAML front matter.
Outputs:
    SOPIndex containing only SOPs with front-matter status == 'approved' (case-insensitive),
    derived category slugs, Action lines, CARC mappings, and search() results.
Failure behaviour:
    Skips files with missing/malformed front matter or non-approved status; never raises on bad drafts.
"""

from __future__ import annotations

import math
import pathlib
import re
from collections import Counter
from dataclasses import dataclass, field

import yaml

_FRONTMATTER_RE = re.compile(r"\A---\s*\n(.*?)\n---\s*\n?(.*)\Z", re.DOTALL)
_SOP_ID_FILE_RE = re.compile(r"^(SOP-\d+)", re.IGNORECASE)
_SLUG_RE = re.compile(r"^SOP-\d+_([A-Za-z0-9_]+)$", re.IGNORECASE)
_CARC_TITLE_RE = re.compile(r"\(CARC\s+(\d+)\)", re.IGNORECASE)
_ACTION_LINE_RE = re.compile(r"^Action:\s*([A-Za-z0-9_]+)", re.IGNORECASE | re.MULTILINE)
_H1_RE = re.compile(r"^#\s+(.+)$", re.MULTILINE)

_STOPWORDS = frozenset({
    "a", "an", "and", "are", "as", "at", "be", "because", "been", "by", "claim",
    "claims", "date", "denial", "denied", "department", "do", "does", "for", "from",
    "has", "have", "if", "in", "is", "it", "letter", "may", "must", "not", "of",
    "on", "or", "payer", "please", "remittance", "service", "services", "that",
    "the", "their", "this", "to", "was", "were", "when", "with", "you", "your",
})


def _tokenize_terms(text: str) -> list[str]:
    words = [w for w in re.findall(r"[a-z0-9]+", text.lower()) if w not in _STOPWORDS and len(w) > 1]
    bigrams = [f"{words[i]}_{words[i + 1]}" for i in range(len(words) - 1)]
    return words + bigrams


@dataclass(frozen=True)
class SOPRecord:
    """Metadata and content for one approved SOP."""

    sop_id: str
    category: str
    action: str | None
    carcs: tuple[str, ...]
    title: str
    body: str
    filename: str
    terms: tuple[str, ...] = field(repr=False)


class SOPIndex:
    """BM25 keyword + bigram index strictly over approved SOPs."""

    def __init__(self, sops: list[SOPRecord]) -> None:
        self.sops: list[SOPRecord] = sops
        self.carc_to_sop: dict[str, SOPRecord] = {}
        self.category_to_sop: dict[str, SOPRecord] = {}
        self.by_id: dict[str, SOPRecord] = {}
        for rec in sops:
            self.by_id[rec.sop_id] = rec
            if rec.category and rec.action:
                self.category_to_sop[rec.category] = rec
            for c in rec.carcs:
                self.carc_to_sop[c] = rec

        # Precompute BM25 statistics over action-bearing SOPs (and all SOPs)
        self._doc_freqs: Counter[str] = Counter()
        self._term_freqs: list[Counter[str]] = []
        self._doc_lens: list[int] = []
        for rec in sops:
            tf = Counter(rec.terms)
            self._term_freqs.append(tf)
            self._doc_lens.append(len(rec.terms))
            for t in tf:
                self._doc_freqs[t] += 1
        self._avgdl = (sum(self._doc_lens) / len(self._doc_lens)) if self._doc_lens else 1.0

    @classmethod
    def from_directory(cls, sops_dir: str | pathlib.Path) -> SOPIndex:
        """Load and index only SOPs with YAML front matter status: approved."""
        root = pathlib.Path(sops_dir)
        if not root.is_dir():
            raise FileNotFoundError(f"SOPs directory not found: {root}")

        records: list[SOPRecord] = []
        for path in sorted(root.glob("*.md")):
            raw = path.read_text(encoding="utf-8", errors="replace").lstrip("\ufeff").replace("\r\n", "\n")
            m = _FRONTMATTER_RE.match(raw)
            if not m:
                continue
            try:
                meta = yaml.safe_load(m.group(1))
            except yaml.YAMLError:
                continue
            if not isinstance(meta, dict):
                continue
            status = str(meta.get("status", "")).strip().lower()
            if status != "approved":
                continue

            body = m.group(2).strip()
            stem = path.stem
            id_m = _SOP_ID_FILE_RE.match(stem)
            sop_id = id_m.group(1).upper() if id_m else stem
            slug_m = _SLUG_RE.match(stem)
            category = slug_m.group(1).lower() if slug_m else stem.lower()

            h1_m = _H1_RE.search(body)
            title = h1_m.group(1).strip() if h1_m else stem
            carcs = tuple(_CARC_TITLE_RE.findall(title))

            act_m = _ACTION_LINE_RE.search(body)
            action = act_m.group(1).strip() if act_m else None

            searchable = f"{title} {title} {category.replace('_', ' ')} {body}"
            terms = tuple(_tokenize_terms(searchable))
            records.append(
                SOPRecord(
                    sop_id=sop_id,
                    category=category,
                    action=action,
                    carcs=carcs,
                    title=title,
                    body=body,
                    filename=path.name,
                    terms=terms,
                )
            )
        return cls(records)

    def vocabulary(self) -> set[str]:
        """Lower-case words used by the APPROVED SOPs (the classification vocabulary).

        The tokenizer uses it so a patient surname that is also a classification word is only
        tokenized when anchored to an honorific/label, keeping classification stable.
        """
        words: set[str] = set()
        for rec in self.sops:
            words.update(re.findall(r"[a-z]+(?:'[a-z]+)?", f"{rec.title} {rec.body}".lower()))
        return words

    def search(self, query: str, top_k: int = 3) -> list[SOPRecord]:
        """Return top_k approved SOPs ranked by CARC match + BM25 score."""
        if not self.sops:
            return []

        q_lower = query.lower()
        q_carcs = set(re.findall(r"(?:claim\s+adjustment\s+reason\s+code|carc)\s*[:#]?\s*(\d+)", q_lower))
        q_terms = _tokenize_terms(query)

        n_docs = len(self.sops)
        k1 = 1.5
        b = 0.75
        scored: list[tuple[float, SOPRecord]] = []

        for idx, rec in enumerate(self.sops):
            score = 0.0
            # Exact CARC match boost when present in query
            if q_carcs and any(c in q_carcs for c in rec.carcs):
                score += 100.0

            tf_map = self._term_freqs[idx]
            dl = self._doc_lens[idx] or 1
            for term in q_terms:
                tf = tf_map.get(term, 0)
                if tf == 0:
                    continue
                df = self._doc_freqs[term]
                idf = math.log((n_docs - df + 0.5) / (df + 0.5) + 1.0)
                denom = tf + k1 * (1.0 - b + b * (dl / self._avgdl))
                score += idf * ((tf * (k1 + 1.0)) / denom)

            # Slight preference for category-action SOPs over general rules when query describes a denial
            if rec.action is not None and score > 0:
                score += 0.25

            scored.append((score, rec))

        scored.sort(key=lambda x: (-x[0], x[1].sop_id))
        return [rec for _, rec in scored[:top_k]]
