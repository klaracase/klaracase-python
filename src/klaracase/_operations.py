"""Builders for the Klaracase REST API operations.

Each function validates its arguments, encodes path parameters and returns an ``Operation``.
Sync and async resources both call these, so the wire format is written once.
"""

from __future__ import annotations

import datetime
import mimetypes
import os
import typing
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, BinaryIO

from ._core import Operation, client_validation_error, query_pairs, quote_segment
from .types import (
    Branch,
    CitationCheck,
    CitationCheckDocument,
    CitationDepth,
    CitationDirection,
    CitedStatute,
    CorpusCoverage,
    CorpusFacets,
    CrossTypeSearch,
    Datapackage,
    Decision,
    DecisionCitations,
    DecisionSearch,
    DecisionSort,
    DocumentType,
    FacetField,
    FacetType,
    Guidance,
    Norm,
    NormJurisdiction,
    ResearchRoom,
    Response,
    SearchJurisdiction,
    SearchMode,
    SearchType,
    TatbestandskatalogEntryResponse,
    TatbestandskatalogSearch,
)


def iso_date(name: str, value: str | datetime.date | None) -> str | None:
    """Return a date argument as ``YYYY-MM-DD``. A ``datetime`` loses its time of day."""
    if value is None or isinstance(value, str):
        return value
    if isinstance(value, datetime.datetime):
        return value.date().isoformat()
    if isinstance(value, datetime.date):  # pyright: ignore[reportUnnecessaryIsInstance]
        return value.isoformat()
    raise client_validation_error(f"{name} must be a string (YYYY-MM-DD) or a date.")


MAX_SEARCH_PAGES = 10
MAX_CITATION_PAGES = 20
MAX_PASSAGES_FOR_CLAIMS = 5
MIN_PASSAGES_FOR_CLAIM_CHARS = 5
MAX_PASSAGES_FOR_CLAIM_CHARS = 500
MAX_FILTER_STRING_CHARS = 120
_DECISION_SORTS = frozenset(typing.get_args(DecisionSort))
_FACET_FIELDS = frozenset(typing.get_args(FacetField))
_FACET_TYPES = frozenset(typing.get_args(FacetType))


def _checked_optional_str(name: str, value: str | None, *, max_length: int) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):  # pyright: ignore[reportUnnecessaryIsInstance]
        raise client_validation_error(f"{name} must be a string.")
    if len(value) > max_length:
        raise client_validation_error(f"{name} must be at most {max_length} characters.")
    return value


def _checked_passages_for(value: Sequence[str] | None) -> list[str] | None:
    if value is None:
        return None
    if isinstance(value, str):
        raise client_validation_error("passages_for must be a list of strings, not one string.")
    claims = list(value)
    if not (1 <= len(claims) <= MAX_PASSAGES_FOR_CLAIMS):
        raise client_validation_error(
            f"passages_for must contain between 1 and {MAX_PASSAGES_FOR_CLAIMS} claim strings."
        )
    for claim in claims:
        if not isinstance(claim, str) or not (  # pyright: ignore[reportUnnecessaryIsInstance]
            MIN_PASSAGES_FOR_CLAIM_CHARS <= len(claim) <= MAX_PASSAGES_FOR_CLAIM_CHARS
        ):
            raise client_validation_error(
                f"Each claim in passages_for must be a string of "
                f"{MIN_PASSAGES_FOR_CLAIM_CHARS} to {MAX_PASSAGES_FOR_CLAIM_CHARS} characters."
            )
    return claims


def checked_max_pages(max_pages: int, cap: int) -> int:
    """Validate ``max_pages`` and cap it at what the API serves (``cap`` pages)."""
    if isinstance(max_pages, bool) or not isinstance(max_pages, int) or max_pages < 1:  # pyright: ignore[reportUnnecessaryIsInstance]
        raise client_validation_error("max_pages must be an integer of 1 or more.")
    return min(max_pages, cap)


def checked_page_params(params: Mapping[str, Any]) -> None:
    if "page" in params:
        raise client_validation_error("Do not pass page to an iterator; it sets the page itself.")


def _string_list(name: str, value: Sequence[str] | None) -> Sequence[str] | None:
    if isinstance(value, str):
        raise client_validation_error(f"{name} must be a list of strings, not one string.")
    return value


