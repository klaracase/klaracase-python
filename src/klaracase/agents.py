"""Tool definitions and a dispatcher, so an LLM agent can call Klaracase through this client.

There is no new dependency and no framework code. ``tool_definitions`` returns plain dicts in
the shape your provider wants. ``dispatch`` runs one tool call and returns compact JSON text for
the model. A Klaracase error comes back as ``{"error": {...}}`` text, not as an exception, so the
model can read it and decide what to do::

    from klaracase import Klaracase
    from klaracase.agents import dispatch, tool_definitions

    client = Klaracase()
    tools = tool_definitions(format="anthropic")
    # ... the model asks for a tool: name and arguments ...
    result_text = dispatch(client, name, arguments)

The tools match the Klaracase MCP tools of the same names. An agent should cite only what a tool
returned.
"""

from __future__ import annotations

import copy
import json
import typing
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal, cast

from .errors import (
    ConfigurationError,
    InsufficientCreditsError,
    KlaracaseError,
    RateLimitError,
    TokenLimitReachedError,
)
from .types import (
    Branch,
    CitedStatute,
    DecisionSort,
    DocumentType,
    NormJurisdiction,
    SearchMode,
    SearchType,
)
from .types import SearchJurisdiction as _SearchJurisdiction

if TYPE_CHECKING:
    from ._async import AsyncKlaracase
    from ._sync import Klaracase

__all__ = ["TOOL_NAMES", "adispatch", "dispatch", "tool_definitions"]

ToolFormat = Literal["anthropic", "openai", "json_schema"]

DEFAULT_GET_DECISION_MAX_CHARS = 4000
"""``get_decision`` returns at most this many characters of text unless the model asks for more."""

_DATE = "A date as YYYY-MM-DD."
_FINDING_KEYS = ("id", "canonical", "verdict", "raw_text", "start_offset", "end_offset")


def _enum(values: Any) -> list[Any]:
    return list(typing.get_args(values))


def _string(description: str) -> dict[str, Any]:
    return {"type": "string", "description": description}


def _integer(description: str, **limits: int) -> dict[str, Any]:
    return {"type": "integer", "description": description, **limits}


def _choice(description: str, literal: Any) -> dict[str, Any]:
    return {"type": "string", "enum": _enum(literal), "description": description}


_COURT_FILTERS: dict[str, Any] = {
    "court": _string("Court filter on the court name, for example BGH."),
    "branch": _choice(
        "Court branch (Gerichtsbarkeit). It names the court jurisdiction, not the legal subject. "
        "patent covers the Bundespatentgericht and the EPO Boards of Appeal.",
        Branch,
    ),
    "document_type": _choice("Restrict to one document type.", DocumentType),
    "cited_norm": _string("Only decisions that cite this norm, for example '§ 906 BGB'."),
    "cited_statutes": {
        "type": "array",
        "maxItems": 8,
        "items": {"type": "string", "enum": _enum(CitedStatute)},
        "description": "Only decisions that cite any section of these statutes (up to 8).",
    },
    "date_from": _string(f"Earliest decision date, inclusive. {_DATE}"),
    "date_to": _string(f"Latest decision date, inclusive. {_DATE}"),
    "mode": _choice("Retrieval mode. hybrid is the default. keyword needs all terms.", SearchMode),
    "bridge": {
        "type": "boolean",
        "description": "Let the server add legal-register terms to the query. Default true.",
    },
}


@dataclass(frozen=True, slots=True)
class _Tool:
    name: str
    description: str
    target: str
    properties: dict[str, Any]
    required: tuple[str, ...]

    def input_schema(self) -> dict[str, Any]:
        schema: dict[str, Any] = {
            "type": "object",
            "properties": copy.deepcopy(self.properties),
            "additionalProperties": False,
        }
        if self.required:
            schema["required"] = list(self.required)
        return schema


