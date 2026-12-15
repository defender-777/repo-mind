"""Natural-language symbol matching and bounded static call-graph path tracing."""
from __future__ import annotations

import re
from typing import Any

import networkx as nx


_TOKEN_ALIASES = {
    "auth": "authentication", "authenticate": "authentication", "authenticated": "authentication",
    "registration": "registration", "register": "registration", "registered": "registration",
    "payment": "payment", "payments": "payment", "pay": "payment", "paid": "payment",
    "orders": "order", "ordering": "order", "placed": "order", "placement": "order",
    "signin": "login", "sign-in": "login", "log-in": "login", "logging": "login",
}


def _tokens(value: str) -> set[str]:
    """Split identifiers and normalize common workflow synonyms deterministically."""
    raw = re.findall(r"[A-Za-z0-9_./-]+", value.lower())
    expanded = set()
    for token in raw:
        expanded.add(token)
        pieces = re.split(r"[_./-]+", token)
        expanded.update(piece for piece in pieces if len(piece) > 1)
    return expanded | {_TOKEN_ALIASES[token] for token in expanded if token in _TOKEN_ALIASES}


def _node_search_text(attrs: dict[str, Any]) -> str:
    metadata = attrs.get("metadata", {})
    return " ".join(str(value) for value in (
        attrs.get("name", ""), attrs.get("qualified_name", ""), attrs.get("file_path", ""),
        metadata.get("route", ""), metadata.get("handler_name", ""),
    )).lower()


def rank_candidates(graph: nx.DiGraph, question: str, selected_function: str | None = None) -> list[dict[str, Any]]:
    """Rank real graph entities using deterministic exact and token overlap signals."""
    query = question.strip().lower()
    query_tokens = _tokens(query)
    ranked = []
    for node_id, attrs in graph.nodes(data=True):
        kind = attrs.get("entity_type")
        if kind not in {"function", "api_endpoint"}:
            continue
        search = _node_search_text(attrs)
        name = str(attrs.get("name", "")).lower()
        score = 0.0
        reasons = []
        if selected_function and (node_id == selected_function or attrs.get("name") == selected_function or attrs.get("qualified_name") == selected_function):
            score += 100
            reasons.append("explicit_function_selection")
        route = str(attrs.get("metadata", {}).get("route", "")).lower()
        method = str(attrs.get("metadata", {}).get("method", "")).lower()
        if route and route in query and (not method or method in query):
            score += 80
            reasons.append("exact_endpoint_match")
        if name and (name in query or query in name):
            score += 40
            reasons.append("exact_symbol_match")
        overlap = query_tokens.intersection(_tokens(search))
        score += 4 * len(overlap)
        if overlap:
            reasons.append("token_overlap")
        # A file/module token is useful, but less decisive than an exact symbol.
        path_tokens = _tokens(str(attrs.get("file_path", "")))
        score += 2 * len(query_tokens.intersection(path_tokens))
        if score > 0:
            ranked.append({
                "id": node_id, "name": attrs.get("name"), "entity_type": kind,
                "file_path": attrs.get("file_path"), "line": attrs.get("start_line"),
                "score": score, "matched_by": reasons,
            })
    if not ranked:
        ranked = [
            {
                "id": node_id, "name": attrs.get("name"), "entity_type": attrs.get("entity_type"),
                "file_path": attrs.get("file_path"), "line": attrs.get("start_line"),
                "score": 0, "matched_by": [],
            }
            for node_id, attrs in graph.nodes(data=True)
            if attrs.get("entity_type") in {"function", "api_endpoint"}
        ]
    return sorted(ranked, key=lambda item: (-item["score"], item["entity_type"] != "api_endpoint", item["file_path"] or "", item["line"] or 0, item["id"]))


