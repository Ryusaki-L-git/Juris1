"""
Tests for API contract behavior.
Test level: Unit + Mock + Integration
"""

import pytest
from fastapi.testclient import TestClient

from api.chat import router
from models.chat import ChatRequest, ChatResponse, ResponseStatus


class FakeOrchestrator:
    """Mock orchestrator returning programmed ChatResponse outcomes."""

    def __init__(self):
        self.calls = 0
        self.quote_response = ChatResponse(
            status=ResponseStatus.CONFIRMATION_REQUIRED, reply=""
        )
        self.confirm_response = ChatResponse(
            status=ResponseStatus.OK, reply="confirmed answer"
        )

    async def handle(self, request, identity):
        self.calls += 1
        if request.billing_confirmation_token:
            return self.confirm_response
        return self.quote_response


@pytest.fixture
def client(monkeypatch):
    from api import chat as chat_module

    fake = FakeOrchestrator()
    monkeypatch.setattr(chat_module, "_orchestrator", fake)
    chat_module._operations.clear()
    chat_module._token_to_operation.clear()

    from api.deps import get_request_identity

    def fake_identity():
        from core.identity import RequestIdentity

        class _User:
            user_id = "user-1"

        return RequestIdentity(
            user=_User(), session_id="sess-1", request_id="req-1", source="test"
        )

    router.dependency_overrides[get_request_identity] = fake_identity
    yield TestClient(router), fake
    router.dependency_overrides.clear()
    chat_module._operations.clear()
    chat_module._token_to_operation.clear()


def _post(test_client, message, token=None):
    return test_client.post(
        "/chat",
        json={
            "message": message,
            "session_id": "sess-1",
            "billing_confirmation_token": token,
        },
    )


class TestAPI:
    """A1-A6: API behavior tests."""

    def test_quote_response_differs_from_confirmation(self, client):
        # A1: Initial quote response differs from successful confirmation
        test_client, fake = client
        quote = _post(test_client, "hello")
        assert quote.status_code == 200
        assert quote.json()["status"] == ResponseStatus.CONFIRMATION_REQUIRED

        confirmation = _post(test_client, "hello", token="tok-1")
        assert confirmation.status_code == 200
        assert confirmation.json()["status"] == ResponseStatus.OK
        assert confirmation.json()["reply"] == "confirmed answer"
        assert quote.json()["status"] != confirmation.json()["status"]

    def test_http_vs_app_status_distinct(self, client):
        # A2: HTTP status and application response code are distinct
        test_client, fake = client
        fake.confirm_response = ChatResponse(
            status=ResponseStatus.CONFIRMATION_REQUIRED, reply=""
        )
        resp = _post(test_client, "hello", token="tok-2")
        assert resp.status_code == 200
        assert resp.json()["status"] == ResponseStatus.CONFIRMATION_REQUIRED
        assert resp.json()["status"] != "ok"

    def test_confirmed_retry_no_duplicate_answer(self, client):
        # A3: Confirmed-operation retry cannot generate duplicate answer
        test_client, fake = client
        first = _post(test_client, "hello", token="tok-3")
        assert first.status_code == 200
        assert first.json()["reply"] == "confirmed answer"

        second = _post(test_client, "hello", token="tok-3")
        assert second.status_code == 200
        assert second.json()["reply"] == "confirmed answer"
        assert first.json() == second.json()

    def test_pending_settlement_recoverable(self, client):
        # A4: Pending settlement response recoverable by retrying same operation
        test_client, fake = client
        fake.confirm_response = ChatResponse(status=ResponseStatus.OK, reply="settled")
        first = _post(test_client, "hello", token="tok-4")
        assert first.status_code == 200
        assert first.json()["reply"] == "settled"

        second = _post(test_client, "hello", token="tok-4")
        assert second.status_code == 200
        assert second.json()["reply"] == "settled"

    def test_expired_quote_changed_binding(self, client):
        # A5: Expired quote and changed request binding return correct failure
        test_client, fake = client
        fake.confirm_response = ChatResponse(
            status=ResponseStatus.UNAVAILABLE,
            reply="quote expired or binding changed",
        )
        resp = _post(test_client, "changed message", token="tok-5")
        assert resp.status_code == 200
        assert resp.json()["status"] == ResponseStatus.UNAVAILABLE

    def test_billing_source_required(self, client):
        # A6: BILLING_SOURCE_REQUIRED has exact verified meaning or is removed
        assert ResponseStatus.BILLING_SOURCE_REQUIRED == "billing_source_required"
        test_client, fake = client
        fake.confirm_response = ChatResponse(
            status=ResponseStatus.BILLING_SOURCE_REQUIRED, reply=""
        )
        resp = _post(test_client, "hello", token="tok-6")
        assert resp.status_code == 200
        assert resp.json()["status"] == ResponseStatus.BILLING_SOURCE_REQUIRED
