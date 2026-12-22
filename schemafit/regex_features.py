"""Find which regex features a ``pattern`` uses, without running the pattern.

Providers support ``pattern`` but reject some regex features inside it, so the
rule has to look at the value. This is a small scanner, not a regex parser: it
skips escaped characters and character classes, where ``^``, ``$``, ``(?=`` and
``\\b`` are ordinary characters rather than regex syntax.
"""

from __future__ import annotations

# Feature names a rule pack may list under ``features``.
ANCHOR = "anchor"  # ^ and $
LOOKAROUND = "lookaround"  # (?= (?! (?<= (?<!
BACKREFERENCE = "backreference"  # \1 to \9, \k<name>, (?P=name)
WORD_BOUNDARY = "word_boundary"  # \b and \B


def regex_features(pattern: str) -> frozenset[str]:
    """Return the names of the features above that ``pattern`` really uses."""
    found: set[str] = set()
    i, n, in_class = 0, len(pattern), False
    while i < n:
        c = pattern[i]
        if c == "\\":  # an escape: the next character is never read as syntax
            nxt = pattern[i + 1 : i + 2]
            if not in_class:
                if nxt in tuple("123456789") or pattern.startswith("k<", i + 1):
                    found.add(BACKREFERENCE)
                elif nxt in ("b", "B"):
                    found.add(WORD_BOUNDARY)
            i += 2
            continue
        if in_class:
            in_class = c != "]"
        elif c == "[":
            in_class = True
        elif c in "^$":
            found.add(ANCHOR)
        elif pattern.startswith(("(?=", "(?!", "(?<=", "(?<!"), i):
            found.add(LOOKAROUND)
        elif pattern.startswith("(?P=", i):
            found.add(BACKREFERENCE)
        i += 1
    return frozenset(found)
