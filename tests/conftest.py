"""Shared pytest fixtures resetting global security state between tests."""

import pytest

from core import security


@pytest.fixture(autouse=True)
def _reset_security_state():
    security.set_api_key("", require_for_external=False)
    security.configure_allowed_host("127.0.0.1")
    yield
    security.set_api_key("", require_for_external=False)
    security.configure_allowed_host("127.0.0.1")
