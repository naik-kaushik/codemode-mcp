"""Unit tests for Phase 2 schema compilation, rendering, and BM25 search."""

from __future__ import annotations

from mcp.types import Tool

from codemode_mcp.schema_index import SchemaIndex, estimate_tokens


def _tool(name: str, description: str, schema: dict, output_schema: dict | None = None) -> Tool:
    return Tool(
        name=name,
        description=description,
        inputSchema=schema,
        outputSchema=output_schema,
    )


def test_schema_compiler_handles_types_enums_defaults_required_and_arrays() -> None:
    tool = _tool(
        "widget_report",
        "Generate a widget report. Second sentence is omitted for compactness.",
        {
            "type": "object",
            "properties": {
                "widget_id": {"type": "string", "description": "Widget identifier."},
                "mode": {
                    "anyOf": [
                        {"type": "string", "enum": ["fast", "full"]},
                        {"type": "null"},
                    ],
                    "default": None,
                    "description": "Report mode.",
                },
                "limit": {"type": "integer", "default": 25, "description": "Max rows."},
                "ratio": {"type": "number", "default": 0.5},
                "verbose": {"type": "boolean", "default": False},
                "tags": {"type": "array", "items": {"type": "string"}},
                "payload": {"type": "object"},
            },
            "required": ["widget_id"],
        },
        {"properties": {"result": {"type": "array", "items": {"type": "object"}}}},
    )
    index = SchemaIndex([tool])
    stub = index.get("widget_report")
    assert stub is not None
    assert stub.signature == (
        "def widget_report("
        'widget_id: str, '
        'mode: Literal["fast", "full"] | None = None, '
        "limit: int = 25, "
        "ratio: float = 0.5, "
        "verbose: bool = False, "
        "tags: list[str] | None = None, "
        "payload: dict[str, Any] | None = None"
        ") -> list[dict[str, Any]]:"
    )
    assert "Generate a widget report." in stub.docstring
    assert "Second sentence" not in stub.docstring

    brief = stub.render("brief")
    full = stub.render("full")
    assert "Widget identifier." not in brief
    assert "Widget identifier." in full
    assert "Report mode." in full


def test_search_ranks_relevant_tools_respects_top_k_and_handles_empty_queries() -> None:
    tools = [
        _tool(
            "list_deals",
            "List full CRM deal records filtered by pipeline or stage.",
            {
                "type": "object",
                "properties": {
                    "pipeline": {"type": "string"},
                    "stage": {"type": "string"},
                },
            },
        ),
        _tool(
            "get_credit_usage",
            "Calculate credit consumption metrics for one workspace.",
            {
                "type": "object",
                "properties": {"workspace_id": {"type": "string"}},
                "required": ["workspace_id"],
            },
        ),
        _tool(
            "list_pipelines",
            "List configured sales pipelines.",
            {"type": "object", "properties": {}},
        ),
    ]
    index = SchemaIndex(tools)

    assert [s.name for s in index.search("credit quota")][0] == "get_credit_usage"
    assert index.search("credit quota", top_k=1)[0].name == "get_credit_usage"
    assert len(index.search("credit quota", top_k=1)) == 1
    assert index.search("") == []
    assert index.search("   ") == []
    assert index.search("zzzzunknownterm") == []
    assert index.search("credit", top_k=0) == []

    docs = index.get_tool_docs(["list_deals", "missing_tool"])
    assert [doc.name for doc in docs] == ["list_deals"]
    assert "def list_deals(" in index.format_tools(["list_deals"])
    rendered = index.render_results(index.search("credit quota"))
    assert estimate_tokens(rendered) < 500


def test_schema_compiler_edge_cases_and_empty_index() -> None:
    bare = _tool(
        "bare_tool",
        "",
        {"type": "object"},
        {"properties": {"result": {"type": "string"}}},
    )
    edge = _tool(
        "edge_tool",
        "Line one description\nwith a second line that keeps going " * 8 + 'ends with quote "',
        {
            "type": "object",
            "properties": {
                "zero": {"type": "integer", "default": 0},
                "empty": {"type": "string", "default": ""},
                "items": {"type": "array", "default": []},
                "config": {"type": "object", "default": {"a": True}},
                "mixed": {"anyOf": [{"type": "string"}, {"type": "integer"}]},
                "untyped": {},
                "req_nullable": {"anyOf": [{"type": "string"}, {"type": "null"}]},
            },
            "required": ["req_nullable"],
        },
    )
    index = SchemaIndex([bare, edge])

    bare_stub = index.get("bare_tool")
    assert bare_stub is not None
    assert bare_stub.signature == "def bare_tool() -> str:"
    assert bare_stub.docstring == ""
    assert bare_stub.render("brief") == "def bare_tool() -> str:"
    assert "(no description)" in bare_stub.render("full")

    edge_stub = index.get("edge_tool")
    assert edge_stub is not None
    assert "zero: int = 0" in edge_stub.signature
    assert 'empty: str = ""' in edge_stub.signature
    assert "items: list[Any] = []" in edge_stub.signature
    assert "config: dict[str, Any] = {'a': True}" in edge_stub.signature
    assert "mixed: str | int | None = None" in edge_stub.signature
    assert "untyped: Any | None = None" in edge_stub.signature
    assert "req_nullable: str | None" in edge_stub.signature
    assert "req_nullable: str | None =" not in edge_stub.signature
    assert "\n" not in edge_stub.docstring
    assert edge_stub.docstring.endswith("...")

    empty = SchemaIndex([])
    assert len(empty) == 0
    assert empty.search("anything") == []
    assert empty.format_tools() == ""
    assert empty.get("missing") is None


def test_search_does_not_return_verbose_raw_json_schema() -> None:
    tools = [
        _tool(
            f"tool_{i}",
            f"Tool number {i} for billing credit usage calculations and quota checks.",
            {
                "type": "object",
                "properties": {
                    f"param_{j}": {
                        "anyOf": [{"type": "string"}, {"type": "null"}],
                        "default": None,
                        "description": "Long parameter description " * 5,
                    }
                    for j in range(6)
                },
            },
        )
        for i in range(10)
    ]
    index = SchemaIndex(tools)
    output = index.render_results(index.search("credit quota", top_k=6))
    assert estimate_tokens(output) < 500
    assert "anyOf" not in output
    assert "Long parameter description" not in output