def decisions_search(
    query: str,
    *,
    court: str | None,
    branch: Branch | None,
    spruchkoerper: str | None = None,
    area: str | None = None,
    sort: DecisionSort | None = None,
    document_type: DocumentType | None,
    cited_norm: str | None,
    cited_statutes: Sequence[CitedStatute | str] | None,
    date_from: str | datetime.date | None,
    date_to: str | datetime.date | None,
    mode: SearchMode | None,
    limit: int | None,
    page: int | None,
    bridge: bool | None,
) -> Operation[DecisionSearch]:
    if sort is not None and sort not in _DECISION_SORTS:
        raise client_validation_error("sort must be 'relevance' or 'most_cited'.")
    params = {
        "query": query,
        "court": court,
        "branch": branch,
        "spruchkoerper": _checked_optional_str(
            "spruchkoerper", spruchkoerper, max_length=MAX_FILTER_STRING_CHARS
        ),
        "area": _checked_optional_str("area", area, max_length=MAX_FILTER_STRING_CHARS),
        "sort": sort,
        "document_type": document_type,
        "cited_norm": cited_norm,
        "cited_statutes": _string_list("cited_statutes", cited_statutes),
        "date_from": iso_date("date_from", date_from),
        "date_to": iso_date("date_to", date_to),
        "mode": mode,
        "limit": limit,
        "page": page,
        "bridge": bridge,
    }
    return Operation("GET", "/decisions/search", DecisionSearch, query=query_pairs(params))


def cross_type_search(
    query: str,
    *,
    jurisdiction: SearchJurisdiction | None,
    court: str | None,
    branch: Branch | None,
    date_from: str | datetime.date | None,
    date_to: str | datetime.date | None,
    mode: SearchMode | None,
    document_type: DocumentType | None,
    cited_norm: str | None,
    cited_statutes: Sequence[CitedStatute | str] | None,
    limit: int | None,
    bridge: bool | None,
    types: Sequence[SearchType | str] | None = None,
) -> Operation[CrossTypeSearch]:
    params = {
        "query": query,
        "jurisdiction": jurisdiction,
        "court": court,
        "branch": branch,
        "date_from": iso_date("date_from", date_from),
        "date_to": iso_date("date_to", date_to),
        "mode": mode,
        "document_type": document_type,
        "cited_norm": cited_norm,
        "cited_statutes": _string_list("cited_statutes", cited_statutes),
        "limit": limit,
        "bridge": bridge,
        "types": _string_list("types", types),
    }
    return Operation("GET", "/search", CrossTypeSearch, query=query_pairs(params))


def decision_get(
    id: str,
    *,
    max_chars: int | None,
    rn_from: int | None,
    rn_to: int | None,
    section: str | None,
    court: str | None,
    date: str | datetime.date | None,
    passages_for: Sequence[str] | None = None,
) -> Operation[Decision]:
    params = {
        "max_chars": max_chars,
        "rn_from": rn_from,
        "rn_to": rn_to,
        "section": section,
        "court": court,
        "date": iso_date("date", date),
        "passages_for": _checked_passages_for(passages_for),
    }
    return Operation("GET", f"/decisions/{quote_segment(id)}", Decision, query=query_pairs(params))


def decision_citations(
    id: str,
    *,
    direction: CitationDirection | None,
    depth: CitationDepth | None,
    court: str | None,
    date: str | datetime.date | None,
    page: int | None,
) -> Operation[DecisionCitations]:
    params = {
        "direction": direction,
        "depth": depth,
        "court": court,
        "date": iso_date("date", date),
        "page": page,
    }
    return Operation(
        "GET",
        f"/decisions/{quote_segment(id)}/citations",
        DecisionCitations,
        query=query_pairs(params),
    )


def norm_get(
    reference: str,
    *,
    jurisdiction: NormJurisdiction | None,
    as_of: str | datetime.date | None = None,
) -> Operation[Norm]:
    return Operation(
        "GET",
        f"/norms/{quote_segment(reference)}",
        Norm,
        query=query_pairs({"jurisdiction": jurisdiction, "as_of": iso_date("as_of", as_of)}),
    )


