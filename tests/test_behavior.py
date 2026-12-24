"""Behavior that the conformance pack does not pin: types, errors, hooks, uploads."""

from __future__ import annotations

import asyncio
import copy
import dataclasses
import datetime
import io
import json
import pickle
import warnings
from pathlib import Path
from typing import Any

import httpx2
import pytest

import klaracase
from klaracase import (
    ApiError,
    AsyncKlaracase,
    CorpusCoverage,
    DocumentFailedError,
    DocumentTimeoutError,
    ForbiddenError,
    Guidance,
    InsufficientCreditsError,
    Klaracase,
    KlaracaseError,
    KlaracaseTimeoutError,
    NormTreaty,
    RateLimitError,
    ResearchRoom,
    TatbestandskatalogEntryResponse,
    TatbestandskatalogSearch,
    TransportError,
    ValidationError,
)
from klaracase.types import DeprecationNotice
from tests.mock_server import MockServer

FIXTURES = Path(__file__).parent / "fixtures"
EXAMPLES = FIXTURES / "examples"
BASE = "http://127.0.0.1:1/api/v1"
TOKEN = "klc_your_token_here"


def serve(*responses: dict[str, Any]) -> MockServer:
    return MockServer(responses=list(responses), base_dir=FIXTURES / "conformance" / "cases")


def ok(example: str, **headers: str) -> dict[str, Any]:
    return {
        "status": 200,
        "headers": {"x-klaracase-api-release": "0.95.0", **headers},
        "body_file": f"../../examples/{example}",
    }


def client_for(server: MockServer, **kwargs: Any) -> Klaracase:
    kwargs.setdefault("sleep", lambda _s: None)
    return Klaracase(
        TOKEN, base_url=BASE, http_client=httpx2.Client(transport=server.transport()), **kwargs
    )


def test_response_is_frozen_and_keeps_unknown_keys() -> None:
    server = serve(
        {
            "status": 200,
            "headers": {},
            "body": {"id": "r1", "status": "a_future_status", "future": {"x": 1}, "credits": None},
        }
    )
    run = client_for(server).citation_checks.get("r1")
    assert run.status == "a_future_status"
    assert run.extra == {"future": {"x": 1}}
    assert run.credits == klaracase.Credits()
    assert run.findings == []
    assert run.meta.api_release is None
    with pytest.raises(dataclasses.FrozenInstanceError):
        run.id = "other"  # type: ignore[misc]


def test_to_dict_is_a_copy_of_the_body() -> None:
    server = serve(ok("citation-checks.show.json"))
    run = client_for(server).citation_checks.get("r1")
    body = json.loads((EXAMPLES / "citation-checks.show.json").read_text())
    assert run.to_dict() == body
    run.to_dict()["findings"].clear()
    assert run.to_dict() == body
    assert (run.credits.metered, run.credits.cost, run.credits.credits_remaining) == (True, 0, 18)
    assert run.findings[0].verdict == "verified_corpus"


def test_api_key_arguments_must_be_lists() -> None:
    client = client_for(serve())
    with pytest.raises(ValidationError) as caught:
        client.decisions.search("Untreue", cited_statutes="StGB")  # type: ignore[arg-type]
    assert caught.value.code == "client_validation"
    with pytest.raises(ValidationError):
        client.datapackages.create("0193b0c4-5f1e-7a2b-9c3d-4e5f6a7b8c9d")  # type: ignore[arg-type]


def test_upload_accepts_a_binary_file_object() -> None:
    server = serve(
        {
            "status": 202,
            "headers": {},
            "body_file": "../../examples/citation-check-documents.store.json",
        }
    )
    data = (FIXTURES / "conformance" / "files" / "schriftsatz.pdf").read_bytes()
    receipt = client_for(server).citation_check_documents.upload(
        io.BytesIO(data), filename="a.pdf", content_type="application/pdf"
    )
    assert receipt.status == "uploaded"
    assert receipt.meta.status == 202
    assert data in server.requests[0].body


def test_upload_retry_resends_the_same_bytes() -> None:
    problem = {"status": 503, "headers": {}, "body": {"code": "backend_unavailable"}}
    accepted = {
        "status": 202,
        "headers": {},
        "body_file": "../../examples/citation-check-documents.store.json",
    }
    server = serve(problem, accepted)
    client_for(server).citation_check_documents.upload(
        io.BytesIO(b"%PDF-1.7 hello"), filename="a.pdf", content_type="application/pdf"
    )
    assert len(server.requests) == 2
    assert all(b"%PDF-1.7 hello" in r.body for r in server.requests)


