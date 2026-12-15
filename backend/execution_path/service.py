"""Reusable, bounded execution-path indexing and trace orchestration."""
from __future__ import annotations

import hashlib
import logging
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, Mapping

import networkx as nx

from .ast_analyzer import FileAnalysis, analyze_source
from .entrypoint_detector import detect_entry_points
from .graph_builder import build_graph
from .path_tracer import trace_paths
from .source_discovery import discover_sources
from .symbol_resolver import Resolution

logger = logging.getLogger(__name__)
CACHE_LIMIT = 8


@dataclass
class RepositoryIndex:
    repository_id: str
    fingerprint: str
    analyses: list[FileAnalysis]
    skipped_files: list[dict[str, str]]
    graph: nx.DiGraph
    resolutions: list[Resolution]
    entry_points: list[dict[str, Any]]

    def status(self) -> dict[str, Any]:
        return {
            "fingerprint": self.fingerprint,
            "files_scanned": len(self.analyses) + len(self.skipped_files),
            "files_parsed": sum(a.parse_status in {"parsed", "partial"} for a in self.analyses),
            "files": [
                {"file_path": analysis.source.path, "language": analysis.source.language,
                 "size_bytes": analysis.source.size_bytes, "total_lines": analysis.source.total_lines,
                 "parsing_status": analysis.parse_status,
                 "extracted_at": analysis.source.extracted_at}
                for analysis in self.analyses
            ],
            "parse_failures": [
                {"file_path": a.source.path, "status": a.parse_status, "error": a.parse_error}
                for a in self.analyses if a.parse_status == "failed" or a.has_parse_errors
            ],
            "functions": sum(len(a.functions) for a in self.analyses),
            "classes": sum(len(a.classes) for a in self.analyses),
            "endpoints": sum(len(a.endpoints) for a in self.analyses),
            "call_sites": sum(len(a.calls) for a in self.analyses),
            "unresolved_calls": sum(not item.target_id for item in self.resolutions),
            "skipped_files": self.skipped_files,
        }


_CACHE: OrderedDict[str, RepositoryIndex] = OrderedDict()


def _fingerprint(repository_id: str, file_contents: Mapping[str, str], file_tree: list[str] | None) -> str:
    digest = hashlib.sha256()
    digest.update(repository_id.strip().encode("utf-8", errors="replace"))
    digest.update(b"\0")
    for path in sorted(file_contents):
        digest.update(path.encode("utf-8", errors="replace"))
        digest.update(b"\0")
        digest.update(str(file_contents[path]).encode("utf-8", errors="replace"))
        digest.update(b"\0")
    for path in sorted(file_tree or []):
        digest.update(path.encode("utf-8", errors="replace"))
        digest.update(b"\0")
    return digest.hexdigest()


def index_repository(repository_id: str, file_contents: Mapping[str, str], file_tree: list[str] | None = None) -> RepositoryIndex:
    """Index a bounded in-memory snapshot, reusing a content-addressed cache."""
    fingerprint = _fingerprint(repository_id, file_contents, file_tree)
    cached = _CACHE.get(fingerprint)
    if cached:
        _CACHE.move_to_end(fingerprint)
        return cached
    logger.info("Execution-path indexing started")
    source_files, skipped = discover_sources(file_contents, file_tree)
    analyses = [analyze_source(source) for source in source_files]
    graph, resolutions = build_graph(analyses)
    entries = detect_entry_points(analyses)
    # Add detected startup entry nodes without affecting call direction.
    for entry in entries:
        if entry["id"] in graph:
            continue
        handler_id = entry.get("handler_id")
        graph.add_node(entry["id"], **{
            "id": entry["id"], "name": entry["name"], "entity_type": "entry_point",
            "file_path": entry["file_path"], "start_line": entry["line"],
            "end_line": entry["line"], "language": "python",
            "metadata": {"entry_point_type": entry["entry_point_type"], "certainty": entry["certainty"]},
        })
        if handler_id and graph.has_node(handler_id):
            graph.add_edge(entry["id"], handler_id, relationship="routes_to", confidence=entry["certainty"])
    result = RepositoryIndex(repository_id, fingerprint, analyses, skipped, graph, resolutions, entries)
    _CACHE[fingerprint] = result
    while len(_CACHE) > CACHE_LIMIT:
        _CACHE.popitem(last=False)
    logger.info("Execution-path graph completed: %d files, %d symbols, %d edges",
                len(analyses), graph.number_of_nodes(), graph.number_of_edges())
    return result


def analyze_question(
    index: RepositoryIndex,
    question: str,
    *,
    selected_function: str | None = None,
    entry_point_id: str | None = None,
    max_depth: int = 8,
    max_paths: int = 5,
) -> dict[str, Any]:
    """Return deterministic paths and bounded source references for a question."""
    traced = trace_paths(index.graph, question, selected_function=selected_function,
                         entry_point_id=entry_point_id, max_depth=max_depth, max_paths=max_paths)
    steps = [step for path in traced["paths"] for step in path["steps"]]
    functions = [step for step in steps if step["entity_type"] == "function"]
    files = sorted({step["file_path"] for step in steps if step.get("file_path")})
    limitations = [
        "This result is static analysis of source files included in the loaded repository snapshot; it does not guarantee runtime behavior.",
        "Dynamic dispatch, reflection, dependency injection, framework middleware, and runtime-selected branches may not be represented.",
    ]
    if index.skipped_files:
        limitations.append(f"{len(index.skipped_files)} source files were omitted by discovery or snapshot size limits.")
    if any(a.parse_status != "parsed" or a.has_parse_errors for a in index.analyses):
        limitations.append("One or more source files had parser errors; analysis may be incomplete.")
    unresolved_count = sum(1 for node in traced["nodes"] if node.get("entity_type") == "unresolved")
    if unresolved_count:
        limitations.append(f"{unresolved_count} unresolved call(s) appear in the displayed graph and were not connected to guessed definitions.")
    name = functions[0]["name"] if functions else (steps[0]["name"] if steps else "No matching workflow")
    return {
        "success": True,
        "workflow": {
            "name": name,
            "entry_point": steps[0]["name"] if steps else None,
            "total_functions": len({step["symbol_id"] for step in functions}),
            "total_files": len(files),
            "traversal_depth": max((len(path["steps"]) - 1 for path in traced["paths"]), default=0),
            "graph_complete": traced["graph_complete"],
            "needs_selection": traced["needs_selection"],
        },
        "execution_paths": traced["paths"],
        "nodes": traced["nodes"],
        "edges": traced["edges"],
        "candidates": traced["candidates"],
        "entry_points": index.entry_points,
        "explanation": {
            "overview": f"Static call-graph results for {question.strip()!r}. Relationships are derived from Tree-sitter syntax and conservative symbol resolution.",
            "text": None,
            "provider": None,
        },
        "limitations": limitations,
        "index_status": index.status(),
    }


def lookup_repository(repository_id: str) -> RepositoryIndex | None:
    """Return the most recently cached index for this repository identifier."""
    for fingerprint in reversed(_CACHE):
        candidate = _CACHE[fingerprint]
        if candidate.repository_id == repository_id:
            _CACHE.move_to_end(fingerprint)
            return candidate
    return None