def guidance_get(
    reference: str,
    *,
    section: str | None = None,
    max_chars: int | None = None,
) -> Operation[Guidance]:
    return Operation(
        "GET",
        f"/guidance/{quote_segment(reference)}",
        Guidance,
        query=query_pairs({"section": section, "max_chars": max_chars}),
    )


def tatbestandskatalog_search(
    *,
    tbnr: str | None = None,
    query: str | None = None,
    as_of: str | datetime.date | None = None,
    limit: int | None = None,
) -> Operation[TatbestandskatalogSearch]:
    return Operation(
        "GET",
        "/reference-values/tatbestandskatalog",
        TatbestandskatalogSearch,
        query=query_pairs(
            {
                "tbnr": tbnr,
                "query": query,
                "as_of": iso_date("as_of", as_of),
                "limit": limit,
            }
        ),
    )


def tatbestandskatalog_get(
    tbnr: str,
    *,
    as_of: str | datetime.date | None = None,
) -> Operation[TatbestandskatalogEntryResponse]:
    return Operation(
        "GET",
        f"/reference-values/tatbestandskatalog/{quote_segment(tbnr)}",
        TatbestandskatalogEntryResponse,
        query=query_pairs({"as_of": iso_date("as_of", as_of)}),
    )


def _normalize_connection(conn: Mapping[str, Any]) -> dict[str, Any]:
    c = dict(conn)
    if "from_" in c and "from" not in c:
        c["from"] = c.pop("from_")
    return c


def research_rooms_create(
    question: str,
    *,
    sources: Sequence[str] | None = None,
    name: str | None = None,
    connections: Sequence[Mapping[str, Any]] | None = None,
    order: str | None = None,
    groups: Sequence[Mapping[str, Any]] | None = None,
    curate: str | None = None,
    confirmed: bool | None = None,
    project_id: str | None = None,
) -> Operation[ResearchRoom]:
    body: dict[str, Any] = {"question": question}
    if sources is not None:
        body["sources"] = list(_string_list("sources", sources) or [])
    if name is not None:
        body["name"] = name
    if connections is not None:
        body["connections"] = [_normalize_connection(c) for c in connections]
    if order is not None:
        body["order"] = order
    if groups is not None:
        body["groups"] = [dict(g) for g in groups]
    if curate is not None:
        body["curate"] = curate
    if confirmed is not None:
        body["confirmed"] = confirmed
    if project_id is not None:
        body["project_id"] = project_id
    return Operation("POST", "/research-rooms", ResearchRoom, json_body=body)


def datapackage_create(
    ids: Sequence[str],
    *,
    include_citations: bool | None,
    full_text: bool | None,
    max_chars: int | None,
) -> Operation[Datapackage]:
    if isinstance(ids, str):
        raise client_validation_error("ids must be a list of decision ids, not one string.")
    body: dict[str, Any] = {"ids": list(ids)}
    for name, value in (
        ("include_citations", include_citations),
        ("full_text", full_text),
        ("max_chars", max_chars),
    ):
        if value is not None:
            body[name] = value
    return Operation("POST", "/datapackages", Datapackage, json_body=body)


def citation_check_create(
    *,
    text: str | None,
    document_id: str | None,
    reference_date: str | datetime.date | None,
    issue_seal: bool | None = None,
    project_id: str | None = None,
) -> Operation[CitationCheck]:
    if (text is None) == (document_id is None):
        raise client_validation_error("Pass exactly one of text or document_id.")
    body: dict[str, Any] = {}
    if text is not None:
        body["text"] = text
    if document_id is not None:
        body["document_id"] = document_id
    if reference_date is not None:
        body["reference_date"] = iso_date("reference_date", reference_date)
    if issue_seal is not None:
        body["issue_seal"] = issue_seal
    if project_id is not None:
        body["project_id"] = project_id
    return Operation("POST", "/citation-checks", CitationCheck, json_body=body)


def citation_check_get(run_id: str) -> Operation[CitationCheck]:
    return Operation("GET", f"/citation-checks/{quote_segment(run_id)}", CitationCheck)


def document_upload(
    data: bytes, *, filename: str, content_type: str
) -> Operation[CitationCheckDocument]:
    return Operation(
        "POST",
        "/citation-check-documents",
        CitationCheckDocument,
        files={"file": (filename, data, content_type)},
    )


