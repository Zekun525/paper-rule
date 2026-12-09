"""Local lexical BM25 evidence retrieval, including CJK character bigrams.

This is lexical retrieval over caller-provided text chunks, not a vector database,
embedding model, semantic entailment checker, or external literature search.
"""
from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass
from typing import Any

STOP = frozenset([
    "a", "an", "the", "is", "are", "of", "to", "in", "on", "and", "or",
    "for", "with", "this", "that", "be", "by", "from", "as",
])


def tokenize(text: str) -> list[str]:
    """Tokenize mixed English words and CJK character bigrams."""
    words = [word for word in re.findall(r"[a-z0-9]+", text.casefold()) if word not in STOP]
    for segment in re.findall(r"[\u3400-\u9fff]+", text):
        if len(segment) == 1:
            words.append(segment)
        else:
            words.extend(segment[i:i + 2] for i in range(len(segment) - 1))
    return words


@dataclass(frozen=True)
class TextChunk:
    document_id: str
    title: str
    sha256: str
    start_line: int
    end_line: int
    text: str

    def result(self, score: float) -> dict[str, Any]:
        return {
            "document_id": self.document_id,
            "title": self.title,
            "sha256": self.sha256,
            "start_line": self.start_line,
            "end_line": self.end_line,
            "text": self.text,
            "score": round(score, 6),
            "evidence_id": f"{self.document_id}:{self.sha256[:12]}:{self.start_line}-{self.end_line}",
        }


def _field(document: Any, name: str, default: str = "") -> str:
    if isinstance(document, dict):
        return str(document.get(name, default))
    return str(getattr(document, name, default))


def chunks(documents: list[Any], lines_per_chunk: int = 8) -> list[TextChunk]:
    """Split documents into bounded, line-anchored passages."""
    result: list[TextChunk] = []
    for doc in documents:
        doc_id = _field(doc, "id")
        title = _field(doc, "title")
        sha = _field(doc, "sha256")
        lines = _field(doc, "text").splitlines()
        for start in range(0, len(lines), lines_per_chunk):
            end = min(start + lines_per_chunk, len(lines))
            passage = "\n".join(lines[start:end])
            # Skip empty or oversized chunks rather than silently truncating evidence.
            if len(passage) <= 6000 and passage.strip():
                result.append(TextChunk(doc_id, title, sha, start + 1, end, passage))
    return result


def search(documents: list[Any], query: str, top_k: int = 5) -> list[dict[str, Any]]:
    """Rank line-anchored chunks by Okapi BM25 with deterministic tie-breaking."""
    corpus = chunks(documents)
    terms = set(tokenize(query))
    if not terms or not corpus or top_k <= 0:
        return []
    bags = [Counter(tokenize(chunk.text)) for chunk in corpus]
    lengths = [sum(bag.values()) for bag in bags]
    average = (sum(lengths) / len(lengths)) or 1.0
    total_docs = len(corpus)
    scored: list[tuple[float, int]] = []
    for idx, bag in enumerate(bags):
        score = 0.0
        for term in terms:
            freq = bag[term]
            if freq:
                df = sum(term in other for other in bags)
                idf = math.log(1.0 + (total_docs - df + 0.5) / (df + 0.5))
                denom = freq + 1.5 * (0.25 + 0.75 * lengths[idx] / average)
                score += idf * freq * 2.5 / denom
        if score > 0:
            scored.append((score, idx))
    scored.sort(key=lambda item: (-item[0], corpus[item[1]].document_id, corpus[item[1]].start_line))
    return [corpus[idx].result(score) for score, idx in scored[:top_k]]
