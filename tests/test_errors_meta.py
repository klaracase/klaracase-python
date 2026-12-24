"""Response headers on meta and errors, retryable, error codes, redaction and public names."""

from __future__ import annotations

import asyncio
import datetime
import json
import pickle
import typing
from pathlib import Path
from typing import Any

import httpx2
import pytest

import klaracase
from klaracase import AsyncKlaracase, Klaracase, KlaracaseError
from tests.mock_server import MockServer

FIXTURES = Path(__file__).parent / "fixtures"
PROBLEMS = sorted((FIXTURES / "conformance" / "problems").glob("*.json"))
BASE = "http://127.0.0.1:1/api/v1"
TOKEN = "klc_your_token_here"


def serve(*responses: dict[str, Any]) -> MockServer:
    return MockServer(responses=list(responses), base_dir=FIXTURES / "conformance" / "cases")


def client_for(server: MockServer, **kwargs: Any) -> Klaracase:
    kwargs.setdefault("sleep", lambda _s: None)
    return Klaracase(
        TOKEN, base_url=BASE, http_client=httpx2.Client(transport=server.transport()), **kwargs
    )


def problem(status: int, name: str, **headers: str) -> dict[str, Any]:
    return {"status": status, "headers": headers, "body_file": f"../problems/{name}.json"}


def test_meta_headers_are_lower_case() -> None:
    server = serve(
        {
            "status": 200,
            "headers": {"X-Klaracase-Api-Release": "0.95.0", "X-RateLimit-Remaining": "59"},
            "body_file": "../../examples/corpus.coverage.json",
        }
    )
    meta = client_for(server).corpus.coverage().meta
    assert meta.headers["x-ratelimit-remaining"] == "59"
    assert meta.headers["x-klaracase-api-release"] == "0.95.0"
    assert meta.headers["content-type"] == "application/json"
    assert all(name == name.lower() for name in meta.headers)


def test_an_error_carries_headers_body_and_status_code() -> None:
    server = serve(problem(402, "insufficient_credits", **{"X-Request-Hint": "abc"}))
    with pytest.raises(klaracase.InsufficientCreditsError) as caught:
        client_for(server).norms.get("§ 1 BGB")
    error = caught.value
    assert error.status_code == error.status == 402
    assert error.response_headers["x-request-hint"] == "abc"
    assert error.body is not None
    assert error.body["code"] == "insufficient_credits"
    assert error.body["cost"] == error.extra["cost"]
    assert "InsufficientCreditsError(status=402, code='insufficient_credits'" in repr(error)


def test_a_non_problem_error_body() -> None:
    html = {"status": 502, "headers": {"content-type": "text/html"}, "body_text": "<html>"}
    with pytest.raises(klaracase.ApiError) as caught:
        client_for(serve(html)).corpus.coverage()
    assert caught.value.body is None
    assert caught.value.response_headers["content-type"] == "text/html"
    plain = {"status": 400, "headers": {}, "body": {"message": "bad"}}
    with pytest.raises(klaracase.ApiError) as again:
        client_for(serve(plain)).corpus.coverage()
    assert again.value.body == {"message": "bad"}
    assert again.value.code == "unknown"


def test_unprocessable_entity_error_is_validation_error() -> None:
    assert klaracase.UnprocessableEntityError is klaracase.ValidationError
    server = serve(problem(422, "validation_failed"))
    with pytest.raises(klaracase.UnprocessableEntityError) as caught:
        client_for(server).decisions.search("x")
    assert caught.value.status_code == 422


def test_retryable() -> None:
    cases = {
        "rate_limited": (429, True),
        "volume_cap": (429, False),
        "backend_unavailable": (503, True),
        "insufficient_credits": (402, False),
        "not_found": (404, False),
    }
    for name, (status, expected) in cases.items():
        server = serve(problem(status, name))
        server.repeat_last = True
        with pytest.raises(KlaracaseError) as caught:
            client_for(server, max_retries=0).corpus.coverage()
        assert caught.value.retryable is expected, name
    drop = serve({"drop_connection": True})
    with pytest.raises(klaracase.TransportError) as transport_error:
        client_for(drop, max_retries=0).corpus.coverage()
    assert transport_error.value.retryable is True


@pytest.mark.parametrize("path", PROBLEMS, ids=[p.stem for p in PROBLEMS])
def test_every_problem_code_in_the_pack_is_a_known_code(path: Path) -> None:
    code = json.loads(path.read_text(encoding="utf-8"))["code"]
    assert code in typing.get_args(klaracase.KnownErrorCode)


def test_the_sdk_own_codes_are_known() -> None:
    known = typing.get_args(klaracase.KnownErrorCode)
    for code in ("unknown", "client_validation", "wait_timeout", "response_shape"):
        assert code in known


