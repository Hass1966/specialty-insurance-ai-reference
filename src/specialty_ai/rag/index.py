"""Hybrid retrieval: BM25 for exact terms, TF-IDF cosine for phrasing, fused by reciprocal rank.

Underwriting questions mix exact terms (flood zone 3, 72 hours) with loose phrasing, so neither
lexical nor vector search alone is reliable. A dense embedding model can replace the TF-IDF leg
without changing the interface; see ADR 0003.
"""

from __future__ import annotations

import hashlib
import math
from collections import Counter
from dataclasses import dataclass

from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity

from .chunker import Chunk
from .text import content_tokens, tokens


@dataclass(frozen=True)
class Hit:
    chunk: Chunk
    score: float
    rank: int


class BM25:
    def __init__(self, docs: list[list[str]], k1: float = 1.4, b: float = 0.75):
        self.docs, self.k1, self.b = docs, k1, b
        self.avgdl = sum(map(len, docs)) / max(len(docs), 1)
        df = Counter(t for d in docs for t in set(d))
        n = len(docs)
        self.idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}
        self.tf = [Counter(d) for d in docs]

    def scores(self, query: list[str]) -> list[float]:
        out = []
        for d, tf in zip(self.docs, self.tf, strict=True):
            s = 0.0
            for q in query:
                if q in tf:
                    f = tf[q]
                    s += self.idf[q] * f * (self.k1 + 1) / (f + self.k1 * (1 - self.b + self.b * len(d) / self.avgdl))
            out.append(s)
        return out


class HybridIndex:
    def __init__(self, chunks: list[Chunk], rrf_k: int = 60):
        if not chunks:
            raise ValueError("Cannot build an index with no chunks")
        self.chunks = chunks
        self.rrf_k = rrf_k
        # The section heading is indexed with the body, because questions often name the clause.
        texts = [f"{c.section}. {c.text}" for c in chunks]
        self.bm25 = BM25([tokens(t) for t in texts])
        self.tfidf = TfidfVectorizer(tokenizer=tokens, token_pattern=None, ngram_range=(1, 2), sublinear_tf=True)
        self.matrix = self.tfidf.fit_transform(texts)
        self.version = hashlib.sha256("".join(c.chunk_id + c.text for c in chunks).encode()).hexdigest()[:12]

    def section_ids(self) -> set[str]:
        return {c.section_id for c in self.chunks}

    def search(self, query: str, top_k: int = 4, class_of_business: str | None = None,
               doc_type: str | None = None) -> list[Hit]:
        allowed = [i for i, c in enumerate(self.chunks)
                   if (class_of_business is None or c.class_of_business == class_of_business)
                   and (doc_type is None or c.doc_type == doc_type)]
        if not allowed:
            return []
        q_tokens = tokens(query)
        bm = self.bm25.scores(q_tokens)
        cos = cosine_similarity(self.tfidf.transform([query]), self.matrix)[0]
        rank_bm = sorted(allowed, key=lambda i: bm[i], reverse=True)
        rank_cos = sorted(allowed, key=lambda i: cos[i], reverse=True)
        fused: dict[int, float] = {}
        for ranking in (rank_bm, rank_cos):
            for r, i in enumerate(ranking):
                fused[i] = fused.get(i, 0.0) + 1.0 / (self.rrf_k + r + 1)
        # Light rerank: reward chunks whose heading shares content words with the question.
        q_content = content_tokens(query)
        for i in fused:
            overlap = len(q_content & content_tokens(self.chunks[i].section))
            fused[i] += 0.004 * overlap
            if bm[i] == 0 and cos[i] == 0:
                fused[i] = 0.0  # nothing in common with the query at all
        order = sorted(fused, key=fused.get, reverse=True)[:top_k]
        return [Hit(chunk=self.chunks[i], score=round(fused[i], 5), rank=r + 1)
                for r, i in enumerate(order) if fused[i] > 0]
