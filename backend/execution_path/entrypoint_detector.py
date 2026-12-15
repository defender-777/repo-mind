"""Detection of confirmed framework routes and heuristic application entry points."""
from __future__ import annotations

import re

from .ast_analyzer import FileAnalysis
from .symbol_resolver import resolve_named_handler


def detect_entry_points(analyses: list[FileAnalysis]) -> list[dict[str, object]]:
    """Return route and conventional startup entry points with certainty labels."""
    entries: list[dict[str, object]] = []
    for analysis in analyses:
        for endpoint in analysis.endpoints:
            handler = resolve_named_handler(endpoint.handler_name, endpoint.file_path, analyses)
            entries.append({
                "id": endpoint.id, "name": f"{endpoint.method} {endpoint.route}",
                "entry_point_type": "framework_route", "certainty": "confirmed",
                "method": endpoint.method, "route": endpoint.route,
                "file_path": endpoint.file_path, "line": endpoint.line,
                "handler_id": handler.id if handler else None,
                "handler_name": endpoint.handler_name,
            })

        # The main-guard is a common Python script entry point; only link calls
        # that are statically visible in that guard.
        if analysis.source.language == "python":
            content = analysis.source.content
            guard = re.search(r"(?m)^\s*if\s+__name__\s*==\s*['\"]__main__['\"]\s*:", content)
            if guard:
                guard_line = content.count("\n", 0, guard.start()) + 1
                tail = content[guard.end():]
                indent_match = re.search(r"(?m)^(\s+)\S", tail)
                base_indent = len(indent_match.group(1)) if indent_match else 4
                body_lines = []
                for offset, line in enumerate(tail.splitlines(), start=guard_line + 1):
                    if line.strip() and len(line) - len(line.lstrip()) < base_indent:
                        break
                    body_lines.append((offset, line))
                for line_number, line in body_lines:
                    call = re.search(r"\b([A-Za-z_]\w*)\s*\(", line)
                    if not call:
                        continue
                    name = call.group(1)
                    handler = resolve_named_handler(name, analysis.source.path, analyses)
                    if handler:
                        entries.append({
                            "id": f"main_guard::{analysis.source.path}:{guard_line}:{name}",
                            "name": f"{name} (Python main guard)",
                            "entry_point_type": "python_main_guard", "certainty": "confirmed",
                            "method": None, "route": None,
                            "file_path": analysis.source.path, "line": guard_line,
                            "handler_id": handler.id, "handler_name": name,
                        })
                        break

        for function in analysis.functions:
            if function.parent_class is None and function.name.lower() in {"main", "create_app", "create_application", "run_server"}:
                if any(item.get("handler_id") == function.id for item in entries):
                    continue
                entries.append({
                    "id": f"likely::{function.id}", "name": function.name,
                    "entry_point_type": "conventional_startup", "certainty": "likely",
                    "method": None, "route": None, "file_path": function.file_path,
                    "line": function.start_line, "handler_id": function.id,
                    "handler_name": function.name,
                })
    return sorted(entries, key=lambda item: (str(item["file_path"]), int(item["line"]), str(item["id"])))
