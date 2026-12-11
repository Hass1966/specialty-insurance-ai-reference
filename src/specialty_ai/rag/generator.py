"""Answer generators behind one interface.

* ExtractiveLLM: a deterministic baseline that quotes the best supported sentence. CI uses it, so the
  evaluation gate needs no credentials and never flakes.
* OllamaLLM: a local model, for running everything on one machine.
* BedrockLLM: Amazon Bedrock through the Converse API, for the AWS deployment.

Every generator gets the same prompt contract: answer only from the numbered context, cite chunk ids
in square brackets, and reply with REFUSAL when the context does not answer the question.
"""

from __future__ import annotations

import json
import os
import re
import urllib.request
from dataclasses import dataclass, field
from typing import Protocol

from .chunker import Chunk
from .text import content_tokens, sentences

REFUSAL = "The documents provided do not answer this question."

SYSTEM_PROMPT = (
    "You answer underwriting and policy wording questions for a specialty insurer. "
    "Use only the context chunks provided. Quote figures exactly as written. "
    "After each sentence, cite the chunk id you used in square brackets, for example [cyber-wording#exclusions-0]. "
    f"If the context does not answer the question, reply exactly: {REFUSAL}"
)


@dataclass
class Answer:
    text: str
    citations: list[str] = field(default_factory=list)
    refused: bool = False
    model: str = ""
    input_tokens: int = 0
    output_tokens: int = 0


class LLM(Protocol):
    name: str

    def answer(self, question: str, context: list[Chunk]) -> Answer: ...


def build_prompt(question: str, context: list[Chunk]) -> str:
    blocks = "\n\n".join(f"[{c.chunk_id}] ({c.section})\n{c.text}" for c in context)
    return f"Context:\n{blocks}\n\nQuestion: {question}"


_CITE = re.compile(r"\[([a-z0-9\-]+#[a-z0-9\-]+)\]")


def parse_answer(raw: str, model: str) -> Answer:
    raw = raw.strip()
    if REFUSAL.lower() in raw.lower():
        return Answer(text=REFUSAL, refused=True, model=model)
    return Answer(text=raw, citations=list(dict.fromkeys(_CITE.findall(raw))), model=model)


class ExtractiveLLM:
    """Picks the context sentence that shares the most content words with the question."""

    name = "extractive-baseline"

    def __init__(self, min_overlap: float = 0.5, max_sentences: int = 1):
        self.min_overlap = min_overlap
        self.max_sentences = max_sentences

    def answer(self, question: str, context: list[Chunk]) -> Answer:
        q = content_tokens(question)
        if not q or not context:
            return Answer(text=REFUSAL, refused=True, model=self.name)
        scored = []
        for c in context:
            heading = content_tokens(c.section)  # the clause heading is part of what a sentence means
            for s in sentences(c.text):
                overlap = len(q & (content_tokens(s) | heading)) / len(q)
                scored.append((overlap, -len(s), s, c.chunk_id))
        scored.sort(reverse=True)
        best = [x for x in scored if x[0] >= self.min_overlap][: self.max_sentences]
        if not best:
            return Answer(text=REFUSAL, refused=True, model=self.name)
        text = " ".join(f"{s} [{cid}]" for _, _, s, cid in best)
        return Answer(text=text, citations=[cid for *_, cid in best], model=self.name)


class OllamaLLM:
    def __init__(self, model: str = "llama3.1", host: str | None = None, timeout_s: float = 60):
        self.name = f"ollama:{model}"
        self.model, self.timeout_s = model, timeout_s
        self.host = host or os.environ.get("OLLAMA_HOST", "http://localhost:11434")

    def answer(self, question: str, context: list[Chunk]) -> Answer:
        body = json.dumps({
            "model": self.model, "stream": False, "options": {"temperature": 0},
            "messages": [{"role": "system", "content": SYSTEM_PROMPT},
                         {"role": "user", "content": build_prompt(question, context)}],
        }).encode()
        req = urllib.request.Request(f"{self.host}/api/chat", data=body, headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:  # noqa: S310 (local endpoint)
            data = json.loads(resp.read())
        ans = parse_answer(data["message"]["content"], self.name)
        ans.input_tokens, ans.output_tokens = data.get("prompt_eval_count", 0), data.get("eval_count", 0)
        return ans


class BedrockLLM:
    def __init__(self, model_id: str, region: str | None = None):
        import boto3  # optional dependency: pip install ".[aws]"

        self.name = f"bedrock:{model_id}"
        self.model_id = model_id
        self.client = boto3.client("bedrock-runtime", region_name=region or os.environ.get("AWS_REGION", "eu-west-2"))

    def answer(self, question: str, context: list[Chunk]) -> Answer:
        resp = self.client.converse(
            modelId=self.model_id,
            system=[{"text": SYSTEM_PROMPT}],
            messages=[{"role": "user", "content": [{"text": build_prompt(question, context)}]}],
            inferenceConfig={"temperature": 0, "maxTokens": 400},
        )
        text = "".join(p.get("text", "") for p in resp["output"]["message"]["content"])
        ans = parse_answer(text, self.name)
        ans.input_tokens = resp["usage"]["inputTokens"]
        ans.output_tokens = resp["usage"]["outputTokens"]
        return ans


def get_llm(provider: str = "extractive", model: str = "") -> LLM:
    if provider == "extractive":
        return ExtractiveLLM()
    if provider == "ollama":
        return OllamaLLM(model or "llama3.1")
    if provider == "bedrock":
        return BedrockLLM(model or "eu.anthropic.claude-haiku-4-5-20251001-v1:0")
    raise ValueError(f"Unknown LLM provider '{provider}'")
