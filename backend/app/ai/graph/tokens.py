"""Estimate how many tokens a text costs, without the tokenizer of the model.

The exact tokenizer would be one more dependency, and it downloads its data. The weights
below were compared with the public tokenizer that the GPT-OSS models are based on. They
come out near or above the real number for ordinary text in 20 languages, code and tool
data. The worst text found, made of rare letters, cost 3.4 times its estimate. The
provider's own count replaces the estimate once a reply is complete.
"""
import re
from math import ceil

_PIECES = re.compile(
    r"(?P<data>[A-Za-z0-9]{21,})"  # A key, a hash or encoded data. Words are not this long.
    r"|(?P<digits>[0-9]+)"
    r"|(?P<latin>[A-Za-z\u00c0-\u024f\u0300-\u036f\u1e00-\u1eff]+)"
    r"|(?P<space> +|\n+|\t+|[\r\f\v])"
    r"|(?P<sign>[!-~])"
    r"|(?P<alphabet>[\u0370-\u052f\u0590-\u06ff\u0900-\u0dff\u0e00-\u0e7f\u1000-\u10ff\u1780-\u17ff]+)"
    r"|(?P<symbol>[\u2000-\u206f\u2500-\u257f\u3000-\u30ff\u4e00-\u9fff\uac00-\ud7af\uff00-\uffef])"
    r"|(?P<other>.)",
    re.DOTALL,
)


def _cost(kind: str, piece: str) -> float:
    size = len(piece)
    if kind == "data":
        return size * 0.7
    if kind == "digits":
        return ceil(size / 3)
    if kind == "latin":
        accents = 0 if piece.isascii() else sum(char > "\x7f" for char in piece)
        return max(1, (size + accents) * 0.3)
    if kind == "space":
        return 0 if piece == " " else 0.5 + size / 20  # One space belongs to the word after it.
    if kind == "sign":
        return 0.7
    if kind == "alphabet":  # Greek, Cyrillic, Hebrew, Arabic, Indian scripts, Thai and others.
        return max(1, size * 0.6)
    if kind == "symbol":  # Chinese, Japanese, Korean, typographic signs and lines of tables.
        return 1
    return len(piece.encode("utf-8", "surrogatepass"))  # One per byte is the most there can be.


def text_tokens(text: str) -> int:
    return ceil(sum(_cost(match.lastgroup, match.group()) for match in _PIECES.finditer(text)))
