"""Deterministic graph construction for source entities and call relationships."""
from __future__ import annotations

import networkx as nx

from .ast_analyzer import FileAnalysis
from .symbol_resolver import Resolution, resolve_calls, resolve_named_handler


def build_graph(analyses: list[FileAnalysis]) -> tuple[nx.DiGraph, list[Resolution]]:
    """Build caller-to-callee graph; unresolved calls point to explicit unresolved nodes."""
    graph = nx.DiGraph()
    for analysis in analyses:
        for cls in analysis.classes:
            graph.add_node(cls.id, **{
                "id": cls.id, "name": cls.name, "entity_type": "class",
                "file_path": cls.file_path, "start_line": cls.start_line,
                "end_line": cls.end_line, "language": cls.language,
                "metadata": {"bases": cls.bases, "methods": cls.methods},
            })
        for fn in analysis.functions:
            graph.add_node(fn.id, **{
                "id": fn.id, "name": fn.name, "qualified_name": fn.qualified_name,
                "entity_type": "function", "function_type": fn.function_type,
                "file_path": fn.file_path, "start_line": fn.start_line,
                "end_line": fn.end_line, "language": fn.language,
                "source": fn.source, "metadata": {
                    "parameters": fn.parameters, "return_annotation": fn.return_annotation,
                    "parent_class": fn.parent_class, "visibility": fn.visibility,
                },
            })
            if fn.parent_class:
                class_id = f"{fn.file_path}::{fn.parent_class}"
                if graph.has_node(class_id):
                    graph.add_edge(class_id, fn.id, relationship="has_method", confidence="exact")

    resolutions = resolve_calls(analyses)
    functions_by_id = {fn.id: fn for analysis in analyses for fn in analysis.functions}
    for resolution in resolutions:
        call = resolution.call
        if resolution.target_id:
            graph.add_edge(call.caller_id, resolution.target_id,
                           relationship="calls", confidence=resolution.confidence,
                           call_type=call.call_type, call_site={"file_path": call.file_path, "line": call.line},
                           symbol=call.called_symbol)
        else:
            unresolved_id = f"unresolved::{call.file_path}:{call.line}:{call.called_symbol}"
            if not graph.has_node(unresolved_id):
                caller = functions_by_id.get(call.caller_id)
                graph.add_node(unresolved_id, **{
                    "id": unresolved_id, "name": call.called_symbol,
                    "entity_type": "unresolved", "file_path": call.file_path,
                    "start_line": call.line, "end_line": call.line,
                    "language": caller.language if caller else "unknown",
                    "metadata": {"reason": resolution.reason},
                })
            graph.add_edge(call.caller_id, unresolved_id,
                           relationship="calls", confidence="unresolved",
                           call_type=call.call_type,
                           call_site={"file_path": call.file_path, "line": call.line},
                           symbol=call.called_symbol)

    # Inheritance relationships are explicit graph edges when the base is local and unique.
    all_classes = [cls for analysis in analyses for cls in analysis.classes]
    for analysis in analyses:
        for cls in analysis.classes:
            for base in cls.bases:
                candidates = [other for other in all_classes if other.name == base]
                if len(candidates) == 1:
                    graph.add_edge(cls.id, candidates[0].id, relationship="inherits", confidence="high")

    # Endpoint nodes are confirmed route declarations. Edges point to handlers.
    for analysis in analyses:
        for endpoint in analysis.endpoints:
            graph.add_node(endpoint.id, **{
                "id": endpoint.id,
                "name": f"{endpoint.method} {endpoint.route}",
                "entity_type": "api_endpoint", "file_path": endpoint.file_path,
                "start_line": endpoint.line, "end_line": endpoint.line,
                "language": endpoint.language,
                "metadata": {"method": endpoint.method, "route": endpoint.route,
                             "handler_name": endpoint.handler_name,
                             "entry_point_certainty": "confirmed"},
            })
            handler = resolve_named_handler(endpoint.handler_name, endpoint.file_path, analyses)
            if handler:
                graph.add_edge(endpoint.id, handler.id, relationship="routes_to", confidence="exact")

    return graph, resolutions
