import pytest
import requests


@pytest.fixture(autouse=True)
def block_live_http(monkeypatch):
    """All source responses in the suite must come from local fixtures."""
    def reject_request(session, request, **kwargs):
        pytest.fail(f"Unexpected live HTTP request: {request.method} {request.url}")

    monkeypatch.setattr(requests.Session, "send", reject_request)
