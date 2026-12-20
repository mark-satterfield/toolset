"""Read a Claude CLI rate-limit info: a model-specific refusal, and when the model or the account serves again."""

from __future__ import annotations

from . import portfolio_bootstrap  # ruff: ignore[unused-import] - Imported for its sys.path setup.

# isort: split

from driver_surface_types import (
    ACCOUNT_WINDOWS,
    EXHAUSTED_UTILIZATION,
    MODEL_OVERAGE_TYPE,
    OUT_OF_CREDITS_REASON,
    REJECTED_STATUS,
)

from .io import JsonValue, json_object


def _number(value: JsonValue | None) -> float | None:
    """Read a JSON number that is not a boolean.

    Returns:
        The number as a float, or None when ``value`` is not a number.

    """
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value)


def _usage(info: dict[str, JsonValue]) -> dict[str, tuple[float, float | None]]:
    """Read each usage window's utilization and stated reset.

    Returns:
        Window name -> (utilization, reset or None) for every well-formed window.

    """
    windows: JsonValue | None = info.get("unifiedWindows")
    usage: dict[str, tuple[float, float | None]] = {}
    if not isinstance(windows, dict):
        return usage
    for name, window in windows.items():
        if not isinstance(window, dict):
            continue
        used: float | None = _number(window.get("utilization"))
        if used is not None:
            usage[name] = (used, _number(window.get("resetsAt")))
    return usage


def _rejected(info: object) -> dict[str, JsonValue] | None:
    """Narrow a rate-limit info to a JSON object whose status is rejected.

    Returns:
        The info object, or None when it is not a rejected rate-limit info.

    """
    if not isinstance(info, dict):
        return None
    narrowed: dict[str, JsonValue] = json_object(info)
    return narrowed if narrowed.get("status") == REJECTED_STATUS else None


def reset_of(info: object) -> float | None:
    """Find when a model-specific allowance serves again.

    Returns:
        The latest reset among the exhausted model windows, or None when the refusal is
        account-wide, the allowance is available, or no reset is stated.

    """
    rejected: dict[str, JsonValue] | None = _rejected(info)
    if rejected is None:
        return None
    usage: dict[str, tuple[float, float | None]] = _usage(rejected)
    exhausted: list[str] = [name for name, (used, _) in usage.items() if used >= EXHAUSTED_UTILIZATION]
    if not exhausted or ACCOUNT_WINDOWS & set(exhausted) or not usage.keys() >= ACCOUNT_WINDOWS:
        return None
    resets: list[float] = [reset for name in exhausted if (reset := usage[name][1]) is not None]
    return max(resets) if resets else None


def is_refusal(info: object) -> bool:
    """Tell whether a rate-limit info is a model-specific refusal, independent of the account's windows.

    Returns:
        Whether the model's allowance is exhausted while the account still serves.

    """
    if reset_of(info) is not None:
        return True
    rejected: dict[str, JsonValue] | None = _rejected(info)
    if rejected is None:
        return False
    usage: dict[str, tuple[float, float | None]] = _usage(rejected)
    if any(name in usage and usage[name][0] >= EXHAUSTED_UTILIZATION for name in ACCOUNT_WINDOWS):
        return False
    return (
        rejected.get("rateLimitType") == MODEL_OVERAGE_TYPE
        and rejected.get("overageDisabledReason") == OUT_OF_CREDITS_REASON
    )


def exhausted_reset(info: object) -> float | None:
    """Find when the account serves again: the latest reset among its exhausted windows.

    The plan's reset is the latest reset among exhausted windows, else the top-level ``resetsAt``.
    When the info also states ``overageResetsAt``, usage credits serve from then, so the earlier
    of the two is the reset.

    Returns:
        The known reset timestamp, or None.

    """
    if not isinstance(info, dict):
        return None
    narrowed: dict[str, JsonValue] = json_object(info)
    stamps: list[float] = [
        reset for used, reset in _usage(narrowed).values() if used >= EXHAUSTED_UTILIZATION and reset is not None
    ]
    plan: float | None = max(stamps) if stamps else _number(narrowed.get("resetsAt"))
    overage: float | None = _number(narrowed.get("overageResetsAt"))
    if overage is None:
        return plan
    return overage if plan is None else min(plan, overage)
