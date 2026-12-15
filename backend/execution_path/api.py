"""FastAPI routes for the Execution Path Explorer."""
from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field, model_validator

from execution_path.explanation_service import explain_trace
from execution_path.service import analyze_question, index_repository, lookup_repository
from execution_path.source_discovery import MAX_SOURCE_FILE_BYTES, MAX_SOURCE_FILES, MAX_TOTAL_SOURCE_BYTES

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/execution-path", tags=["Execution Path Explorer"])


class SnapshotRequest(BaseModel):
    repository_id: str = Field(min_length=1, max_length=512)
    file_tree: list[str] = Field(default_factory=list, max_length=50000)
    file_contents: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_snapshot_bounds(self):
        if len(self.file_contents) > MAX_SOURCE_FILES:
            raise ValueError(f"At most {MAX_SOURCE_FILES} source files may be submitted")
        total = 0
        for path, content in self.file_contents.items():
            if len(path) > 1024:
                raise ValueError("Source path exceeds the maximum length")
            if len(content.encode("utf-8", errors="replace")) > MAX_SOURCE_FILE_BYTES:
                raise ValueError(f"Source file exceeds {MAX_SOURCE_FILE_BYTES} bytes")
            total += len(content.encode("utf-8", errors="replace"))
            if total > MAX_TOTAL_SOURCE_BYTES:
                raise ValueError(f"Combined source content exceeds {MAX_TOTAL_SOURCE_BYTES} bytes")
        return self


class AnalyzeRequest(SnapshotRequest):
    question: str = Field(min_length=1, max_length=2000)
    selected_function: str | None = Field(default=None, max_length=1024)
    entry_point_id: str | None = Field(default=None, max_length=2048)
    max_depth: int = Field(default=8, ge=1, le=12)
    max_paths: int = Field(default=5, ge=1, le=10)
    include_ai_explanation: bool = False

    @model_validator(mode="after")
    def validate_question(self):
        if not self.question.strip():
            raise ValueError("Question cannot be empty")
        return self


class SourceRequest(SnapshotRequest):
    symbol_id: str = Field(min_length=1, max_length=2048)


@router.post("/index")
def index_snapshot(request: SnapshotRequest) -> dict[str, Any]:
    """Index the source files present in the current loaded repository snapshot."""
    try:
        index = index_repository(request.repository_id, request.file_contents, request.file_tree)
        logger.info("Execution-path indexing completed for snapshot %s", index.fingerprint[:12])
        status = index.status()
        status["fingerprint"] = index.fingerprint
        status["entry_points"] = index.entry_points
        status["graph_nodes"] = index.graph.number_of_nodes()
        status["graph_edges"] = index.graph.number_of_edges()
        status["graph_complete"] = status["unresolved_calls"] == 0 and not status["parse_failures"]
        return {"success": True, "status": status}
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("Execution-path indexing failed")
        raise HTTPException(status_code=500, detail="Execution-path indexing failed") from exc


@router.post("/analyze")
def analyze_snapshot(request: AnalyzeRequest) -> dict[str, Any]:
    """Trace the call paths relevant to a natural-language question."""
    try:
        index = index_repository(request.repository_id, request.file_contents, request.file_tree)
        result = analyze_question(
            index, request.question, selected_function=request.selected_function,
            entry_point_id=request.entry_point_id, max_depth=request.max_depth,
            max_paths=request.max_paths,
        )
        if request.include_ai_explanation and result.get("execution_paths"):
            logger.info("Optional Gemini execution-path explanation requested")
            unresolved_calls = [node for node in result.get("nodes", []) if node.get("entity_type") == "unresolved"]
            explanation = explain_trace(
                request.question,
                result["execution_paths"],
                limitations=result.get("limitations", []),
                unresolved_calls=unresolved_calls,
            )
            if explanation:
                result["explanation"]["text"] = explanation
                result["explanation"]["provider"] = "Gemini"
            else:
                result["limitations"].append("Optional Gemini explanation was unavailable; the deterministic trace remains available.")
        logger.info("Execution-path analysis completed: %d paths", len(result["execution_paths"]))
        return result
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("Execution-path analysis failed")
        raise HTTPException(status_code=500, detail="Execution-path analysis failed") from exc


@router.get("/status")
def repository_status(repository_id: str = Query(min_length=1, max_length=512)) -> dict[str, Any]:
    """Return in-memory indexing status for a previously indexed repository."""
    index = lookup_repository(repository_id)
    if index is None:
        raise HTTPException(status_code=404, detail="No execution-path index exists for this repository snapshot")
    status = index.status()
    status["fingerprint"] = index.fingerprint
    status["graph_nodes"] = index.graph.number_of_nodes()
    status["graph_edges"] = index.graph.number_of_edges()
    status["graph_complete"] = status["unresolved_calls"] == 0 and not status["parse_failures"]
    return {"success": True, "status": status}


@router.post("/source")
def inspect_source(request: SourceRequest) -> dict[str, Any]:
    """Return line-numbered source for an indexed function or method."""
    try:
        index = index_repository(request.repository_id, request.file_contents, request.file_tree)
    except Exception as exc:
        logger.exception("Source index unavailable")
        raise HTTPException(status_code=500, detail="Source index is unavailable") from exc
    if not index.graph.has_node(request.symbol_id):
        raise HTTPException(status_code=404, detail="Selected source symbol was not found in the indexed snapshot")
    node = index.graph.nodes[request.symbol_id]
    path = node.get("file_path")
    analysis = next((item for item in index.analyses if item.source.path == path), None)
    if analysis is None:
        raise HTTPException(status_code=404, detail="Source file is not available in the loaded snapshot")
    source = node.get("source")
    start_line = node.get("start_line")
    if source:
        lines = str(source).splitlines()
        numbered = [{"line": int(start_line or 1) + offset, "text": line} for offset, line in enumerate(lines)]
    else:
        file_lines = analysis.source.content.splitlines()
        first = max(1, int(node.get("start_line") or 1))
        last = min(len(file_lines), int(node.get("end_line") or first))
        numbered = [{"line": number, "text": file_lines[number - 1]} for number in range(first, last + 1)]
    return {
        "success": True,
        "symbol_id": request.symbol_id,
        "name": node.get("name"),
        "file_path": path,
        "start_line": node.get("start_line"),
        "end_line": node.get("end_line"),
        "language": node.get("language"),
        "lines": numbered,
    }
