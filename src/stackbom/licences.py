"""Grouping licences, and checking them against the user's own rules. A general guide for sorting a list, not legal advice."""
from __future__ import annotations

import re
from fnmatch import fnmatchcase
from typing import Iterable, Optional

from packaging.licenses import InvalidLicenseExpression, canonicalize_license_expression

GROUPS = ("strong copyleft", "weak copyleft", "other", "unknown", "permissive")
FROM_LATEST = " (stated by the latest version)"

_NAMES = {
    "mit license": "MIT", "the mit license": "MIT", "the mit license (mit)": "MIT", "apache software license": "Apache-2.0",
    "apache 2.0": "Apache-2.0", "apache license 2.0": "Apache-2.0", "apache license, version 2.0": "Apache-2.0",
    "apache-2.0 license": "Apache-2.0", "apache 2": "Apache-2.0", "bsd 3-clause": "BSD-3-Clause", "3-clause bsd license": "BSD-3-Clause",
    "bsd-3-clause license": "BSD-3-Clause", "bsd 2-clause": "BSD-2-Clause", "bsd license": "BSD", "isc license (iscl)": "ISC",
    "the apache software license, version 2.0": "Apache-2.0", "the apache license, version 2.0": "Apache-2.0", "apache license version 2.0": "Apache-2.0",
    "apache software license, version 2.0": "Apache-2.0", "apache-2.0 license": "Apache-2.0", "apache license, version 2": "Apache-2.0",
    "the apache software license version 2.0": "Apache-2.0", "apache 2.0 license": "Apache-2.0", "the bsd license": "BSD", "bsd-3-clause license": "BSD-3-Clause",
    "bsd 3-clause license": "BSD-3-Clause", "the 3-clause bsd license": "BSD-3-Clause", "bsd 2-clause license": "BSD-2-Clause", "eclipse public license 1.0": "EPL-1.0",
    "eclipse public license v2.0": "EPL-2.0", "eclipse public license - v 1.0": "EPL-1.0",
    "isc license": "ISC", "python software foundation license": "PSF-2.0", "mozilla public license 2.0 (mpl 2.0)": "MPL-2.0",
}
_PERMISSIVE = re.compile(r"(MIT(-0|-CMU)?|Apache-2\.0|0?BSD(-[\w-]+)?|ISC|Unlicense|CC0-1\.0|CC-BY-[34]\.0|PSF-2\.0|Python-2\.0(\.1)?|"
                         r"Zlib|BlueOak-1\.0\.0|WTFPL|HPND|BSL-1\.0|OFL-1\.1)", re.I)


def tidy(licence: Optional[str]) -> Optional[str]:
    """One spelling per licence, where the name is unambiguous."""
    if not licence:
        return None
    licence = " ".join(licence.split())
    return _NAMES.get(licence.lower(), licence)


def kind(licence: Optional[str]) -> str:
    if not licence:
        return "unknown"
    order = ("permissive", "weak copyleft", "strong copyleft", "other")
    strictest = ("strong copyleft", "other", "weak copyleft", "permissive")
    choices = [min((_one(part) for part in parts), key=strictest.index) for parts in _choices(licence)]
    return min(choices, key=order.index)  # with "A OR B" the user may pick


def broken_rule(licence: Optional[str], deny: Iterable[str]) -> Optional[str]:
    """The first of the user's rules that does not allow this licence. A rule is a group, or a name in which * is any text."""
    deny = [" ".join(rule.split()) for rule in deny if rule.strip()]
    if not licence:
        return next((rule for rule in deny if _group(rule) == "unknown"), None)
    broken = []
    for parts in _choices(licence):
        rule = next((rule for rule in deny for part in parts if _breaks(part, rule)), None)
        if rule is None:
            return None  # with "A OR B" one that is allowed is enough
        broken.append(rule)
    return broken[0]


def _group(rule: str) -> Optional[str]:
    name = rule.lower().replace("-", " ")
    return name if name in GROUPS else None


def _breaks(part: str, rule: str) -> bool:
    return _one(part) == _group(rule) if _group(rule) else fnmatchcase(part.lower(), rule.lower())


def _choices(licence: str) -> list[list[str]]:
    """What the user may choose from. Each choice is a list of licences that apply together."""
    licence = licence.removesuffix(FROM_LATEST).strip()
    try:
        licence = str(canonicalize_license_expression(licence))
    except InvalidLicenseExpression:
        pass  # free text, but it can still use the same words
    tokens = [t.strip() for t in re.split(r"([()]|\s+(?:AND|OR)\s+)", licence) if t.strip()]
    if "AND" in tokens or "OR" in tokens:
        try:
            choices, rest = _either(tokens)
            if not rest and len(choices) <= 200:
                return choices
        except (IndexError, ValueError):
            pass
        return [[t for t in tokens if t not in ("AND", "OR", "(", ")")]]  # not clear, so the strictest reading
    return [[_plain(p) for p in re.split(r"\s*/\s*", licence) if p.strip()] or [licence]]


def _either(tokens: list[str]) -> tuple[list[list[str]], list[str]]:
    choices, tokens = _both(tokens)
    while tokens[:1] == ["OR"]:
        more, tokens = _both(tokens[1:])
        choices = choices + more
    return choices, tokens


def _both(tokens: list[str]) -> tuple[list[list[str]], list[str]]:
    choices, tokens = _single(tokens)
    while tokens[:1] == ["AND"]:
        more, tokens = _single(tokens[1:])
        if len(choices) * len(more) > 200:
            raise ValueError("too many combinations")
        choices = [a + b for a in choices for b in more]
    return choices, tokens


def _single(tokens: list[str]) -> tuple[list[list[str]], list[str]]:
    first, rest = tokens[0], tokens[1:]
    if first == "(":
        choices, rest = _either(rest)
        if rest[:1] != [")"]:
            raise ValueError("not closed")
        return choices, rest[1:]
    if first in ("AND", "OR", ")"):
        raise ValueError("not expected here")
    return [[_plain(first)]], rest


def _plain(name: str) -> str:
    name = name.strip()
    while name.startswith("(") and name.endswith(")"):
        name = name[1:-1].strip()
    return _NAMES.get(name.lower(), name)


def _one(part: str) -> str:
    if re.search(r"\bLGPL|classpath.exception|lesser general public|\bMPL|mozilla public|\bEPL|eclipse public|\bCDDL", part, re.I):
        return "weak copyleft"
    if re.search(r"\bA?GPL|general public licen[sc]e|\bSSPL|\bEUPL", part, re.I):
        return "strong copyleft"
    return "permissive" if _PERMISSIVE.fullmatch(part) else "other"
