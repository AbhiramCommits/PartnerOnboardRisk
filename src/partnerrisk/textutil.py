"""Name normalisation and fuzzy matching shared by controls and review routing.

Sanctions screening and duplicate-entity detection both need the same idea of
"these two names are the same entity". Keeping the normalisation in one place
means the SQL duplicate control, the Python sanctions screen, and the
extraction review all agree on what counts as a match.
"""

from __future__ import annotations

import re
from difflib import SequenceMatcher
from pathlib import Path

_LEGAL_SUFFIX_KEYS = frozenset(
    {"llc", "inc", "corp", "corporation", "ltd", "limited", "co", "company", "plc"}
)

_WHITESPACE = re.compile(r"\s+")


def normalize_name(name: str | None) -> str:
    """Lower-case a name and strip punctuation, whitespace and legal suffixes.

    Args:
        name: Raw legal or DBA name; ``None`` is treated as empty.

    Returns:
        A compact comparison key such as ``cobaltridgepartners``.
    """
    if not name:
        return ""
    lowered = str(name).lower().strip()
    lowered = re.sub(r"[^a-z0-9\s.&]", " ", lowered)
    lowered = lowered.replace("&", " and ")
    lowered = _WHITESPACE.sub(" ", lowered).strip()
    tokens = lowered.split(" ")
    while tokens and tokens[-1].replace(".", "") in _LEGAL_SUFFIX_KEYS:
        tokens.pop()
    compact = "".join(tokens).replace(".", "")
    return compact


def name_similarity(left: str | None, right: str | None) -> float:
    """Return a 0-1 ``SequenceMatcher`` ratio over normalised names.

    The threshold for "same entity" is configured in
    :class:`partnerrisk.config.Settings` (0.85 for sanctions, 0.90 for document
    name agreement). Ratios below 0.60 are reported as 0.0 because short
    strings can produce misleadingly high partial matches.
    """
    a = normalize_name(left)
    b = normalize_name(right)
    if not a or not b:
        return 0.0
    ratio = SequenceMatcher(None, a, b).ratio()
    return 0.0 if ratio < 0.60 else round(ratio, 4)


def load_watchlist(path: str | Path) -> list[dict[str, str]]:
    """Read the bundled synthetic watchlist into a list of row dictionaries.

    Lines beginning with ``#`` are comments and are skipped. A missing file
    returns an empty list so the pipeline can still run offline without it.
    """
    path = Path(path)
    if not path.exists():
        return []
    rows: list[dict[str, str]] = []
    header: list[str] | None = None
    with path.open("r", encoding="utf-8") as handle:
        for line in handle:
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            parts = [p.strip() for p in stripped.split(",")]
            if header is None:
                header = parts
                continue
            rows.append(dict(zip(header, parts, strict=False)))
    return rows
