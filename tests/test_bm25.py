"""Tests for local lexical BM25 + CJK bigram retrieval."""

from paperrule.retrieval.bm25 import chunks, search, tokenize


def test_tokenize_splits_english_and_cjk_bigrams():
    tokens = tokenize("The multi-view transmission rate uses 辅助视角码率!")
    assert "multi" in tokens and "view" in tokens and "transmission" in tokens
    assert "the" not in tokens  # English stop words excluded.
    assert "辅助" in tokens and "助视" in tokens and "视角" in tokens
    assert tokenize("孤") == ["孤"]


def test_search_ranks_matching_line_anchored_passages():
    docs = [
        {
            "id": "doc_a",
            "title": "Background",
            "sha256": "a" * 64,
            "text": "Unrelated introduction sentence.\nAnother line on hardware.",
        },
        {
            "id": "doc_b",
            "title": "Auxiliary Rate Notes",
            "sha256": "b" * 64,
            "text": "\n".join([f"Padding line {i}." for i in range(1, 10)])
            + "\n需要区分辅助视角免费可用与通过受限码率传输两种设置。",
        },
    ]
    hits = search(docs, "辅助视角 受限码率", top_k=3)
    assert len(hits) == 1
    assert hits[0]["document_id"] == "doc_b"
    assert hits[0]["start_line"] == 9
    assert hits[0]["end_line"] == 10
    assert hits[0]["evidence_id"].startswith("doc_b:" + "b" * 12 + ":")


def test_search_skips_empty_queries_and_oversized_chunks():
    docs = [{"id": "big", "title": "Huge", "sha256": "c" * 64, "text": "x" * 7000}]
    assert chunks(docs) == []
    assert search(docs, "x", top_k=5) == []
    assert search([{"id": "small", "title": "S", "sha256": "d" * 64, "text": "hello world"}], "the and of") == []
