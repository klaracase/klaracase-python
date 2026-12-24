"""Drift guards: the typed model must cover every key the contract and its examples carry.

A key the model does not list lands in ``extra``. These tests walk every decoded object at every
depth and fail when any ``extra`` is non-empty, so a new key in a body is a red test, not a silent
miss. The walker itself is checked by injecting a key (it must fail to be trusted).
"""

from __future__ import annotations

import copy
import dataclasses
import inspect
import json
import re
import typing
from pathlib import Path
from typing import Any

import pytest

import klaracase
from klaracase import AsyncKlaracase, Klaracase
from klaracase import types as klaracase_types
from klaracase.types import Response

FIXTURES = Path(__file__).parent / "fixtures"
EXAMPLES = FIXTURES / "examples"
BODIES = FIXTURES / "conformance" / "bodies"
CONTRACT = (FIXTURES / "contract" / "CONTRACT.md").read_text(encoding="utf-8")
SKIPPED_BODY = "decisions.search.future_key.json"

EXAMPLE_CLASSES: dict[str, type[Response]] = {
    "citation-check-documents.show.json": klaracase.CitationCheckDocument,
    "citation-check-documents.store.json": klaracase.CitationCheckDocument,
    "citation-checks.show.json": klaracase.CitationCheck,
    "citation-checks.store.json": klaracase.CitationCheck,
    "corpus.coverage.json": klaracase.CorpusCoverage,
    "corpus.facets.json": klaracase.CorpusFacets,
    "datapackages.store.json": klaracase.Datapackage,
    "decisions.citations.json": klaracase.DecisionCitations,
    "decisions.search.json": klaracase.DecisionSearch,
    "decisions.show.json": klaracase.Decision,
    "guidance.show.json": klaracase.Guidance,
    "norms.show.json": klaracase.Norm,
    "norms.show.treaty.json": klaracase.Norm,
    "reference-values.tatbestandskatalog.json": klaracase.TatbestandskatalogSearch,
    "reference-values.tatbestandskatalog.show.json": klaracase.TatbestandskatalogEntryResponse,
    "research-rooms.store.json": klaracase.ResearchRoom,
    "search.json": klaracase.CrossTypeSearch,
}

BODY_CLASSES: dict[str, type[Response]] = {
    "corpus.coverage.not_metered.json": klaracase.CorpusCoverage,
    "corpus.facets.cited_norms.json": klaracase.CorpusFacets,
    "decisions.search.api_budget.json": klaracase.DecisionSearch,
    "documents.extracting.json": klaracase.CitationCheckDocument,
    "documents.failed.encrypted_pdf.json": klaracase.CitationCheckDocument,
    "documents.ocr_pending.json": klaracase.CitationCheckDocument,
    "documents.ready.json": klaracase.CitationCheckDocument,
    "documents.uploaded.json": klaracase.CitationCheckDocument,
    "norms.show.dsgvo.json": klaracase.Norm,
}

CONTRACT_CLASSES: dict[str, type[Response]] = {
    "POST /citation-checks": klaracase.CitationCheck,
    "GET /citation-checks/{run}": klaracase.CitationCheck,
    "POST /citation-check-documents": klaracase.CitationCheckDocument,
    "GET /citation-check-documents/{document}": klaracase.CitationCheckDocument,
    "GET /decisions/{id}/citations": klaracase.DecisionCitations,
    "GET /corpus/coverage": klaracase.CorpusCoverage,
    "GET /corpus/facets/{field}": klaracase.CorpusFacets,
    "POST /datapackages": klaracase.Datapackage,
    "GET /decisions/{id}": klaracase.Decision,
    "GET /norms/{reference}": klaracase.Norm,
    "GET /guidance/{reference}": klaracase.Guidance,
    "GET /reference-values/tatbestandskatalog": klaracase.TatbestandskatalogSearch,
    "GET /reference-values/tatbestandskatalog/{tbnr}": klaracase.TatbestandskatalogEntryResponse,
    "POST /research-rooms": klaracase.ResearchRoom,
    "GET /decisions/search": klaracase.DecisionSearch,
    "GET /search": klaracase.CrossTypeSearch,
}

# Contract sections that are not wrapped as dedicated SDK resources yet (call via client.post).
UNWRAPPED_CONTRACT_OPERATIONS: set[str] = {
    "POST /beleggate/check",
}

CONTRACT_METHODS: dict[str, str] = {
    "POST /citation-checks": "citation_checks.create",
    "GET /citation-checks/{run}": "citation_checks.get",
    "POST /citation-check-documents": "citation_check_documents.upload",
    "GET /citation-check-documents/{document}": "citation_check_documents.get",
    "GET /decisions/{id}/citations": "decisions.citations",
    "GET /corpus/coverage": "corpus.coverage",
    "GET /corpus/facets/{field}": "corpus.facets",
    "POST /datapackages": "datapackages.create",
    "GET /decisions/{id}": "decisions.get",
    "GET /norms/{reference}": "norms.get",
    "GET /guidance/{reference}": "guidance.get",
    "GET /reference-values/tatbestandskatalog": "reference_values.search_tatbestandskatalog",
    "GET /reference-values/tatbestandskatalog/{tbnr}": "reference_values.get_tatbestandskatalog",
    "POST /research-rooms": "research_rooms.create",
    "GET /decisions/search": "decisions.search",
    "GET /search": "search",
}