_TOOLS: tuple[_Tool, ...] = (
    _Tool(
        name="search_decisions",
        description=(
            "Search German court decisions. Write the query as German legal concepts, for "
            "example 'Widerrufsrecht Fernabsatzvertrag Wertersatz Verbraucher'. Returns rows "
            "with an id, the Aktenzeichen, court, date and text snippets. Use the id with "
            "get_decision. Costs 1 credit."
        ),
        target="decisions.search",
        properties={
            "query": _string("The search query, 2 to 500 characters."),
            **_COURT_FILTERS,
            "spruchkoerper": _string(
                "Chamber or senate filter (Spruchkörper), up to 120 characters, for example "
                "'VIII. Zivilsenat'."
            ),
            "area": _string(
                "Legal subject area filter (Rechtsgebiet), up to 120 characters, for example "
                "'Mietrecht'."
            ),
            "sort": _choice(
                "Result ordering: relevance (default) or most_cited.",
                DecisionSort,
            ),
            "limit": _integer("Most results to return. Default and maximum 20.", minimum=1),
            "page": _integer("Page number, 1 to 10.", minimum=1, maximum=10),
        },
        required=("query",),
    ),
    _Tool(
        name="cross_type_search",
        description=(
            "Search German statutes and court decisions together. The answer has two "
            "sections, laws and decisions. Use it when the question needs both the norm and "
            "the case law. Costs 1 credit."
        ),
        target="search",
        properties={
            "query": _string("The search query in German legal concepts, 2 to 500 characters."),
            "jurisdiction": _choice(
                "Narrows the laws section only: DE, EU or XI (international).", _SearchJurisdiction
            ),
            **_COURT_FILTERS,
            "limit": _integer("Most results per section. Default 5, maximum 10.", minimum=1),
            "types": {
                "type": "array",
                "items": {"type": "string", "enum": _enum(SearchType)},
                "description": "Sections to search. Default all three.",
            },
        },
        required=("query",),
    ),
    _Tool(
        name="get_decision",
        description=(
            "Read the text of one German court decision. The id is an id from a search, an "
            "Aktenzeichen, an ECLI, or an official reporter citation (BVerfGE, corroborated "
            "BGHZ/BGHSt/BSGE/BAGE/BFHE/BVerwGE/BVerfGK). By default the text is cut to "
            f"{DEFAULT_GET_DECISION_MAX_CHARS} characters. Ask for a section, a range of "
            "Randnummern, passages_for claims, or raise max_chars, to read more. Costs 2 credits."
        ),
        target="decisions.get",
        properties={
            "id": _string(
                "A decision id from a search, an Aktenzeichen, an ECLI, or an official reporter "
                "citation (BVerfGE, corroborated BGHZ/BGHSt/BSGE/BAGE/BFHE/BVerwGE/BVerfGK)."
            ),
            "max_chars": _integer(
                f"Most characters of text. Default {DEFAULT_GET_DECISION_MAX_CHARS}, minimum 500.",
                minimum=500,
            ),
            "rn_from": _integer("First Randnummer to return.", minimum=1),
            "rn_to": _integer("Last Randnummer to return, inclusive.", minimum=1),
            "section": _string("One section: Tenor, Leitsatz, Tatbestand or Gründe."),
            "court": _string("Court short form, to tell apart equal Aktenzeichen."),
            "date": _string(f"Decision date, to tell apart equal Aktenzeichen. {_DATE}"),
            "passages_for": {
                "type": "array",
                "minItems": 1,
                "maxItems": 5,
                "items": {"type": "string", "minLength": 5, "maxLength": 500},
                "description": (
                    "Optional 1 to 5 claim strings (5 to 500 characters each) to locate top "
                    "verbatim passages with Randnummer/section anchors inside this decision."
                ),
            },
        },
        required=("id",),
    ),
    _Tool(
        name="get_norm",
        description=(
            "Read the text of one German federal, EU or interstate treaty (Staatsvertrag) norm "
            "by its citation, for example '§ 535 BGB', 'Art. 6 DSGVO' or '§ 4 GlüStV 2021'. "
            "Free within the daily statute allowance."
        ),
        target="norms.get",
        properties={
            "reference": _string("The norm citation, for example '§ 535 BGB'."),
            "jurisdiction": _choice(
                "DE or EU. Only used when the abbreviation is ambiguous.", NormJurisdiction
            ),
            "as_of": _string(f"Optional date for the norm version. {_DATE}"),
        },
        required=("reference",),
    ),
    _Tool(
        name="check_citations",
        description=(
            "Check the court-decision and statute citations in a German legal text against the "
            "Klaracase corpus. Pass text, or the document_id of a ready upload, not both. "
            "Returns one verdict per citation. A not_found verdict means the citation was not "
            "found in the corpus; it is not a claim that the citation is fabricated. Check "
            "such a citation by hand. A verified_corpus verdict shows that the citation exists, "
            "not that a quote or a legal claim is correct. Costs at least 5 credits."
        ),
        target="citation_checks.create",
        properties={
            "text": _string("The German legal text, 50 to 20000 characters."),
            "document_id": _string("The id of an upload with status ready."),
            "reference_date": _string(f"Optional date of the text, for statute citations. {_DATE}"),
            "issue_seal": {
                "type": "boolean",
                "description": (
                    "Optional (default false). Set true to issue a zero-PII verify.klaracase.de "
                    "verification seal at 0 extra credits."
                ),
            },
            "project_id": _string(
                "Optional workspace project UUID to link this citation check run to."
            ),
        },
        required=(),
    ),
    _Tool(
        name="get_guidance",
        description=(
            "Read one German administrative guidance text by its citation, for example a BMF "
            "letter or 'R 4.5 EStR'. Costs 1 credit."
        ),
        target="guidance.get",
        properties={
            "reference": _string(
                "The guidance citation, for example a BMF letter or 'R 4.5 EStR'."
            ),
            "section": _string(
                "Optional anchor inside a set, for example 'R 4.5' or 'Abschn. 3.1'."
            ),
            "max_chars": _integer(
                "Maximum characters of text to return. Default 40000, minimum 500.",
                minimum=500,
            ),
        },
        required=("reference",),
    ),
    _Tool(
        name="create_research_room",
        description=(
            "Create a research room or request a preview on a legal question. Call first with "
            "confirmed false for a preview of counts, what was dropped and the price. Call again "
            "with confirmed true only after the user agrees to the preview."
        ),
        target="research_rooms.create",
        properties={
            "question": _string("The user's question the room answers, 3 to 500 characters."),
            "sources": {
                "type": "array",
                "items": {"type": "string"},
                "description": "1 to 40 sources of the room: decisions, norms and guidance texts.",
            },
            "name": _string("Optional title typed for the room."),
            "connections": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "from": _string("One of the sources as passed."),
                        "to": _string("Another source as passed."),
                        "kind": _string(
                            "cites, follows, departs_from, same_line, applies_norm or cites_norm."
                        ),
                        "reason_code": _string("Optional reason code."),
                    },
                    "required": ["from", "to", "kind"],
                },
                "description": "At most 120 connections you found meaningful.",
            },
            "order": _string("How the room orders its sources: time, court or group."),
            "groups": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "id": _string("A short slug for the group."),
                        "lead": _string("The leading member source."),
                        "members": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Sources of the room.",
                        },
                    },
                    "required": ["id", "members"],
                },
                "description": "Optional lines of case law, at most 12.",
            },
            "curate": _string("passed (default) or auto."),
            "confirmed": {
                "type": "boolean",
                "description": "false (default) for a preview; true to store the room.",
            },
            "project_id": _string("Optional workspace project UUID to link this room to."),
        },
        required=("question",),
    ),
    _Tool(
        name="lookup_tatbestand",
        description=(
            "Look up German traffic offence codes (TBNR), Regelsatz fines in EUR, FAER points, "
            "driving bans, probation categories and cited norms from the KBA Bundeseinheitlicher "
            "Tatbestandskatalog (BT-KAT-OWI). Pass tbnr or query, or both. Free (0 credits)."
        ),
        target="reference_values.search_tatbestandskatalog",
        properties={
            "tbnr": _string(
                "Optional 6-digit Tatbestandsnummer (TBNR), for example '137618'. "
                "Required when query is omitted."
            ),
            "query": _string(
                "Optional German keyword or norm search (2 to 200 characters), for example "
                "'Rotlicht' or '§ 23 StVO'. Required when tbnr is omitted."
            ),
            "as_of": _string(f"Optional date to read entries valid on that day. {_DATE}"),
            "limit": _integer(
                "Optional maximum entries to return (1 to 25, default 10).",
                minimum=1,
                maximum=25,
            ),
        },
        required=(),
    ),
)