def test_clients_redact_the_token_in_repr() -> None:
    client = Klaracase(TOKEN)
    text = repr(client) + repr(client._core)
    assert TOKEN not in text
    assert "<redacted>" in repr(client)
    assert "klaracase.de/api/v1" in repr(client)

    async def go() -> str:
        async with AsyncKlaracase(TOKEN) as aclient:
            return repr(aclient) + repr(aclient._core)

    assert TOKEN not in asyncio.run(go())
    client.close()


def test_public_classes_present_as_klaracase() -> None:
    for name in klaracase.__all__:
        obj = getattr(klaracase, name)
        if isinstance(obj, type):
            assert obj.__module__ == "klaracase", name


def test_public_objects_still_pickle_and_resolve_type_hints() -> None:
    decision = klaracase.Decision.from_dict(
        json.loads((FIXTURES / "examples" / "decisions.show.json").read_text(encoding="utf-8"))
    )
    clone = pickle.loads(pickle.dumps(decision))
    assert clone == decision
    hints = typing.get_type_hints(klaracase.Decision)
    assert "metadata" in hints
    error = pickle.loads(pickle.dumps(klaracase.NotFoundError(code="not_found", status=404)))
    assert isinstance(error, klaracase.NotFoundError)


def refusal(name: str, **kwargs: Any) -> klaracase.InsufficientCreditsError:
    server = serve(problem(402, name))
    server.repeat_last = True
    with pytest.raises(klaracase.InsufficientCreditsError) as caught:
        client_for(server, **kwargs).norms.get("§ 1 BGB")
    assert len(server.requests) == 1
    return caught.value


def test_insufficient_credits_exposes_reason_and_top_up_url() -> None:
    error = refusal("insufficient_credits.api_budget_empty", max_retries=2)
    assert type(error) is klaracase.InsufficientCreditsError
    assert error.code == "insufficient_credits"
    assert (error.cost, error.balance) == (1, 0)
    assert error.reason == "api_budget_empty"
    assert error.top_up_url == "https://klaracase.de/org/billing/api-budget"
    assert error.retryable is False


def test_insufficient_credits_without_top_up_url_or_reason() -> None:
    not_available = refusal("insufficient_credits.api_budget_not_available")
    assert not_available.reason == "api_budget_not_available"
    assert not_available.top_up_url is None
    plain = refusal("insufficient_credits")
    assert plain.reason is None
    assert plain.top_up_url is None


def test_insufficient_credits_exposes_api_budget_when_the_problem_has_one() -> None:
    error = klaracase.InsufficientCreditsError(
        code="insufficient_credits",
        status=402,
        extra={
            "cost": 1,
            "balance": 0,
            "reason": "api_budget_empty",
            "api_budget": {"cents": 0, "rate_cents_per_credit": 25, "credits_at_rate": 0},
        },
    )
    assert error.api_budget == klaracase.ApiBudget(
        cents=0, rate_cents_per_credit=25, credits_at_rate=0
    )


def test_insufficient_credits_without_api_budget_reads_none() -> None:
    assert refusal("insufficient_credits.api_budget_empty").api_budget is None
    wrong = klaracase.InsufficientCreditsError(
        code="insufficient_credits", status=402, extra={"api_budget": "free"}
    )
    assert wrong.api_budget is None


def test_an_unknown_reason_and_a_wrong_typed_member_are_kept_safely() -> None:
    error = klaracase.InsufficientCreditsError(
        code="insufficient_credits",
        status=402,
        extra={"cost": 1, "balance": 0, "reason": "a_future_reason", "top_up_url": 5},
    )
    assert error.reason == "a_future_reason"
    assert error.top_up_url is None


def test_token_limit_reached_is_its_own_class_without_cost_and_balance() -> None:
    error = refusal("token_limit_reached", max_retries=2)
    assert isinstance(error, klaracase.TokenLimitReachedError)
    assert isinstance(error, klaracase.InsufficientCreditsError)
    assert error.code == "token_limit_reached"
    assert error.status == 402
    assert (error.unit, error.cap, error.spent) == ("credits", 500, 500)
    assert error.resets_at_raw == "2026-12-01T00:00:00+00:00"
    assert error.resets_at == datetime.datetime(2026, 12, 1, tzinfo=datetime.UTC)
    assert error.settings_url == "https://klaracase.de/org/api-keys"
    assert error.cost is None
    assert error.balance is None
    assert error.reason is None
    assert error.retryable is False


def test_token_limit_reached_resets_at_tolerates_a_missing_or_odd_value() -> None:
    bare = klaracase.TokenLimitReachedError(code="token_limit_reached", status=402)
    assert (bare.unit, bare.cap, bare.spent, bare.resets_at, bare.settings_url) == (None,) * 5
    odd = klaracase.TokenLimitReachedError(
        code="token_limit_reached", status=402, extra={"resets_at": "next month"}
    )
    assert odd.resets_at is None
    assert odd.resets_at_raw == "next month"


def test_a_402_with_another_code_stays_the_base_class() -> None:
    server = serve({"status": 402, "headers": {}, "body": {"code": "something_new"}})
    with pytest.raises(klaracase.InsufficientCreditsError) as caught:
        client_for(server).norms.get("§ 1 BGB")
    assert type(caught.value) is klaracase.InsufficientCreditsError
    assert caught.value.cost is None


