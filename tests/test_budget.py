from typing import Any

import pytest

from resilab.budget import RetryBudget
from resilab.clock import FakeClock


def test_min_retries_available_without_traffic() -> None:
    budget = RetryBudget(ratio=0.5, min_retries=2, clock=FakeClock())
    assert budget.try_spend()
    assert budget.try_spend()
    assert not budget.try_spend()


def test_ratio_scales_with_calls() -> None:
    budget = RetryBudget(ratio=0.2, min_retries=0, clock=FakeClock())
    for _ in range(10):
        budget.record_call()
    assert budget.allowed() == pytest.approx(2.0)
    assert budget.try_spend()
    assert budget.try_spend()
    assert not budget.try_spend()
    for _ in range(5):
        budget.record_call()
    assert budget.try_spend()  # 15 calls -> 3 retries
    assert not budget.try_spend()


def test_window_slides() -> None:
    clock = FakeClock()
    budget = RetryBudget(ratio=0.0, min_retries=1, window=10.0, clock=clock)
    assert budget.try_spend()
    assert not budget.try_spend()
    clock.advance(9.9)
    assert not budget.try_spend()
    clock.advance(0.1)
    assert budget.retries_in_window == 0
    assert budget.try_spend()


def test_old_calls_stop_counting() -> None:
    clock = FakeClock()
    budget = RetryBudget(ratio=1.0, min_retries=0, window=5.0, clock=clock)
    for _ in range(3):
        budget.record_call()
    clock.advance(5.0)
    assert budget.allowed() == 0
    assert not budget.try_spend()


@pytest.mark.parametrize(
    "kwargs", [{"ratio": -0.1}, {"min_retries": -1}, {"window": 0}, {"window": -1}]
)
def test_invalid_config(kwargs: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        RetryBudget(**kwargs)