_BY_NAME = {tool.name: tool for tool in _TOOLS}
TOOL_NAMES: tuple[str, ...] = tuple(_BY_NAME)
"""The names ``tool_definitions`` can return."""


def tool_definitions(
    names: Sequence[str] | None = None, *, format: ToolFormat = "json_schema"
) -> list[dict[str, Any]]:
    """Return tool definitions for an LLM provider.

    Args:
        names: Which tools. ``None`` returns all eight: ``search_decisions``,
            ``cross_type_search``, ``get_decision``, ``get_norm``, ``check_citations``,
            ``get_guidance``, ``create_research_room`` and ``lookup_tatbestand``.
        format: ``"anthropic"`` gives ``{"name", "description", "input_schema"}``. ``"openai"``
            gives ``{"type": "function", "function": {"name", "description", "parameters"}}``.
            ``"json_schema"`` gives ``{"name", "description", "parameters"}``.

    Returns:
        A new list of new dicts each time, so you may change them.

    Raises:
        ConfigurationError: A name is not a known tool, or the format is unknown.
    """
    chosen = _BY_NAME.values() if names is None else [_tool(name) for name in names]
    if format not in {"anthropic", "openai", "json_schema"}:
        raise ConfigurationError(
            f"Unknown format {format!r}. Use anthropic, openai or json_schema."
        )
    return [_definition(tool, format) for tool in chosen]


