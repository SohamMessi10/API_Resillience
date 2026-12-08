import httpx

from resilab.errors import DeadlineExceeded, ResilabError, RetriesExhausted
from resilab.events import AttemptEvent


def _event(n: int) -> AttemptEvent:
    return AttemptEvent(n, "GET", "http://x", 503, None, 0.0, "retry", 0.1, "status 503")


def test_errors_carry_history_and_last_outcome() -> None:
    resp = httpx.Response(503)
    exc = httpx.ConnectError("refused")
    err = RetriesExhausted("gave up", [_event(1), _event(2)], resp, exc)
    assert err.attempts == 2
    assert err.history[0].attempt == 1
    assert err.last_response is resp
    assert err.last_exception is exc
    assert str(err) == "gave up"


def test_deadline_exceeded_is_a_timeout_error() -> None:
    err = DeadlineExceeded("late")
    assert isinstance(err, TimeoutError)
    assert isinstance(err, ResilabError)
    assert err.history == ()