# Parameters listed in CONTRACT.md that are intentionally NOT exposed on the REST client.
# - GET /norms/{reference} -> `references`: Scribe/MCP-only quirk. REST v1 NormController.php
#   only resolves `{reference}` from the path segment; `references` batching exists on MCP only
#   and leaks into OpenAPI/CONTRACT.md because GetNormRequest shares validation rules with MCP.
CONTRACT_IGNORED_PARAMS: dict[str, set[str]] = {
    "GET /norms/{reference}": {"references"},
}


def read(path: Path) -> dict[str, Any]:
    body = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(body, dict)
    return body


def contract_blocks() -> dict[str, dict[str, Any]]:
    """The first JSON block of each operation section of ``CONTRACT.md``."""
    blocks: dict[str, dict[str, Any]] = {}
    for section in re.split(r"^## ", CONTRACT, flags=re.MULTILINE)[1:]:
        heading = section.split("\n", 1)[0].strip()
        if not re.match(r"(GET|POST) /", heading):
            continue
        match = re.search(r"```json\n(.*?)```", section, flags=re.DOTALL)
        assert match, f"no JSON block under {heading}"
        blocks[heading] = json.loads(match.group(1))
    return blocks


def unmodelled(value: Any, path: str = "") -> list[str]:
    """Return the path of every object whose ``extra`` is not empty, at any depth."""
    found: list[str] = []
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        extra = getattr(value, "extra", None)
        if extra:
            found.append(f"{path or '<root>'}: {sorted(extra)}")
        for item in dataclasses.fields(value):
            if item.name in {"extra", "raw", "meta"}:
                continue
            child = f"{path}.{item.name}" if path else item.name
            found += unmodelled(getattr(value, item.name), child)
    elif isinstance(value, list):
        for index, item in enumerate(typing.cast("list[Any]", value)):
            found += unmodelled(item, f"{path}[{index}]")
    elif isinstance(value, dict):
        for key, item in typing.cast("dict[str, Any]", value).items():
            found += unmodelled(item, f"{path}[{key!r}]")
    return found


def enum_violations(value: Any, path: str = "") -> list[str]:
    """Return every string that a ``Literal[...] | str`` field holds outside its Literal."""
    found: list[str] = []
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        hints = typing.get_type_hints(type(value))
        for item in dataclasses.fields(value):
            if item.name in {"extra", "raw", "meta"}:
                continue
            child = f"{path}.{item.name}" if path else item.name
            current = getattr(value, item.name)
            members = {
                member
                for arg in typing.get_args(hints[item.name])
                if typing.get_origin(arg) is typing.Literal
                for member in typing.get_args(arg)
            }
            if members and isinstance(current, str) and current not in members:
                found.append(f"{child}={current!r}")
            found += enum_violations(current, child)
    elif isinstance(value, list):
        for index, item in enumerate(typing.cast("list[Any]", value)):
            found += enum_violations(item, f"{path}[{index}]")
    elif isinstance(value, dict):
        for key, item in typing.cast("dict[str, Any]", value).items():
            found += enum_violations(item, f"{path}[{key!r}]")
    return found


def contract_parameters() -> dict[str, set[str]]:
    """Query and body parameter names listed under each operation section of ``CONTRACT.md``."""
    params_by_op: dict[str, set[str]] = {}
    for section in re.split(r"^## ", CONTRACT, flags=re.MULTILINE)[1:]:
        heading = section.split("\n", 1)[0].strip()
        if not re.match(r"(GET|POST) /", heading):
            continue
        params_by_op[heading] = set(re.findall(r"^- `([^`]+)` \(", section, flags=re.MULTILINE))
    return params_by_op


def _client_method(client: Klaracase | AsyncKlaracase, target: str) -> Any:
    obj: Any = client
    for part in target.split("."):
        obj = getattr(obj, part)
    return obj


def sources() -> list[tuple[str, type[Response], dict[str, Any]]]:
    items: list[tuple[str, type[Response], dict[str, Any]]] = []
    for name, cls in EXAMPLE_CLASSES.items():
        items.append((f"example:{name}", cls, read(EXAMPLES / name)))
    for name, cls in BODY_CLASSES.items():
        items.append((f"body:{name}", cls, read(BODIES / name)))
    for heading, body in contract_blocks().items():
        if heading in UNWRAPPED_CONTRACT_OPERATIONS:
            continue
        items.append((f"contract:{heading}", CONTRACT_CLASSES[heading], body))
    return items


SOURCES = sources()
IDS = [source[0] for source in SOURCES]


@pytest.mark.parametrize(("label", "cls", "body"), SOURCES, ids=IDS)
def test_no_extra_at_any_depth(label: str, cls: type[Response], body: dict[str, Any]) -> None:
    assert unmodelled(cls.from_dict(body)) == []