def _tool(name: str) -> _Tool:
    tool = _BY_NAME.get(name)
    if tool is None:
        raise ConfigurationError(f"Unknown tool {name!r}. Known tools: {', '.join(TOOL_NAMES)}.")
    return tool


def _definition(tool: _Tool, format: ToolFormat) -> dict[str, Any]:
    schema = tool.input_schema()
    if format == "anthropic":
        return {"name": tool.name, "description": tool.description, "input_schema": schema}
    if format == "openai":
        return {
            "type": "function",
            "function": {"name": tool.name, "description": tool.description, "parameters": schema},
        }
    return {"name": tool.name, "description": tool.description, "parameters": schema}


def dispatch(client: Klaracase, name: str, args: Mapping[str, Any] | str | None) -> str:
    """Run one tool call and return compact JSON text for the model.

    A :class:`~klaracase.KlaracaseError` comes back as
    ``{"error": {"code", "detail", "retry_after_seconds"}}``. So does a call with an unknown
    tool name or bad arguments. A 402 adds what a model needs to decide: ``reason`` for
    ``insufficient_credits``, and ``unit``, ``cap``, ``spent`` and ``resets_at`` for
    ``token_limit_reached``. Neither refusal is retried. The model should stop and tell its user.
    No URL is added: ``top_up_url`` and ``settings_url`` are for a human admin.
    ``get_decision`` cuts the text to 4000 characters unless the call sets ``max_chars``.

    Args:
        client: A :class:`~klaracase.Klaracase`.
        name: The tool name.
        args: The arguments as a mapping, or as JSON text (some providers send text).
    """
    prepared = _prepare(name, args)
    if isinstance(prepared, str):
        return prepared
    tool, kwargs = prepared
    try:
        result = _resolve(client, tool.target)(**kwargs)
    except KlaracaseError as error:
        return _error_text(error)
    return _render(tool, result)


async def adispatch(client: AsyncKlaracase, name: str, args: Mapping[str, Any] | str | None) -> str:
    """Run one tool call on an async client. Same as :func:`dispatch`, with ``await``."""
    prepared = _prepare(name, args)
    if isinstance(prepared, str):
        return prepared
    tool, kwargs = prepared
    try:
        result = await _resolve_async(client, tool.target)(**kwargs)
    except KlaracaseError as error:
        return _error_text(error)
    return _render(tool, result)