def test_default_deprecation_hook_warns_once_per_process() -> None:
    klaracase.reset_deprecation_warnings()
    headers = {"deprecation": "@1767225600", "sunset": "Sat, 01 Aug 2026 00:00:00 GMT"}
    server = serve(ok("corpus.coverage.json", **headers), ok("corpus.coverage.json", **headers))
    client = client_for(server)
    with warnings.catch_warnings(record=True) as record:
        warnings.simplefilter("always")
        client.corpus.coverage()
        client.corpus.coverage()
    assert len(record) == 1
    assert issubclass(record[0].category, DeprecationWarning)
    assert "Sunset: Sat, 01 Aug 2026" in str(record[0].message)
    klaracase.reset_deprecation_warnings()
    with warnings.catch_warnings(record=True) as again:
        warnings.simplefilter("always")
        client_for(serve(ok("corpus.coverage.json", **headers))).corpus.coverage()
    assert len(again) == 1


def test_no_deprecation_headers_no_warning() -> None:
    klaracase.reset_deprecation_warnings()
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        client_for(serve(ok("corpus.coverage.json"))).corpus.coverage()


def test_custom_hook_receives_a_notice() -> None:
    klaracase.reset_deprecation_warnings()
    seen: list[DeprecationNotice] = []
    server = serve(ok("corpus.coverage.json", deprecation="true"))
    client_for(server, on_deprecation=seen.append).corpus.coverage()
    assert seen[0].deprecation == "true"
    assert seen[0].sunset is None
    assert seen[0].method == "GET"
    assert seen[0].url.endswith("/api/v1/corpus/coverage")


def test_error_properties_and_pickle() -> None:
    server = serve(
        {
            "status": 402,
            "headers": {"x-klaracase-api-release": "0.95.0"},
            "body_file": "../problems/insufficient_credits.json",
        }
    )
    with pytest.raises(InsufficientCreditsError) as caught:
        client_for(server).norms.get("§ 535 BGB")
    error = caught.value
    assert isinstance(error, KlaracaseError)
    assert (error.cost, error.balance) == (2, 0)
    clone = pickle.loads(pickle.dumps(error))
    assert type(clone) is InsufficientCreditsError
    assert clone.code == "insufficient_credits"
    assert clone.extra == error.extra
    assert str(clone) == str(error)
    assert copy.copy(error).status == 402


def test_forbidden_error_has_required_ability() -> None:
    server = serve(
        {"status": 403, "headers": {}, "body_file": "../problems/token_ability_missing.json"}
    )
    with pytest.raises(ForbiddenError) as caught:
        client_for(server).corpus.coverage()
    assert caught.value.required_ability == "citation-check"
    assert not isinstance(caught.value, PermissionError)


def test_rate_limit_error_falls_back_to_the_header_value() -> None:
    server = serve({"status": 429, "headers": {"retry-after": "45"}, "body_text": "slow down"})
    with pytest.raises(RateLimitError) as caught:
        client_for(server).corpus.coverage()
    assert caught.value.retry_after_seconds == 45
    assert caught.value.code == "unknown"
    assert len(server.requests) == 1


def test_error_hierarchy() -> None:
    assert issubclass(KlaracaseTimeoutError, TransportError)
    assert issubclass(DocumentFailedError, KlaracaseError)
    assert issubclass(DocumentTimeoutError, KlaracaseError)
    assert not issubclass(klaracase.ConfigurationError, KlaracaseError)
    assert not issubclass(ForbiddenError, OSError)


def test_transport_error_chains_the_httpx_exception() -> None:
    server = serve({"drop_connection": True})
    with pytest.raises(TransportError) as caught:
        client_for(server, max_retries=0).corpus.coverage()
    assert isinstance(caught.value.__cause__, httpx2.RemoteProtocolError)
    assert caught.value.status is None


def test_timeout_error_is_a_transport_error() -> None:
    server = serve({"status": 200, "headers": {}, "body": {}, "delay_seconds": 5})
    with pytest.raises(KlaracaseTimeoutError):
        client_for(server, max_retries=0, timeout=0.1).corpus.coverage()