@pytest.mark.parametrize(("label", "cls", "body"), SOURCES, ids=IDS)
def test_to_dict_returns_the_body(label: str, cls: type[Response], body: dict[str, Any]) -> None:
    assert cls.from_dict(copy.deepcopy(body)).to_dict() == body


@pytest.mark.parametrize(("label", "cls", "body"), SOURCES, ids=IDS)
def test_every_enum_value_is_a_member_of_its_literal(
    label: str, cls: type[Response], body: dict[str, Any]
) -> None:
    assert enum_violations(cls.from_dict(body)) == []


def test_the_walker_reports_a_nested_unknown_key() -> None:
    body = read(EXAMPLES / "citation-checks.show.json")
    assert unmodelled(klaracase.CitationCheck.from_dict(body)) == []
    body["findings"][0]["evidence"]["a_key_from_the_future"] = 1
    body["extraction"]["another_one"] = []
    found = unmodelled(klaracase.CitationCheck.from_dict(body))
    assert found == [
        "extraction: ['another_one']",
        "findings[0].evidence: ['a_key_from_the_future']",
    ]


def test_the_walker_reports_a_key_inside_a_mapping_of_objects() -> None:
    body = read(EXAMPLES / "corpus.facets.json")
    body["values"]["BGH"]["new_count_key"] = 1
    assert unmodelled(klaracase.CorpusFacets.from_dict(body)) == [
        "values['BGH']: ['new_count_key']"
    ]


def test_the_deliberate_future_key_body_is_reported() -> None:
    body = read(BODIES / SKIPPED_BODY)
    found = unmodelled(klaracase.DecisionSearch.from_dict(body))
    assert found == [
        "<root>: ['another_future_key', 'future_key']",
        "results[0]: ['future_result_key']",
    ]


def test_the_walker_reports_a_key_inside_api_budget() -> None:
    body = read(BODIES / "decisions.search.api_budget.json")
    assert unmodelled(klaracase.DecisionSearch.from_dict(body)) == []
    body["credits"]["api_budget"]["a_key_from_the_future"] = 1
    assert unmodelled(klaracase.DecisionSearch.from_dict(body)) == [
        "credits.api_budget: ['a_key_from_the_future']"
    ]


def test_the_enum_check_reports_a_value_outside_its_literal() -> None:
    body = read(EXAMPLES / "citation-checks.show.json")
    body["findings"][0]["verdict"] = "verified"
    found = enum_violations(klaracase.CitationCheck.from_dict(body))
    assert found == ["findings[0].verdict='verified'"]


def test_every_example_file_maps_to_a_class() -> None:
    on_disk = {path.name for path in EXAMPLES.glob("*.json")}
    assert on_disk == set(EXAMPLE_CLASSES)


def test_every_conformance_body_is_mapped_or_skipped() -> None:
    on_disk = {path.name for path in BODIES.glob("*.json")}
    assert on_disk - {SKIPPED_BODY} == set(BODY_CLASSES)


def test_every_operation_section_of_the_contract_is_mapped() -> None:
    assert set(contract_blocks()) - UNWRAPPED_CONTRACT_OPERATIONS == set(CONTRACT_CLASSES)
    assert set(CONTRACT_METHODS) == set(CONTRACT_CLASSES)


def test_every_contract_parameter_is_accepted_by_the_client_method() -> None:
    sync_client = Klaracase("klc_your_token_here")
    async_client = AsyncKlaracase("klc_your_token_here")
    try:
        for heading, contract_params in contract_parameters().items():
            if heading in UNWRAPPED_CONTRACT_OPERATIONS:
                continue
            ignored = CONTRACT_IGNORED_PARAMS.get(heading, set())
            expected = contract_params - ignored
            target = CONTRACT_METHODS[heading]
            for client in (sync_client, async_client):
                sig = inspect.signature(_client_method(client, target))
                method_params = set(sig.parameters)
                missing = expected - method_params
                assert missing == set(), f"{heading} ({target}) missing {sorted(missing)}"
                unexpected = ignored & method_params
                assert unexpected == set(), (
                    f"{heading} ({target}) must not expose {sorted(unexpected)}"
                )
    finally:
        sync_client.close()


def test_decisions_get_passages_for_is_optional_despite_scribe_required_quirk() -> None:
    # Scribe marks `passages_for` as required in CONTRACT.md due to `passages_for.* => required`,
    # but on the server `passages_for` is strictly optional.
    sync_client = Klaracase("klc_your_token_here")
    async_client = AsyncKlaracase("klc_your_token_here")
    try:
        for client in (sync_client, async_client):
            param = inspect.signature(client.decisions.get).parameters["passages_for"]
            assert param.default is None
    finally:
        sync_client.close()


def test_every_response_class_has_an_example() -> None:
    declared = {
        cls
        for cls in vars(klaracase_types).values()
        if isinstance(cls, type) and issubclass(cls, Response) and cls is not Response
    }
    assert declared == set(EXAMPLE_CLASSES.values())