def document_get(document_id: str) -> Operation[CitationCheckDocument]:
    return Operation(
        "GET",
        f"/citation-check-documents/{quote_segment(document_id)}",
        CitationCheckDocument,
    )


def corpus_coverage(
    *,
    branch: Branch | None,
    top: int | None,
    facet_field: FacetField | None = None,
    facet_type: FacetType | None = None,
    facet_norm: str | None = None,
    facet_prefix: str | None = None,
) -> Operation[CorpusCoverage]:
    if facet_field is not None and facet_field not in _FACET_FIELDS:
        raise client_validation_error(f"Unknown facet_field {facet_field!r}.")
    if facet_type is not None and facet_type not in _FACET_TYPES:
        raise client_validation_error("facet_type must be 'decision' or 'law'.")
    checked_norm = _checked_optional_str(
        "facet_norm", facet_norm, max_length=MAX_FILTER_STRING_CHARS
    )
    if facet_field == "cited_norms" and not checked_norm:
        raise client_validation_error('facet_norm is required when facet_field is "cited_norms".')
    # Do NOT trim facet_prefix: a trailing space is significant (e.g. "AG ").
    checked_prefix = _checked_optional_str(
        "facet_prefix", facet_prefix, max_length=MAX_FILTER_STRING_CHARS
    )
    return Operation(
        "GET",
        "/corpus/coverage",
        CorpusCoverage,
        query=query_pairs(
            {
                "branch": branch,
                "top": top,
                "facet_field": facet_field,
                "facet_type": facet_type,
                "facet_norm": checked_norm,
                "facet_prefix": checked_prefix,
            }
        ),
    )


def corpus_facets(
    field: FacetField,
    *,
    type: FacetType | None,
    norm: str | None,
    prefix: str | None,
) -> Operation[CorpusFacets]:
    return Operation(
        "GET",
        f"/corpus/facets/{quote_segment(field)}",
        CorpusFacets,
        query=query_pairs({"type": type, "norm": norm, "prefix": prefix}),
    )


UploadSource = Path | str | bytes | bytearray | memoryview | BinaryIO

_CONTENT_TYPES = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".md": "text/markdown",
    ".markdown": "text/markdown",
    ".txt": "text/plain",
}
DEFAULT_CONTENT_TYPE = "application/octet-stream"


def infer_content_type(filename: str) -> str:
    """Guess the media type from the file extension. The four upload formats are built in."""
    suffix = Path(filename).suffix.lower()
    if suffix in _CONTENT_TYPES:
        return _CONTENT_TYPES[suffix]
    return mimetypes.guess_type(filename)[0] or DEFAULT_CONTENT_TYPE


def upload_name(
    file: UploadSource, filename: str | None, content_type: str | None
) -> tuple[str, str]:
    """Return the file name and media type to send. Explicit arguments win, then the path."""
    name = filename
    if name is None and isinstance(file, (str, os.PathLike)):
        name = Path(file).name
    if name is None:
        handle_name = getattr(file, "name", None)
        if isinstance(handle_name, str):
            name = Path(handle_name).name
    if not name:
        raise client_validation_error("filename is required when file is bytes or has no name.")
    return name, content_type or infer_content_type(name)


def read_file(file: UploadSource) -> bytes:
    """Return the upload as bytes. A file object is read once, so a retry sends the same bytes."""
    if isinstance(file, (bytes, bytearray, memoryview)):
        return bytes(file)
    if isinstance(file, (str, os.PathLike)):
        return Path(file).read_bytes()
    data = file.read()
    if not isinstance(data, bytes):  # pyright: ignore[reportUnnecessaryIsInstance]
        raise client_validation_error("file must be a path, bytes or a binary file object.")
    return data


def raw_get(path: str, params: Mapping[str, Any] | None) -> Operation[Response]:
    """An escape hatch: ``GET`` any path below the base URL. The path is used as given."""
    return Operation("GET", _checked_path(path), Response, query=query_pairs(params or {}))


def raw_post(path: str, json: Mapping[str, Any] | None) -> Operation[Response]:
    """An escape hatch: ``POST`` JSON to any path below the base URL."""
    return Operation("POST", _checked_path(path), Response, json_body=json if json else {})


def _checked_path(path: str) -> str:
    if not path.startswith("/"):
        raise client_validation_error("path must start with '/', for example '/corpus/coverage'.")
    return path