def test_token_limit_reached_survives_pickle() -> None:
    error = refusal("token_limit_reached")
    clone = pickle.loads(pickle.dumps(error))
    assert type(clone) is klaracase.TokenLimitReachedError
    assert clone.resets_at == error.resets_at


def test_statute_cap_is_never_retried_even_with_short_retry_after() -> None:
    server = serve(
        {
            "status": 429,
            "headers": {"Retry-After": "1"},
            "body": {
                "type": "https://klaracase.de/docs/api/errors#statute_cap",
                "title": "Daily statute allowance reached",
                "status": 429,
                "detail": "The daily statute allowance is used up.",
                "code": "statute_cap",
                "scope": "user",
                "cap": 60,
                "resets_at": "2026-12-11T00:00:00+01:00",
                "retry_after_seconds": 1,
            },
        }
    )
    with pytest.raises(klaracase.RateLimitError) as caught:
        client_for(server, max_retries=3).norms.get("§ 535 BGB")
    error = caught.value
    assert error.status == 429
    assert error.code == "statute_cap"
    assert error.retryable is False
    assert error.extra["cap"] == 60
    assert error.extra["resets_at"] == "2026-12-11T00:00:00+01:00"
    assert len(server.requests) == 1


def test_edition_not_in_force_is_422_and_never_retried() -> None:
    assert "edition_not_in_force" in typing.get_args(klaracase.KnownErrorCode)
    server = serve(
        {
            "status": 422,
            "headers": {"x-klaracase-api-release": "0.125.0"},
            "body": {
                "type": "https://klaracase.de/docs/api/errors#edition_not_in_force",
                "title": "Unprocessable Content",
                "status": 422,
                "detail": "GlüStV 2021 was not in force on 2019-01-01.",
                "code": "edition_not_in_force",
                "requested_reference": "§ 4 GlüStV 2021",
            },
        }
    )
    server.repeat_last = True
    with pytest.raises(klaracase.ValidationError) as caught:
        client_for(server, max_retries=2).norms.get("§ 4 GlüStV 2021", as_of="2019-01-01")
    error = caught.value
    assert error.status == 422
    assert error.code == "edition_not_in_force"
    assert error.retryable is False
    assert error.extra["requested_reference"] == "§ 4 GlüStV 2021"
    assert len(server.requests) == 1


@pytest.mark.parametrize(
    "detail_code",
    ["edition_unknown", "treaty_copy_unavailable", "treaty_version_not_held"],
)
def test_norm_treaty_not_found_detail_codes(detail_code: str) -> None:
    server = serve(
        {
            "status": 404,
            "headers": {"x-klaracase-api-release": "0.125.0"},
            "body": {
                "type": "https://klaracase.de/docs/api/errors#not_found",
                "title": "Not Found",
                "status": 404,
                "detail": "The requested treaty norm is not available.",
                "code": "not_found",
                "requested_reference": "§ 4 GlüStV 2099",
                "detail_code": detail_code,
            },
        }
    )
    with pytest.raises(klaracase.NotFoundError) as caught:
        client_for(server).norms.get("§ 4 GlüStV 2099")
    error = caught.value
    assert error.status == 404
    assert error.code == "not_found"
    assert error.detail_code == detail_code
    assert error.extra["detail_code"] == detail_code
    assert error.retryable is False


@pytest.mark.parametrize(
    ("code", "feature_module"),
    [
        ("feature_disabled_by_organization", "citation_check"),
        ("plan_required", "workspace"),
        ("reseller_tenant_forbidden", "research_rooms"),
    ],
)
def test_feature_module_403_refusals_are_known_forbidden_and_never_retried(
    code: str, feature_module: str
) -> None:
    assert code in typing.get_args(klaracase.KnownErrorCode)
    server = serve(
        {
            "status": 403,
            "headers": {"x-klaracase-api-release": "0.126.0"},
            "body": {
                "type": f"https://klaracase.de/docs/api/errors#{code}",
                "title": "Forbidden",
                "status": 403,
                "detail": f"Feature module {feature_module} is unavailable.",
                "code": code,
                "feature_module": feature_module,
            },
        }
    )
    server.repeat_last = True
    with pytest.raises(klaracase.ForbiddenError) as caught:
        client_for(server, max_retries=2).corpus.coverage()
    error = caught.value
    assert error.status == 403
    assert error.code == code
    assert error.feature_module == feature_module
    assert error.required_ability is None
    assert error.retryable is False
    assert len(server.requests) == 1


def test_forbidden_error_feature_module_tolerates_missing_or_wrong_type() -> None:
    bare = klaracase.ForbiddenError(code="forbidden", status=403)
    assert bare.feature_module is None
    wrong = klaracase.ForbiddenError(code="plan_required", status=403, extra={"feature_module": 7})
    assert wrong.feature_module is None
