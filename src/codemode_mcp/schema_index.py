"""Compile an upstream MCP server's ``tools/list`` into compact Python stubs.

The index is built dynamically from any MCP server's tool schemas (no hardcoded
tool names) and searched with BM25 over tool names, descriptions, and parameter
names. Discovery responses are compact typed Python signatures instead of raw
JSON Schema, keeping them tiny relative to a full ``tools/list`` payload.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from mcp import ClientSession
from mcp.types import Tool
from rank_bm25 import BM25Okapi

DetailLevel = Literal["brief", "full"]

_TOKEN_RE = re.compile(r"[A-Za-z0-9]+")
_STOP_WORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "for",
        "from",
        "in",
        "into",
        "is",
        "it",
        "of",
        "on",
        "one",
        "or",
        "that",
        "the",
        "their",
        "this",
        "to",
        "with",
    }
)

# Lightweight query expansion so natural-language phrasings reach the right tools
# even when the upstream description uses a different word.
_SYNONYMS: dict[str, tuple[str, ...]] = {
    "quota": ("credit", "credits", "limit", "usage"),
    "usage": ("credit", "credits", "consumption"),
    "stale": ("inactive", "old", "last_activity", "cutoff"),
    "revenue": ("value", "closed_won", "deal", "deals"),
    "overdue": ("unpaid", "invoice", "invoices"),
    "bug": ("issue", "issues"),
    "ticket": ("issue", "issues"),
    "pr": ("pull", "request", "requests"),
    "repo": ("repository", "repositories"),
    "summary": ("stats", "metrics", "summary"),
    "delete": ("close", "merge"),
}


def _stem(token: str) -> str:
    if len(token) > 3 and token.endswith("ies"):
        return token[:-3] + "y"
    if len(token) > 3 and token.endswith("s") and not token.endswith("ss"):
        return token[:-1]
    return token


def tokenize(text: str, *, expand: bool = False) -> list[str]:
    """Tokenize text into lowercase stemmed words, optionally expanding synonyms."""
    tokens: list[str] = []
    for raw in _TOKEN_RE.findall(text):
        # Split snake_case already handled by regex; lowercase + stem.
        token = _stem(raw.lower())
        if token and token not in _STOP_WORDS:
            tokens.append(token)
            if expand and token in _SYNONYMS:
                for synonym in _SYNONYMS[token]:
                    for sub_token in tokenize(synonym):
                        if sub_token not in tokens:
                            tokens.append(sub_token)
    return tokens


def _schema_type(prop: dict[str, Any]) -> tuple[str, bool]:
    """Return ``(python_type, nullable)`` for a JSON Schema property."""
    nullable = False
    variants: list[dict[str, Any]] = []
    if "anyOf" in prop:
        variants = [v for v in prop["anyOf"] if isinstance(v, dict)]
    elif "oneOf" in prop:
        variants = [v for v in prop["oneOf"] if isinstance(v, dict)]
    else:
        variants = [prop]

    non_null: list[dict[str, Any]] = []
    for variant in variants:
        if variant.get("type") == "null":
            nullable = True
        else:
            non_null.append(variant)
    if not non_null:
        return "Any", True

    if prop.get("type") == "null":
        return "Any", True

    rendered: list[str] = []
    for variant in non_null:
        if "enum" in variant and isinstance(variant["enum"], list):
            options = ", ".join(json.dumps(opt, ensure_ascii=False) for opt in variant["enum"])
            rendered.append(f"Literal[{options}]")
            continue
        vtype = variant.get("type")
        if isinstance(vtype, list):
            for sub in vtype:
                if sub == "null":
                    nullable = True
                else:
                    rendered.append(_primitive_type(sub, variant))
        else:
            rendered.append(_primitive_type(vtype, variant))
    # Preserve order while deduplicating.
    unique = list(dict.fromkeys(rendered))
    return " | ".join(unique) if unique else "Any", nullable


def _primitive_type(vtype: Any, schema: dict[str, Any]) -> str:
    if vtype == "string":
        return "str"
    if vtype == "integer":
        return "int"
    if vtype == "number":
        return "float"
    if vtype == "boolean":
        return "bool"
    if vtype == "array":
        items = schema.get("items")
        if isinstance(items, dict):
            inner, _ = _schema_type(items)
            return f"list[{inner}]"
        return "list[Any]"
    if vtype == "object":
        return "dict[str, Any]"
    if vtype == "null":
        return "None"
    if "enum" in schema and isinstance(schema["enum"], list):
        options = ", ".join(json.dumps(opt, ensure_ascii=False) for opt in schema["enum"])
        return f"Literal[{options}]"
    return "Any"


def _render_default(value: Any) -> str:
    """Render a JSON Schema default as a valid Python literal."""
    if value is None:
        return "None"
    if isinstance(value, bool):
        return "True" if value else "False"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    try:
        return repr(value)
    except (TypeError, ValueError):  # pragma: no cover - defensive
        return "None"


def _render_parameters(schema: dict[str, Any]) -> tuple[list[str], list[tuple[str, str]]]:
    """Render compact parameter declarations plus ``(name, description)`` docs."""
    properties = schema.get("properties") or {}
    required = set(schema.get("required") or [])
    if not isinstance(properties, dict):
        return [], []

    params: list[str] = []
    docs: list[tuple[str, str]] = []
    for name, prop in properties.items():
        if not isinstance(prop, dict):
            prop = {}
        py_type, nullable = _schema_type(prop)
        has_default = "default" in prop
        is_required = name in required
        if nullable and not py_type.endswith("| None"):
            py_type = f"{py_type} | None"
        if has_default:
            default = prop["default"]
            if default is None:
                declaration = f"{name}: {py_type if py_type.endswith('| None') else py_type + ' | None'} = None"
            else:
                declaration = f"{name}: {py_type} = {_render_default(default)}"
        elif is_required:
            declaration = f"{name}: {py_type}"
        else:
            optional_type = py_type if py_type.endswith("| None") else f"{py_type} | None"
            declaration = f"{name}: {optional_type} = None"
        params.append(declaration)
        description = prop.get("description")
        if isinstance(description, str) and description.strip():
            docs.append((name, description.strip().replace("\n", " ")))
    return params, docs


def _return_type(tool: Tool) -> str:
    output = getattr(tool, "outputSchema", None)
    if isinstance(output, dict):
        props = output.get("properties")
        if isinstance(props, dict) and "result" in props and isinstance(props["result"], dict):
            resolved, _ = _schema_type(props["result"])
            return resolved
    return "Any"


def _compact_description(description: str | None, *, max_chars: int = 180) -> str:
    """Collapse a tool description into a compact one-line docstring."""
    if not description:
        return ""
    text = " ".join(description.split()).strip()
    if not text:
        return ""
    # Prefer the first sentence, unless it is long; then fall back to a prefix.
    sentence = re.split(r"(?<=[.!?])\s+", text, maxsplit=1)[0]
    if len(sentence) <= max_chars:
        chosen = sentence
    else:
        clipped = text[: max_chars - 3].rsplit(" ", 1)[0].rstrip(",;: ")
        chosen = clipped + "..."
    chosen = chosen.replace("\\", "\\\\").replace('"""', '\\"\\"\\"')
    if chosen.endswith('"') and not chosen.endswith('\\"'):
        chosen = chosen[:-1] + '\\"'
    return chosen


