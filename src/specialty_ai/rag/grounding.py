"""Groundedness check run on every answer before anyone sees it.

An answer is grounded when it cites only chunks that were retrieved, every figure in it appears in
the cited chunks, and most of its content words come from them. Ungrounded answers are replaced by
a refusal at run time and counted as model failures in evaluation.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .chunker import Chunk
from .generator import Answer
from .text import content_tokens, numbers


@dataclass
class GroundingResult:
    grounded: bool
    problems: list[str] = field(default_factory=list)


def check(answer: Answer, retrieved: list[Chunk], min_support: float = 0.7) -> GroundingResult:
    if answer.refused:
        return GroundingResult(True)
    by_id = {c.chunk_id: c for c in retrieved}
    problems = []
    if not answer.citations:
        problems.append("no citations")
    unknown = [c for c in answer.citations if c not in by_id]
    if unknown:
        problems.append(f"cites chunks that were not retrieved: {unknown}")
    cited_text = " ".join(by_id[c].text for c in answer.citations if c in by_id)
    body = answer.text
    for cid in answer.citations:
        body = body.replace(f"[{cid}]", "")
    missing_numbers = numbers(body) - numbers(cited_text)
    if missing_numbers:
        problems.append(f"figures not in the cited text: {sorted(missing_numbers)}")
    words = content_tokens(body)
    if words:
        support = len(words & content_tokens(cited_text)) / len(words)
        if support < min_support:
            problems.append(f"only {support:.0%} of content words are supported by the cited text")
    return GroundingResult(not problems, problems)