def _resolve(client: Klaracase, target: str) -> Callable[..., Any]:
    obj: Any = client
    for part in target.split("."):
        obj = getattr(obj, part)
    return cast("Callable[..., Any]", obj)


def _resolve_async(client: AsyncKlaracase, target: str) -> Callable[..., Awaitable[Any]]:
    obj: Any = client
    for part in target.split("."):
        obj = getattr(obj, part)
    return cast("Callable[..., Awaitable[Any]]", obj)


def _prepare(name: str, args: Mapping[str, Any] | str | None) -> tuple[_Tool, dict[str, Any]] | str:
    """Return the tool and its keyword arguments, or the error text for a bad call."""
    tool = _BY_NAME.get(name)
    if tool is None:
        return _error(
            "unknown_tool", f"Unknown tool {name!r}. Known tools: {', '.join(TOOL_NAMES)}."
        )
    parsed = _parse_args(args)
    if isinstance(parsed, str):
        return parsed
    unknown = sorted(set(parsed) - set(tool.properties))
    if unknown:
        allowed = ", ".join(tool.properties)
        return _error("invalid_arguments", f"Unknown argument {unknown}. Allowed: {allowed}.")
    missing = [key for key in tool.required if parsed.get(key) is None]
    if missing:
        return _error("invalid_arguments", f"Missing required argument {missing}.")
    kwargs = {key: value for key, value in parsed.items() if value is not None}
    if tool.name == "get_decision":
        kwargs.setdefault("max_chars", DEFAULT_GET_DECISION_MAX_CHARS)
    return tool, kwargs


def _parse_args(args: Mapping[str, Any] | str | None) -> dict[str, Any] | str:
    if args is None or args == "":
        return {}
    if isinstance(args, str):
        try:
            loaded = json.loads(args)
        except ValueError:
            return _error("invalid_arguments", "The arguments are not valid JSON.")
        if not isinstance(loaded, dict):
            return _error("invalid_arguments", "The arguments must be a JSON object.")
        return dict(typing.cast("dict[str, Any]", loaded))
    return dict(args)


def _render(tool: _Tool, result: Any) -> str:
    body: dict[str, Any] = result.to_dict()
    if tool.name == "check_citations":
        findings = typing.cast("list[Any]", body.get("findings") or [])
        reduced: dict[str, Any] = {
            "id": body.get("id"),
            "status": body.get("status"),
            "verdict_counts": body.get("verdict_counts"),
            "unique_citations": body.get("unique_citations"),
            "findings": [
                {key: cast("dict[str, Any]", finding).get(key) for key in _FINDING_KEYS}
                for finding in findings
                if isinstance(finding, dict)
            ],
        }
        if "verification_seal" in body:
            reduced["verification_seal"] = body["verification_seal"]
        return _compact(reduced)
    body.pop("api_version", None)
    body.pop("changelog_url", None)
    return _compact(body)


def _error_text(error: KlaracaseError) -> str:
    wait = error.retry_after_seconds if isinstance(error, RateLimitError) else None
    return _error(error.code, error.detail or error.message, wait, _refusal_members(error))


def _refusal_members(error: KlaracaseError) -> dict[str, Any]:
    """The extra members of a 402 that a model needs to decide, and no URL.

    ``top_up_url`` and ``settings_url`` are for a human organization admin. They never go into
    the output, so a model has nothing to open. The ``detail`` is the server's own text.
    """
    members: dict[str, Any] = {}
    if isinstance(error, TokenLimitReachedError):
        members["unit"] = error.unit
        members["cap"] = error.cap
        members["spent"] = error.spent
        members["resets_at"] = error.resets_at_raw
    elif isinstance(error, InsufficientCreditsError):
        members["reason"] = error.reason
    return {key: value for key, value in members.items() if value is not None}


def _error(
    code: str | None,
    detail: str,
    retry_after_seconds: float | None = None,
    members: Mapping[str, Any] | None = None,
) -> str:
    payload = {
        "code": code,
        "detail": detail,
        "retry_after_seconds": retry_after_seconds,
        **(members or {}),
    }
    return _compact({"error": payload})


def _compact(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