def test_wait_until_ready_times_out_on_the_injected_clock() -> None:
    extracting = {"status": 200, "headers": {}, "body_file": "../bodies/documents.extracting.json"}
    server = serve(extracting)
    server.repeat_last = True
    ticks = iter([0.0, 0.0, 5.0, 5.0, 11.0, 11.0, 11.0, 11.0])
    slept: list[float] = []
    client = client_for(server, sleep=slept.append, monotonic=lambda: next(ticks))
    with pytest.raises(DocumentTimeoutError) as caught:
        client.citation_check_documents.wait_until_ready("d1", poll_interval=2.0, timeout=10.0)
    assert caught.value.code == "wait_timeout"
    assert caught.value.document.status == "extracting"
    assert slept


def test_wait_until_ready_bounds_the_last_sleep_by_the_remaining_time() -> None:
    extracting = {"status": 200, "headers": {}, "body_file": "../bodies/documents.extracting.json"}
    server = serve(extracting)
    server.repeat_last = True
    times = {"now": 0.0}
    slept: list[float] = []

    def fake_sleep(seconds: float) -> None:
        slept.append(seconds)
        times["now"] += seconds

    client = client_for(server, sleep=fake_sleep, monotonic=lambda: times["now"])
    with pytest.raises(DocumentTimeoutError):
        client.citation_check_documents.wait_until_ready("d1", poll_interval=2.0, timeout=5.0)
    assert slept == [2.0, 2.0, 1.0]


def test_async_client_works_without_an_injected_client_closed_on_exit() -> None:
    async def go() -> None:
        async with AsyncKlaracase(TOKEN, base_url=BASE) as client:
            assert not client._http.is_closed
        assert client._http.is_closed

    asyncio.run(go())


def test_api_error_for_a_success_status_with_a_non_object_body() -> None:
    server = serve({"status": 200, "headers": {}, "body": [1, 2]})
    with pytest.raises(ApiError) as caught:
        client_for(server).corpus.coverage()
    assert caught.value.status == 200
    assert caught.value.code == "unknown"


def test_token_is_never_in_an_error_message() -> None:
    server = serve({"status": 401, "headers": {}, "body_file": "../problems/unauthenticated.json"})
    with pytest.raises(klaracase.AuthenticationError) as caught:
        client_for(server).corpus.coverage()
    assert TOKEN not in str(caught.value)
    assert TOKEN not in repr(caught.value.__dict__)


def async_client_for(server: MockServer, **kwargs: Any) -> AsyncKlaracase:
    kwargs.setdefault("sleep", lambda _s: asyncio.sleep(0))
    return AsyncKlaracase(
        TOKEN,
        base_url=BASE,
        http_client=httpx2.AsyncClient(transport=server.transport()),
        **kwargs,
    )


def test_guidance_get_sync_and_async() -> None:
    server = serve(ok("guidance.show.json"), ok("guidance.show.json"))
    client = client_for(server)
    ref = "BMF/2026/01/15"
    guidance = client.guidance.get(ref, section="R 4.5", max_chars=1200)
    assert isinstance(guidance, Guidance)
    assert guidance.id == "01a1af08-3e92-7003-a911-da35965dec12"
    assert guidance.title == "Einkommensteuer-Richtlinien 2012"
    assert guidance.section is not None
    assert guidance.section.anchor == "R 4.5"
    assert server.requests[0].method == "GET"
    assert server.requests[0].path == "/guidance/BMF%2F2026%2F01%2F15"
    assert server.requests[0].query_map() == {"section": "R 4.5", "max_chars": "1200"}

    async def run_async() -> None:
        async with async_client_for(server) as async_client:
            res = await async_client.guidance.get("R 4.5 EStR")
            assert isinstance(res, Guidance)
            assert res.id == "01a1af08-3e92-7003-a911-da35965dec12"

    asyncio.run(run_async())
    assert server.requests[1].path == "/guidance/R%204.5%20EStR"


