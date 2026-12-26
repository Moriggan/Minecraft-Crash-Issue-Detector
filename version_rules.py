"""Conservative checks for common Maven intervals and Fabric predicates.

An unsupported predicate returns None. Never infer a conflict from an unknown value.
"""

from __future__ import annotations

import re


def numeric(version: str) -> tuple[int, ...] | None:
    version = version.split("+", 1)[0].strip().rstrip("-")
    if not re.fullmatch(r"\d{1,9}(?:[.-]\d{1,9}){0,7}", version):
        return None
    parts = [int(v) for v in re.split("[.-]", version)]
    return tuple(parts + [0] * (8 - len(parts)))


def _predicate(version: str, spec: str) -> bool | None:
    spec = spec.strip()
    if spec in {"*", ""}:
        return True
    parsed = numeric(version)
    if spec.startswith(("[", "(")) and spec.endswith(("]", ")")):
        edges = spec[1:-1].split(",")
        if len(edges) == 1 and spec[0] == "[" and spec[-1] == "]":
            spec = edges[0]
        elif len(edges) == 2:
            lower, upper = map(str.strip, edges)
            low, high = numeric(lower), numeric(upper)
            if parsed is None or (lower and low is None) or (upper and high is None):
                return None
            return (low is None or parsed > low or (parsed == low and spec[0] == "[")) and (
                high is None or parsed < high or (parsed == high and spec[-1] == "]")
            )
        else:
            return None
    if " " in spec:
        terms = [_predicate(version, term) for term in spec.split()]
        return None if None in terms else all(terms)
    if spec == version and version:
        return True
    if not parsed:
        return None
    if spec.endswith((".x", ".X", ".*")):
        prefix = spec[:-2]
        count = prefix.count(".") + 1
        expected = numeric(prefix)
        return None if not expected else parsed[:count] == expected[:count]
    match = re.fullmatch(r"(>=|<=|>|<|=|~|\^)?(.+)", spec)
    if not match:
        return None
    op, target = match.groups()
    wanted = numeric(target)
    if not wanted:
        return None
    if op in {"~", "^"}:
        keep = (
            min(2, target.count(".") + 1)
            if op == "~"
            else next((i + 1 for i, n in enumerate(wanted) if n), 3)
        )
        return parsed >= wanted and parsed[:keep] == wanted[:keep]
    return {
        ">=": parsed >= wanted,
        "<=": parsed <= wanted,
        ">": parsed > wanted,
        "<": parsed < wanted,
        "=": parsed == wanted,
        None: parsed == wanted,
    }[op]


def matches(version: str, alternatives: tuple[str, ...]) -> bool | None:
    results = [_predicate(version, term) for term in alternatives]
    if True in results:
        return True
    return None if None in results else False
