"""BM25 retrieval over the runbooks, as a LangChain retriever.

A dozen short documents full of exact tokens (``OOMKilled``, ``x509``) is lexical search's home
turf, and it needs no embedding API. ``BaseRetriever`` is the seam: a vector store drops in here.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from functools import lru_cache
from pathlib import Path

from langchain_core.callbacks import CallbackManagerForRetrieverRun
from langchain_core.documents import Document
from langchain_core.retrievers import BaseRetriever
from pydantic import PrivateAttr

RUNBOOK_DIR = Path(__file__).parent / "runbooks"
K1, B = 1.4, 0.7
STOPWORDS = frozenset(
    [
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "for",
        "from",
        "has",
        "in",
        "is",
        "it",
        "its",
        "of",
        "on",
        "or",
        "that",
        "the",
        "this",
        "to",
        "was",
        "were",
        "with",
    ]
)


def tokenize(text: str) -> list[str]:
    return [w for w in re.findall(r"[a-z0-9]+", text.lower()) if w not in STOPWORDS]


class RunbookRetriever(BaseRetriever):
    documents: list[Document]
    k: int = 2

    _tokens: list[Counter[str]] = PrivateAttr()
    _idf: dict[str, float] = PrivateAttr()
    _avg_len: float = PrivateAttr()

    def model_post_init(self, context: object, /) -> None:
        self._tokens = [Counter(tokenize(d.page_content)) for d in self.documents]
        df = Counter(term for counts in self._tokens for term in counts)
        n = len(self.documents)
        self._idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}
        self._avg_len = sum(c.total() for c in self._tokens) / max(1, n)

    def _score(self, query: list[str], doc: Counter[str]) -> float:
        norm = K1 * (1 - B + B * doc.total() / self._avg_len)
        return sum(self._idf.get(t, 0) * doc[t] * (K1 + 1) / (doc[t] + norm) for t in query)

    def _get_relevant_documents(
        self, query: str, *, run_manager: CallbackManagerForRetrieverRun
    ) -> list[Document]:
        terms = tokenize(query)
        scored = [
            (self._score(terms, c), d) for c, d in zip(self._tokens, self.documents, strict=True)
        ]
        scored.sort(key=lambda pair: pair[0], reverse=True)
        return [d for score, d in scored[: self.k] if score > 0]


@lru_cache
def get_runbooks() -> RunbookRetriever:
    docs = []
    for path in sorted(RUNBOOK_DIR.glob("*.md")):
        text = path.read_text(encoding="utf-8")
        title = text.splitlines()[0].lstrip("# ")
        docs.append(Document(page_content=text, metadata={"slug": path.stem, "title": title}))
    return RunbookRetriever(documents=docs)