def test_research_rooms_create_sync_and_async() -> None:
    server = serve(ok("research-rooms.store.json"), ok("research-rooms.store.json"))
    client = client_for(server)
    room = client.research_rooms.create(
        "Wann darf gekündigt werden?",
        sources=["VIII ZR 45/19", "§ 573 BGB"],
        connections=[{"from_": "VIII ZR 45/19", "to": "§ 573 BGB", "kind": "applies_norm"}],
        confirmed=False,
    )
    assert isinstance(room, ResearchRoom)
    assert room.status == "preview"
    assert room.counts is not None
    assert room.counts.decisions == 2
    assert server.requests[0].method == "POST"
    assert server.requests[0].path == "/research-rooms"
    req_body = server.requests[0].json()
    assert req_body["question"] == "Wann darf gekündigt werden?"
    assert req_body["sources"] == ["VIII ZR 45/19", "§ 573 BGB"]
    assert req_body["connections"] == [
        {"from": "VIII ZR 45/19", "to": "§ 573 BGB", "kind": "applies_norm"}
    ]
    assert req_body["confirmed"] is False

    async def run_async() -> None:
        async with async_client_for(server) as async_client:
            res = await async_client.research_rooms.create(
                "Frage?",
                confirmed=True,
            )
            assert isinstance(res, ResearchRoom)

    asyncio.run(run_async())
    assert server.requests[1].json()["confirmed"] is True


def test_search_with_types_sync_and_async() -> None:
    server = serve(ok("search.json"), ok("search.json"))
    client = client_for(server)
    res = client.search("Untreue", types=["guidance", "laws"])
    assert res.sections is not None
    assert server.requests[0].query_map() == {"query": "Untreue", "types[]": ["guidance", "laws"]}

    async def run_async() -> None:
        async with async_client_for(server) as async_client:
            await async_client.search("Untreue", types=["decisions"])

    asyncio.run(run_async())
    assert server.requests[1].query_map() == {"query": "Untreue", "types[]": ["decisions"]}


def test_norms_get_with_as_of_sync_and_async() -> None:
    server = serve(ok("norms.show.json"), ok("norms.show.json"))
    client = client_for(server)
    res = client.norms.get("§ 535 BGB", as_of="2026-01-01")
    assert res.reference == "§ 535 BGB"
    assert server.requests[0].query_map() == {"as_of": "2026-01-01"}

    async def run_async() -> None:
        async with async_client_for(server) as async_client:
            await async_client.norms.get("§ 535 BGB", as_of="2025-06-01")

    asyncio.run(run_async())
    assert server.requests[1].query_map() == {"as_of": "2025-06-01"}


def test_corpus_facets_guidance_fields_sync_and_async() -> None:
    server = serve(ok("corpus.facets.json"), ok("corpus.facets.json"), ok("corpus.facets.json"))
    client = client_for(server)
    client.corpus.facets("issuer")
    assert server.requests[0].path == "/corpus/facets/issuer"
    client.corpus.facets("guidance_kind")
    assert server.requests[1].path == "/corpus/facets/guidance_kind"

    async def run_async() -> None:
        async with async_client_for(server) as async_client:
            await async_client.corpus.facets("subject_area")

    asyncio.run(run_async())
    assert server.requests[2].path == "/corpus/facets/subject_area"


def test_tatbestandskatalog_search_sync_and_async() -> None:
    server = serve(
        ok("reference-values.tatbestandskatalog.json"),
        ok("reference-values.tatbestandskatalog.json"),
    )
    client = client_for(server)
    res = client.reference_values.search_tatbestandskatalog(
        query="Rotlicht",
        as_of=datetime.date(2026, 12, 16),
        limit=10,
    )
    assert isinstance(res, TatbestandskatalogSearch)
    assert res.total_returned == 1
    assert res.has_more is False
    assert res.as_of == "2026-12-16"
    assert res.filters_applied is not None
    assert res.filters_applied.query == "Rotlicht"
    assert res.filters_applied.limit == 10
    assert res.source is not None
    assert res.source.edition == "15.1 Auflage"
    assert len(res.entries) == 1
    entry = res.entries[0]
    assert entry.tbnr == "137618"
    assert entry.regelsatz_eur == 200
    assert entry.unit == "EUR"
    assert entry.points == "2"
    assert entry.driving_ban == "1 Monat"
    assert entry.probation_category == "A"
    assert entry.bkat == "132.3"
    assert entry.valid_from == "2021-11-09"
    assert entry.valid_to is None
    assert server.requests[0].method == "GET"
    assert server.requests[0].path == "/reference-values/tatbestandskatalog"
    assert server.requests[0].query_map() == {
        "query": "Rotlicht",
        "as_of": "2026-12-16",
        "limit": "10",
    }

    async def run_async() -> None:
        async with async_client_for(server) as async_client:
            async_res = await async_client.reference_values.search_tatbestandskatalog(
                tbnr="137618", as_of="2026-12-16"
            )
            assert isinstance(async_res, TatbestandskatalogSearch)
            assert async_res.entries[0].tbnr == "137618"

    asyncio.run(run_async())
    assert server.requests[1].path == "/reference-values/tatbestandskatalog"
    assert server.requests[1].query_map() == {"tbnr": "137618", "as_of": "2026-12-16"}