def _bounded_paths(graph: nx.DiGraph, root: str, max_depth: int, max_paths: int) -> list[list[str]]:
    results: list[list[str]] = []

    def visit(current: str, path: list[str], visited: set[str], depth: int) -> None:
        if len(results) >= max_paths:
            return
        if depth >= max_depth:
            results.append(path)
            return
        successors = sorted(
            (target for target in graph.successors(current)
             if graph.edges[current, target].get("relationship") in {"calls", "routes_to"}),
            key=lambda target: (
                graph.edges[current, target].get("confidence") == "unresolved",
                graph.edges[current, target].get("call_site", {}).get(
                    "line", graph.nodes[target].get("start_line", 0)
                ),
                graph.nodes[target].get("file_path", ""),
                graph.nodes[target].get("start_line", 0),
                target,
            ),
        )
        successors = [target for target in successors if target not in visited]
        if not successors:
            results.append(path)
            return
        for target in successors:
            visit(target, path + [target], visited | {target}, depth + 1)
            if len(results) >= max_paths:
                return

    visit(root, [root], {root}, 0)
    return results


def trace_paths(
    graph: nx.DiGraph,
    question: str,
    *,
    selected_function: str | None = None,
    entry_point_id: str | None = None,
    max_depth: int = 8,
    max_paths: int = 5,
) -> dict[str, Any]:
    """Select relevant real symbols and enumerate bounded simple call paths."""
    ranked = rank_candidates(graph, question, selected_function)
    explicit_entry = graph.has_node(entry_point_id) if entry_point_id else False
    if explicit_entry:
        roots = [entry_point_id]
        needs_selection = False
    elif not ranked or ranked[0]["score"] == 0:
        roots = []
        needs_selection = True
    else:
        top_score = ranked[0]["score"]
        top = [item for item in ranked if item["score"] == top_score]
        # Use the top three equal/relevant candidates, rather than guessing one.
        roots = [item["id"] for item in top[:3]]
        needs_selection = len(top) > 1 and top_score < 40
    paths: list[list[str]] = []
    seen: set[tuple[str, ...]] = set()
    for root in roots:
        for path in _bounded_paths(graph, root, max_depth, max_paths):
            key = tuple(path)
            if key not in seen:
                seen.add(key)
                paths.append(path)
            if len(paths) >= max_paths:
                break
        if len(paths) >= max_paths:
            break
    path_rows = []
    for path in paths:
        steps = []
        for number, node_id in enumerate(path, start=1):
            attrs = graph.nodes[node_id]
            prior = path[number - 2] if number > 1 else None
            relationship = graph.edges[prior, node_id].get("relationship") if prior else "entry"
            edge_confidence = graph.edges[prior, node_id].get("confidence") if prior else "exact"
            steps.append({
                "sequence": number,
                "symbol_id": node_id,
                "name": attrs.get("name", node_id),
                "qualified_name": attrs.get("qualified_name"),
                "entity_type": attrs.get("entity_type", "function"),
                "file_path": attrs.get("file_path"),
                "start_line": attrs.get("start_line"),
                "end_line": attrs.get("end_line"),
                "language": attrs.get("language"),
                "relationship_to_previous": relationship,
                "resolution_confidence": edge_confidence,
                "source": attrs.get("source", ""),
                "metadata": attrs.get("metadata", {}),
            })
        path_rows.append({"steps": steps, "node_ids": path})
    matched_ids = {node_id for path in paths for node_id in path}
    sub_nodes = [dict(graph.nodes[node], id=node) for node in sorted(matched_ids)]
    sub_edges = []
    for source, target, attrs in graph.edges(data=True):
        if source in matched_ids and target in matched_ids and attrs.get("relationship") in {"calls", "routes_to"}:
            sub_edges.append({"source": source, "target": target, **attrs})
    return {
        "paths": path_rows,
        "nodes": sub_nodes,
        "edges": sub_edges,
        "candidates": ranked[:10],
        "needs_selection": needs_selection,
        "graph_complete": not any(item.get("entity_type") == "unresolved" for item in sub_nodes),
    }
