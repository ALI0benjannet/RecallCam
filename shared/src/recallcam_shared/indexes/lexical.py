"""BM25 term weights stored as Qdrant sparse vectors; Qdrant applies the IDF (P13, R03).

Writer and reader must share `tokenize` and `LEXICAL_VERSION`. A change to either is a
new lexical collection, never a silent change of an existing one.
"""

import re
import unicodedata
import zlib
from collections import Counter
from dataclasses import dataclass

LEXICAL_VERSION = "bm25-v1"
K1 = 1.2
B = 0.75
# Captions and summaries are short; a fixed average keeps weights independent of
# indexing order and of other recordings. Tuned later on the R16 evaluation set.
AVERAGE_LENGTH = 40.0
_WORD = re.compile(r"\w+")


def tokenize(text: str) -> list[str]:
    """Case- and accent-insensitive word tokens, so 'Vélo' matches 'velo' (French)."""
    folded = unicodedata.normalize("NFKD", text.casefold())
    stripped = "".join(char for char in folded if not unicodedata.combining(char))
    return _WORD.findall(stripped)


def term_index(token: str) -> int:
    return zlib.crc32(token.encode("utf-8"))


@dataclass(frozen=True)
class SparseVector:
    indices: list[int]
    values: list[float]

    def as_json(self) -> dict:
        return {"indices": self.indices, "values": self.values}


def _sparse(weights: dict[int, float]) -> SparseVector:
    ordered = sorted(weights.items())
    return SparseVector([index for index, _ in ordered], [value for _, value in ordered])


def document_vector(text: str) -> SparseVector:
    """BM25 term-frequency part per term; hash collisions add their weights."""
    tokens = tokenize(text)
    norm = K1 * (1 - B + B * len(tokens) / AVERAGE_LENGTH)
    weights: dict[int, float] = {}
    for token, count in Counter(tokens).items():
        index = term_index(token)
        weights[index] = weights.get(index, 0.0) + count * (K1 + 1) / (count + norm)
    return _sparse(weights)


def query_vector(text: str) -> SparseVector:
    """Each distinct query term once; the score is then the BM25 sum over shared terms."""
    return _sparse({term_index(token): 1.0 for token in set(tokenize(text))})