@dataclass(frozen=True)
class ToolStub:
    """Compact, typed Python representation of one upstream MCP tool."""

    name: str
    signature: str
    docstring: str
    parameter_docs: tuple[tuple[str, str], ...] = ()
    schema: dict[str, Any] = field(default_factory=dict, repr=False, compare=False)
    parameters: tuple[str, ...] = ()

    def render(self, detail_level: DetailLevel = "brief") -> str:
        lines = [self.signature]
        if self.docstring:
            lines.append(f'    """{self.docstring}"""')
        elif detail_level == "full":
            lines.append('    """(no description)"""')
        if detail_level == "full" and self.parameter_docs:
            lines.append("")
            for name, description in self.parameter_docs:
                lines.append(f"    {name}: {description}")
        return "\n".join(lines)


class SchemaIndex:
    """BM25-searchable index of compact tool stubs compiled from ``tools/list``."""

    def __init__(self, tools: Sequence[Tool]) -> None:
        stubs: list[ToolStub] = []
        for tool in tools:
            schema = tool.inputSchema if isinstance(tool.inputSchema, dict) else {}
            params, param_docs = _render_parameters(schema)
            signature = f"def {tool.name}({', '.join(params)}) -> {_return_type(tool)}:"
            docstring = _compact_description(tool.description)
            stubs.append(
                ToolStub(
                    name=tool.name,
                    signature=signature,
                    docstring=docstring,
                    parameter_docs=tuple(param_docs),
                    schema=schema,
                    parameters=tuple(
                        name for name in (schema.get("properties") or {})
                    ),
                )
            )
        self._stubs: list[ToolStub] = stubs
        self._by_name: dict[str, ToolStub] = {stub.name: stub for stub in stubs}
        self._corpus: list[list[str]] = []
        for tool, stub in zip(tools, stubs, strict=True):
            param_names = " ".join(stub.parameters)
            document = f"{tool.name} {tool.name} {tool.description or ''} {param_names}"
            self._corpus.append(tokenize(document))
        # BM25Okapi cannot handle an empty corpus; keep None in that case.
        self._bm25 = BM25Okapi(self._corpus) if self._corpus else None

    @classmethod
    async def from_session(cls, session: ClientSession) -> SchemaIndex:
        result = await session.list_tools()
        return cls(result.tools)

    def __len__(self) -> int:
        return len(self._stubs)

    @property
    def tool_names(self) -> frozenset[str]:
        return frozenset(self._by_name)

    @property
    def stubs(self) -> tuple[ToolStub, ...]:
        return tuple(self._stubs)

    def get(self, name: str) -> ToolStub | None:
        return self._by_name.get(name)

    def search(
        self,
        query: str,
        top_k: int = 6,
        *,
        detail_level: DetailLevel = "brief",
    ) -> list[ToolStub]:
        """Return the ``top_k`` most relevant tool stubs for ``query``."""
        if top_k <= 0 or not self._stubs or self._bm25 is None:
            return []
        query_tokens = tokenize(query or "", expand=True)
        if not query_tokens:
            return []
        scores = list(self._bm25.get_scores(query_tokens))
        ranked = sorted(
            range(len(self._stubs)),
            key=lambda idx: (-scores[idx], self._stubs[idx].name),
        )
        results = [self._stubs[idx] for idx in ranked if scores[idx] > 0][:top_k]
        return results

    def render_results(
        self,
        stubs: Iterable[ToolStub],
        *,
        detail_level: DetailLevel = "brief",
    ) -> str:
        return "\n\n".join(stub.render(detail_level) for stub in stubs)

    def get_tool_docs(
        self,
        names: Sequence[str],
        *,
        detail_level: DetailLevel = "full",
    ) -> list[ToolStub]:
        """Return stubs for the named tools (unknown names are ignored)."""
        return [stub for name in names if (stub := self._by_name.get(name)) is not None]

    def format_tools(
        self,
        names: Sequence[str] | None = None,
        *,
        detail_level: DetailLevel = "full",
    ) -> str:
        stubs = (
            self._stubs
            if names is None
            else self.get_tool_docs(names, detail_level=detail_level)
        )
        return self.render_results(stubs, detail_level=detail_level)


def estimate_tokens(text: str) -> int:
    """Rough token estimate (~4 characters per token) for compactness checks."""
    return (len(text) + 3) // 4
