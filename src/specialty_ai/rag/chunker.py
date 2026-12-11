"""Section aware chunking for policy wordings and underwriting guidelines.

Insurance documents are written in numbered or headed clauses, and an answer usually lives inside
one clause. Chunking on headings keeps a clause whole, and the heading travels with the chunk as
metadata, which both retrieval and citations use. Long sections are split on sentence boundaries
with one sentence of overlap, so a fact near a boundary is never cut in half.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from .text import sentences, slug, tokens

CLASS_PREFIXES = {
    "marine-cargo": "marine_cargo",
    "commercial-property": "commercial_property",
    "cyber": "cyber",
    "professional-indemnity": "professional_indemnity",
}


@dataclass(frozen=True)
class Chunk:
    chunk_id: str
    doc_id: str
    doc_type: str  # "guideline" or "wording"
    class_of_business: str
    section: str
    text: str
    meta: dict = field(default_factory=dict, compare=False)

    @property
    def section_id(self) -> str:
        return f"{self.doc_id}#{slug(self.section)}"


def _class_for(doc_id: str) -> str:
    for prefix, cob in CLASS_PREFIXES.items():
        if doc_id.startswith(prefix):
            return cob
    raise ValueError(f"Cannot tell the class of business for document '{doc_id}'")


def chunk_markdown(doc_id: str, doc_type: str, text: str, max_tokens: int = 120) -> list[Chunk]:
    cob = _class_for(doc_id)
    chunks: list[Chunk] = []
    section, buf = None, []

    def flush():
        if section is None or not buf:
            return  # text before the first "##" heading is the title and disclaimer, not content
        body = " ".join(" ".join(buf).split())
        parts = _split(body, max_tokens)
        for i, part in enumerate(parts):
            chunks.append(Chunk(
                chunk_id=f"{doc_id}#{slug(section)}-{i}", doc_id=doc_id, doc_type=doc_type,
                class_of_business=cob, section=section, text=part,
            ))

    for line in text.splitlines():
        if line.startswith("## "):
            flush()
            section, buf = line[3:].strip(), []
        elif line.startswith("# "):
            continue
        elif line.strip():
            buf.append(line.strip())
    flush()
    return chunks


def _split(body: str, max_tokens: int) -> list[str]:
    if len(tokens(body)) <= max_tokens:
        return [body]
    sents, parts, cur = sentences(body), [], []
    for s in sents:
        if cur and len(tokens(" ".join(cur + [s]))) > max_tokens:
            parts.append(" ".join(cur))
            cur = [cur[-1]]  # one sentence of overlap
        cur.append(s)
    if cur:
        parts.append(" ".join(cur))
    return parts


def load_corpus(guidelines_dir: Path, wordings_dir: Path) -> list[Chunk]:
    out: list[Chunk] = []
    for path in sorted(guidelines_dir.glob("*.md")):
        out += chunk_markdown(path.stem, "guideline", path.read_text())
    for path in sorted(wordings_dir.glob("*.md")):
        out += chunk_markdown(path.stem, "wording", path.read_text())
    return out