def test_tatbestandskatalog_get_sync_and_async() -> None:
    server = serve(
        ok("reference-values.tatbestandskatalog.show.json"),
        ok("reference-values.tatbestandskatalog.show.json"),
    )
    client = client_for(server)
    res = client.reference_values.get_tatbestandskatalog(
        "137618", as_of=datetime.date(2026, 12, 16)
    )
    assert isinstance(res, TatbestandskatalogEntryResponse)
    assert res.entry is not None
    assert res.entry.tbnr == "137618"
    assert res.entry.regelsatz_eur == 200
    assert res.as_of == "2026-12-16"
    assert res.source is not None
    assert res.source.catalogue == "Bundeseinheitlicher Tatbestandskatalog (BT-KAT-OWI)"
    assert server.requests[0].method == "GET"
    assert server.requests[0].path == "/reference-values/tatbestandskatalog/137618"
    assert server.requests[0].query_map() == {"as_of": "2026-12-16"}

    async def run_async() -> None:
        async with async_client_for(server) as async_client:
            async_res = await async_client.reference_values.get_tatbestandskatalog("137/618")
            assert isinstance(async_res, TatbestandskatalogEntryResponse)
            assert async_res.entry is not None
            assert async_res.entry.tbnr == "137618"

    asyncio.run(run_async())
    assert server.requests[1].path == "/reference-values/tatbestandskatalog/137%2F618"
    assert server.requests[1].query_map() == {}


def test_norms_get_interstate_treaty_sync_and_async() -> None:
    server = serve(ok("norms.show.treaty.json"), ok("norms.show.treaty.json"))
    client = client_for(server)
    norm = client.norms.get("§ 4 GlüStV 2021")
    assert norm.reference == "§ 4 GlüStV 2021"
    assert norm.law is not None
    assert norm.law.source_abbreviation == "GlüStV"
    assert norm.law.law_level == "LAND"
    assert norm.law.jurisdiction == "DE-SH"
    assert norm.statutes is not None
    assert norm.statutes.remaining == 299
    assert isinstance(norm.treaty, NormTreaty)
    assert norm.treaty.key == "glustv/2021/§4"
    assert norm.treaty.edition_selected_by == "citation"
    assert norm.treaty.work is not None
    assert norm.treaty.work.abbreviation == "GlüStV"
    assert norm.treaty.edition is not None
    assert norm.treaty.edition.label == "GlüStV 2021"
    assert norm.treaty.edition.instrument is not None
    assert norm.treaty.edition.stand is not None
    assert norm.treaty.edition.stand.in_force_from == "2023-01-01"
    assert len(norm.treaty.edition.related_instruments) == 2
    assert len(norm.treaty.edition.lands) == 16
    assert norm.treaty.version is not None
    assert norm.treaty.version.from_ == "2021-07-01"
    assert norm.treaty.version.until is None
    assert len(norm.treaty.other_editions) == 1
    assert norm.treaty.other_editions[0].lifecycle == "superseded"
    assert norm.treaty.served_copy is not None
    assert norm.treaty.served_copy.state_code == "SH"
    assert norm.treaty.served_copy.pinned_as == "reference_land"
    assert norm.treaty.reading == "unofficial_consolidated_reading"
    assert norm.treaty.wording_uncertain is False

    async def run_async() -> None:
        async with async_client_for(server) as async_client:
            async_norm = await async_client.norms.get("§ 4 GlüStV 2021", as_of="2026-10-05")
            assert isinstance(async_norm.treaty, NormTreaty)
            assert async_norm.treaty.date_used == "2026-10-05"

    asyncio.run(run_async())
    assert server.requests[1].query_map() == {"as_of": "2026-10-05"}


