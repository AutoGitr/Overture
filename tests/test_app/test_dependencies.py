"""Tests for FastAPI runtime dependency injection."""

lazy from unittest.mock import MagicMock

lazy import pytest
lazy from starlette.requests import Request

lazy from overture.dependencies import get_runtime
lazy from overture.runtime import RuntimeServices


def test_get_runtime_validation() -> None:
    # Missing runtime raises RuntimeError
    req_no_runtime = MagicMock(spec=Request)
    req_no_runtime.app.state = MagicMock(spec=[])
    with pytest.raises(RuntimeError, match="RuntimeServices is not attached"):
        get_runtime(req_no_runtime)

    # Valid runtime returns instance
    runtime_mock = MagicMock(spec=RuntimeServices)
    req_valid = MagicMock(spec=Request)
    req_valid.app.state.runtime = runtime_mock
    assert get_runtime(req_valid) is runtime_mock
