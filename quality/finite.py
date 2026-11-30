"""Fail-loud finite-number guards for build steps."""
from __future__ import annotations

import json
import math
from typing import Any, Iterable


class NonFiniteValueError(ValueError):
    """A NaN or infinity reached a step that must not publish it."""


def require_finite(value: Any, label: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise NonFiniteValueError(f"{label}: non-finite or non-numeric value {value!r}") from None
    if not math.isfinite(number):
        raise NonFiniteValueError(f"{label}: non-finite value {value!r}")
    return number


def require_all_finite(values: Iterable[Any], label: str) -> None:
    for index, value in enumerate(values):
        require_finite(value, f"{label}[{index}]")


def require_finite_inputs(node: Any, label: str) -> None:
    """Check every supplied numeric value while preserving missing-value handling."""
    if isinstance(node, dict):
        for key, value in node.items():
            require_finite_inputs(value, f"{label}.{key}")
    elif isinstance(node, (list, tuple)):
        for index, value in enumerate(node):
            require_finite_inputs(value, f"{label}[{index}]")
    elif node not in (None, ""):
        try:
            number = float(node)
        except (TypeError, ValueError):
            return
        require_finite(number, label)


def non_finite_paths(node: Any, limit: int = 10) -> list[str]:
    out: list[str] = []

    def walk(item: Any, path: str) -> None:
        if len(out) >= limit:
            return
        if isinstance(item, float):
            if not math.isfinite(item):
                out.append(path)
        elif isinstance(item, dict):
            for key, child in item.items():
                walk(child, f"{path}.{key}")
        elif isinstance(item, (list, tuple)):
            for index, child in enumerate(item):
                walk(child, f"{path}[{index}]")

    walk(node, "$")
    return out


def dumps_strict(node: Any, label: str = "payload", **kwargs: Any) -> str:
    """json.dumps that refuses NaN/Infinity and names where they are."""
    try:
        return json.dumps(node, allow_nan=False, **kwargs)
    except ValueError as exc:
        bad = non_finite_paths(node)
        if not bad:
            raise
        raise NonFiniteValueError(f"{label}: non-finite values at {', '.join(bad)}") from exc