def test_widened_cited_statutes_sync_and_async() -> None:
    traffic_statutes = ["FeV", "StVZO", "FZV", "PflVG", "BKatV", "KfzPflVV"]
    server = serve(
        ok("decisions.search.json"),
        ok("search.json"),
        ok("decisions.search.json"),
        ok("search.json"),
    )
    client = client_for(server)
    client.decisions.search("Fahrerlaubnis", cited_statutes=traffic_statutes)
    assert server.requests[0].query_map()["cited_statutes[]"] == traffic_statutes
    client.search("Fahrerlaubnis", cited_statutes=[*traffic_statutes, "StVO", "UWG"])
    assert server.requests[1].query_map()["cited_statutes[]"] == [*traffic_statutes, "StVO", "UWG"]

    async def run_async() -> None:
        async with async_client_for(server) as async_client:
            await async_client.decisions.search("Fahrerlaubnis", cited_statutes=traffic_statutes)
            await async_client.search("Fahrerlaubnis", cited_statutes=traffic_statutes)

    asyncio.run(run_async())
    assert server.requests[2].query_map()["cited_statutes[]"] == traffic_statutes
    assert server.requests[3].query_map()["cited_statutes[]"] == traffic_statutes


def test_corpus_coverage_deprecated_range_fields_sync_and_async() -> None:
    server = serve(ok("corpus.coverage.json"), ok("corpus.coverage.json"))
    client = client_for(server)
    cov = client.corpus.coverage(branch="patent")
    assert isinstance(cov, CorpusCoverage)
    assert cov.coverage_ranges is not None
    first = cov.coverage_ranges.ranges[0]
    assert first.sources == []
    assert first.note == ""
    assert server.requests[0].query_map() == {"branch": "patent"}

    async def run_async() -> None:
        async with async_client_for(server) as async_client:
            async_cov = await async_client.corpus.coverage(branch="patent")
            assert async_cov.coverage_ranges is not None
            assert async_cov.coverage_ranges.ranges[0].sources == []
            assert async_cov.coverage_ranges.ranges[0].note == ""

    asyncio.run(run_async())
    assert server.requests[1].query_map() == {"branch": "patent"}


def test_decisions_search_0126_params_and_validation_sync_and_async() -> None:
    server = serve(ok("decisions.search.json"), ok("decisions.search.json"))
    client = client_for(server)
    client.decisions.search(
        "Mietminderung",
        spruchkoerper="VIII. Zivilsenat",
        area="Mietrecht",
        sort="most_cited",
    )
    assert server.requests[0].query_map() == {
        "query": "Mietminderung",
        "spruchkoerper": "VIII. Zivilsenat",
        "area": "Mietrecht",
        "sort": "most_cited",
    }

    async def run_async() -> None:
        async with async_client_for(server) as async_client:
            await async_client.decisions.search(
                "Mietminderung",
                spruchkoerper="2. Senat",
                area="Arbeitsrecht",
                sort="relevance",
            )

    asyncio.run(run_async())
    assert server.requests[1].query_map() == {
        "query": "Mietminderung",
        "spruchkoerper": "2. Senat",
        "area": "Arbeitsrecht",
        "sort": "relevance",
    }

    with pytest.raises(ValidationError) as bad_spruchkoerper:
        client.decisions.search("Mietminderung", spruchkoerper="x" * 121)
    assert bad_spruchkoerper.value.code == "client_validation"
    with pytest.raises(ValidationError) as bad_area:
        client.decisions.search("Mietminderung", area="x" * 121)
    assert bad_area.value.code == "client_validation"
    with pytest.raises(ValidationError) as bad_sort:
        client.decisions.search("Mietminderung", sort="newest")  # type: ignore[arg-type]
    assert bad_sort.value.code == "client_validation"


def test_decisions_get_passages_for_and_reporter_citation_sync_and_async() -> None:
    server = serve(ok("decisions.show.json"), ok("decisions.show.json"), ok("decisions.show.json"))
    client = client_for(server)
    claims = [
        "Vermoegensbetreuungspflicht des Geschaeftsfuehrers",
        "Nachteil im Sinne des § 266 StGB",
    ]
    client.decisions.get("BVerfGE 7, 198", passages_for=claims)
    assert server.requests[0].path == "/decisions/BVerfGE%207%2C%20198"
    assert server.requests[0].query_map() == {"passages_for[]": claims}

    # passages_for is strictly optional
    client.decisions.get("BGHZ 100, 1")
    assert server.requests[1].query_map() == {}

    async def run_async() -> None:
        async with async_client_for(server) as async_client:
            await async_client.decisions.get("1 StR 185/01", passages_for=(claims[0],))

    asyncio.run(run_async())
    assert server.requests[2].path == "/decisions/1%20StR%20185%2F01"
    assert server.requests[2].query_map() == {"passages_for[]": [claims[0]]}

    # Client-side validation for passages_for
    for bad in (
        "single claim string",
        [],
        ["claim one", "claim two", "claim three", "claim four", "claim five", "claim six"],
        ["tiny"],
        ["x" * 501],
    ):
        with pytest.raises(ValidationError) as caught:
            client.decisions.get("1 StR 185/01", passages_for=bad)  # type: ignore[arg-type]
        assert caught.value.code == "client_validation"


