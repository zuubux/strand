"""Lightweight regex-based secret masking applied before distillation."""

import math
import re

REDACTED = "[REDACTED_SECRET]"

# Order matters: multi-line / composite patterns first so inner tokens don't split them.
_PATTERNS = tuple(
    re.compile(p)
    for p in (
        # Lookbehind + bounded quantifiers: no polynomial backtracking on long alphanumerics.
        r"(?<![a-zA-Z0-9+])[a-zA-Z][a-zA-Z0-9+]{0,31}:\/\/[^:\s]{1,256}:[^@\s]{1,256}@[^\s]+",
        r"eyJ[a-zA-Z0-9_\-]+\.eyJ[a-zA-Z0-9_\-]+\.[a-zA-Z0-9_\-]+",
        r"Bearer\s+[a-zA-Z0-9_\-\.]{20,}",
        r"github_pat_[a-zA-Z0-9_\-]{50,}",
        r"ghp_[a-zA-Z0-9]{36}",
        r"sk-[a-zA-Z0-9_\-]{20,}",
        r"AIza[0-9A-Za-z\-_]{35}",
        r"AKIA[0-9A-Z]{16}",
        r"ASIA[0-9A-Z]{16}",
        r"sk_live_[0-9a-zA-Z]+",
        r"xox[bap]-[0-9a-zA-Z-]+",
        r"gh[sou]_[a-zA-Z0-9]{20,}",
        r"hf_[0-9a-zA-Z]+",
    )
)

# SEC-002: PEM blocks are scanned linearly (bounded marker, one forward search per block) instead of
# with lazy `[\s\S]*?` regexes, which re-scanned to end-of-string from every unclosed BEGIN marker.
_PEM_BEGIN = re.compile(r"-----BEGIN[ A-Z0-9_-]{0,40}PRIVATE KEY-----")
_PEM_END = re.compile(r"-----END[ A-Z0-9_-]{0,40}PRIVATE KEY-----")

_MAX_SANITIZE_LEN = 200_000  # input beyond this is dropped, never left unsanitized
_MIN_ENTROPY_LEN = 24
_ENTROPY_THRESHOLD = 3.5


def _redact_pem(text: str) -> str:
    """Replace PEM private-key blocks; an unclosed block is redacted to end-of-string. O(n)."""
    out: list[str] = []
    pos = 0
    while True:
        begin = _PEM_BEGIN.search(text, pos)
        if begin is None:
            break
        out.append(text[pos : begin.start()])
        end = _PEM_END.search(text, begin.end())
        out.append(REDACTED)
        if end is None:
            return "".join(out)  # no END anywhere after this BEGIN: everything after is key material
        pos = end.end()
    out.append(text[pos:])
    return "".join(out)


def sanitize_text(text: str) -> str:
    """Mask credentials in `text` with [REDACTED_SECRET]."""
    if not text:
        return text
    text = _redact_pem(text[:_MAX_SANITIZE_LEN])
    for pattern in _PATTERNS:
        text = pattern.sub(REDACTED, text)
    return text


def _entropy(token: str) -> float:
    counts = {c: token.count(c) for c in set(token)}
    return -sum(n / len(token) * math.log2(n / len(token)) for n in counts.values())


def is_secret_token(token: str) -> bool:
    """Whether a candidate entity name looks like a credential or high-entropy token."""
    if not isinstance(token, str):
        return False
    token = token.strip()
    if not token:
        return False
    if "REDACTED_SECRET" in token or sanitize_text(token) != token:
        return True
    if len(token) >= _MIN_ENTROPY_LEN and not re.search(r"\s", token):
        has_digit = any(c.isdigit() for c in token)
        has_alpha = any(c.isalpha() for c in token)
        return has_digit and has_alpha and _entropy(token) >= _ENTROPY_THRESHOLD
    return False