def test_corpus_coverage_folded_facets_and_trailing_space_sync_and_async() -> None:
    server = serve(ok("corpus.facets.json"), ok("corpus.facets.json"))
    client = client_for(server)
    res = client.corpus.coverage(
        facet_field="court_name",
        facet_type="decision",
        facet_prefix="AG ",
    )
    assert res.field == "court_name"
    assert server.requests[0].path == "/corpus/coverage"
    # Trailing space in facet_prefix MUST NOT be trimmed
    assert server.requests[0].query_map() == {
        "facet_field": "court_name",
        "facet_type": "decision",
        "facet_prefix": "AG ",
    }

    async def run_async() -> None:
        async with async_client_for(server) as async_client:
            await async_client.corpus.coverage(
                facet_field="cited_norms",
                facet_norm="§ 543 BGB",
                facet_prefix="§ 543 ",
            )

    asyncio.run(run_async())
    assert server.requests[1].query_map() == {
        "facet_field": "cited_norms",
        "facet_norm": "§ 543 BGB",
        "facet_prefix": "§ 543 ",
    }

    # Client-side validation for folded facet params
    with pytest.raises(ValidationError) as missing_norm:
        client.corpus.coverage(facet_field="cited_norms")
    assert missing_norm.value.code == "client_validation"
    with pytest.raises(ValidationError) as long_norm:
        client.corpus.coverage(facet_field="cited_norms", facet_norm="x" * 121)
    assert long_norm.value.code == "client_validation"
    with pytest.raises(ValidationError) as long_prefix:
        client.corpus.coverage(facet_field="court_name", facet_prefix="x" * 121)
    assert long_prefix.value.code == "client_validation"
    with pytest.raises(ValidationError) as bad_type:
        client.corpus.coverage(
            facet_field="court_name",
            facet_type="guidance",  # type: ignore[arg-type]
        )
    assert bad_type.value.code == "client_validation"


def test_citation_checks_issue_seal_and_project_id_sync_and_async() -> None:
    server = serve(ok("citation-checks.store.json"), ok("citation-checks.store.json"))
    client = client_for(server)
    project_id = "0193b0c4-5f1e-7a2b-9c3d-4e5f6a7b8c9d"
    client.citation_checks.create(
        text="x" * 60,
        issue_seal=True,
        project_id=project_id,
    )
    assert server.requests[0].json() == {
        "text": "x" * 60,
        "issue_seal": True,
        "project_id": project_id,
    }

    async def run_async() -> None:
        async with async_client_for(server) as async_client:
            await async_client.citation_checks.create(
                document_id="0193b0c6-3c4d-7e5f-8a60-7c8d9e0f1a2b",
                issue_seal=False,
                project_id=project_id,
            )

    asyncio.run(run_async())
    assert server.requests[1].json() == {
        "document_id": "0193b0c6-3c4d-7e5f-8a60-7c8d9e0f1a2b",
        "issue_seal": False,
        "project_id": project_id,
    }


def test_research_rooms_project_id_sync_and_async() -> None:
    server = serve(ok("research-rooms.store.json"), ok("research-rooms.store.json"))
    client = client_for(server)
    project_id = "0193b0c4-5f1e-7a2b-9c3d-4e5f6a7b8c9d"
    client.research_rooms.create(
        "Wann darf gekündigt werden?",
        confirmed=False,
        project_id=project_id,
    )
    assert server.requests[0].json()["project_id"] == project_id

    async def run_async() -> None:
        async with async_client_for(server) as async_client:
            await async_client.research_rooms.create(
                "Frage?",
                confirmed=True,
                project_id=project_id,
            )

    asyncio.run(run_async())
    assert server.requests[1].json()["project_id"] == project_id
