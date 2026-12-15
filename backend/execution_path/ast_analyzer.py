"""Tree-sitter extraction of source entities and call sites for supported languages."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from tree_sitter import Parser
from tree_sitter_language_pack import get_language

from .source_discovery import SourceFile

MAX_AST_DEPTH = 512


@dataclass
class FunctionSymbol:
    id: str
    name: str
    qualified_name: str
    function_type: str
    file_path: str
    start_line: int
    end_line: int
    parameters: list[str]
    return_annotation: str | None
    parent_class: str | None
    visibility: str
    language: str
    source: str
    start_byte: int = 0
    end_byte: int = 0
    metadata: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {key: value for key, value in vars(self).items() if key not in {"start_byte", "end_byte"}}


@dataclass
class ClassSymbol:
    id: str
    name: str
    file_path: str
    start_line: int
    end_line: int
    language: str
    bases: list[str]
    methods: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return vars(self).copy()


@dataclass
class CallSite:
    caller_id: str
    called_symbol: str
    file_path: str
    line: int
    call_type: str

    def as_dict(self) -> dict[str, Any]:
        return vars(self).copy()


@dataclass
class ApiEndpoint:
    id: str
    method: str
    route: str
    handler_name: str
    file_path: str
    line: int
    language: str

    def as_dict(self) -> dict[str, Any]:
        return vars(self).copy()


@dataclass
class FileAnalysis:
    source: SourceFile
    functions: list[FunctionSymbol] = field(default_factory=list)
    classes: list[ClassSymbol] = field(default_factory=list)
    calls: list[CallSite] = field(default_factory=list)
    endpoints: list[ApiEndpoint] = field(default_factory=list)
    imports: dict[str, str] = field(default_factory=dict)
    parse_status: str = "parsed"
    parse_error: str | None = None
    has_parse_errors: bool = False


def _text(node: Any, source: bytes) -> str:
    return source[node.start_byte:node.end_byte].decode("utf-8", errors="replace")


def _param_names(node: Any, source: bytes) -> list[str]:
    if node is None:
        return []
    result = []
    for child in node.named_children:
        text = _text(child, source).strip()
        # Preserve useful type/default context while keeping individual arguments readable.
        result.append(text)
    return result


def _node_name(node: Any, source: bytes) -> str:
    name = node.child_by_field_name("name")
    if name:
        return _text(name, source).strip()
    return ""


def _looks_like_server_router(receiver: str) -> bool:
    """Recognize common server/router variable names without treating clients as routes."""
    leaf = receiver.rstrip(".").split(".")[-1].lower()
    return (
        leaf in {"app", "api", "router", "routes", "server", "fastify", "blueprint", "blueprints", "bp"}
        or leaf.endswith(("_app", "_router", "_routes", "_blueprint", "_blueprints", "_bp"))
    )


def _imports(path: str, content: str, language: str) -> dict[str, str]:
    result: dict[str, str] = {}
    if language == "python":
        for match in re.finditer(r"(?m)^\s*from\s+([.\w]+)\s+import\s+([^\n]+)|^\s*import\s+([^\n]+)", content):
            if match.group(1):
                module = match.group(1)
                for item in match.group(2).split(","):
                    bits = item.strip().split(" as ")
                    symbol = bits[0].strip()
                    alias = bits[-1].strip()
                    if symbol and symbol != "*":
                        result[alias] = f"{module}::{symbol}"
            else:
                for item in (match.group(3) or "").split(","):
                    bits = item.strip().split(" as ")
                    module = bits[0].strip()
                    if module:
                        result[bits[-1].strip()] = f"{module}::*"
    else:
        # Import aliases: import {foo as bar} from './module'; / import foo from './module'.
        for match in re.finditer(r"(?m)^\s*import\s+(.+?)\s+from\s+['\"]([^'\"]+)['\"]", content):
            bindings, module = match.group(1), match.group(2)
            named = re.findall(r"([\w$]+)(?:\s+as\s+([\w$]+))?", bindings)
            for original, alias in named:
                if original not in {"type", "as"}:
                    result[alias or original] = f"{module}::{original}"
    return result


def _python_endpoints(node: Any, source: bytes, path: str) -> list[ApiEndpoint]:
    if node.type != "decorated_definition":
        return []
    definition = next((child for child in node.named_children if child.type == "function_definition"), None)
    if definition is None:
        return []
    handler = _node_name(definition, source)
    results = []
    for decorator in (child for child in node.named_children if child.type == "decorator"):
        value = _text(decorator, source)
        match = re.search(
            r"\b(?P<receiver>[\w.]+)\.(?P<method>get|post|put|patch|delete|options|head|route|api_route)"
            r"\s*\(\s*(['\"])(?P<route>.*?)\3",
            value, re.I,
        )
        if not match:
            continue
        if not _looks_like_server_router(match.group("receiver")):
            continue
        method_name = match.group("method").upper()
        route = match.group("route")
        if method_name in {"ROUTE", "API_ROUTE"}:
            method_spec = re.search(r"methods\s*=\s*\[([^\]]+)\]", value, re.I)
            methods = [item.upper() for item in re.findall(r"['\"]([A-Za-z]+)['\"]", method_spec.group(1))] if method_spec else ["ANY"]
        else:
            methods = [method_name]
        for method in methods:
            results.append(ApiEndpoint(
                id=f"route::{method} {route}::{path}:{decorator.start_point.row + 1}",
                method=method, route=route, handler_name=handler, file_path=path,
                line=decorator.start_point.row + 1, language="python",
            ))
    return results


def _js_endpoints(node: Any, source: bytes, path: str, language: str) -> list[ApiEndpoint]:
    if node.type != "call_expression":
        return []
    function = node.child_by_field_name("function")
    args = node.child_by_field_name("arguments")
    if function is None or args is None:
        return []
    fun_text = _text(function, source)
    match = re.search(r"\.(get|post|put|patch|delete|options|head|route)\s*$", fun_text, re.I)
    if not match:
        return []
    receiver = fun_text[:match.start()].strip()
    root = re.match(r"([A-Za-z_$][\w$]*)", receiver)
    if not root or not _looks_like_server_router(root.group(1)):
        return []
    arguments = args.named_children
    if not arguments:
        return []
    route = _text(arguments[0], source).strip().strip("'\"")
    if not route.startswith(("/", "`")):
        chained_route = re.search(r"\.route\s*\(\s*(['\"])(.*?)\1", fun_text, re.I)
        if not chained_route:
            return []
        route = chained_route.group(2)
    if not route.startswith(("/", "`")):
        return []
    method = match.group(1).upper()
    if method == "ROUTE":
        method = "ANY"
    # Express-style handlers are commonly the last callback argument.
    handler = ""
    for arg in arguments[1:]:
        if arg.type in {"identifier", "member_expression", "property_identifier"}:
            handler = _text(arg, source).strip()
    return [ApiEndpoint(
        id=f"route::{method} {route}::{path}:{node.start_point.row + 1}",
        method=method, route=route, handler_name=handler, file_path=path,
        line=node.start_point.row + 1, language=language,
    )]


def analyze_source(source_file: SourceFile) -> FileAnalysis:
    """Parse one source file. A grammar error is recorded without stopping the index."""
    result = FileAnalysis(source=source_file)
    raw = source_file.content.encode("utf-8", errors="replace")
    try:
        parser = Parser(get_language(source_file.language))
        tree = parser.parse(raw)
    except Exception as exc:  # grammar initialization failures are per-file errors
        result.parse_status = "failed"
        result.parse_error = f"Parser unavailable: {type(exc).__name__}"
        return result
    result.has_parse_errors = tree.root_node.has_error
    if result.has_parse_errors:
        result.parse_status = "partial"
        result.parse_error = "Tree-sitter reported recoverable syntax errors"

    result.imports = _imports(source_file.path, source_file.content, source_file.language)
    nodes_with_context: list[tuple[Any, str | None, str | None, bool]] = []
    stack = [(tree.root_node, None, None, False, 0)]
    depth_limited = False
    while stack:
        node, parent_class, parent_type, inside_decorator, depth = stack.pop()
        if depth > MAX_AST_DEPTH:
            depth_limited = True
            continue
        nodes_with_context.append((node, parent_class, parent_type, inside_decorator))
        child_class = parent_class
        if node.type in {"class_definition", "class_declaration"}:
            child_class = _node_name(node, raw) or parent_class
        child_inside_decorator = inside_decorator or node.type == "decorator"
        for child in reversed(node.named_children):
            stack.append((child, child_class, node.type, child_inside_decorator, depth + 1))
    if depth_limited:
        result.has_parse_errors = True
        result.parse_status = "partial"
        result.parse_error = "AST traversal depth limit exceeded; deeply nested syntax was omitted"

    for node, _, _, _ in nodes_with_context:
        if node.type not in {"class_definition", "class_declaration"}:
            continue
        name = _node_name(node, raw)
        if not name:
            continue
        bases_node = node.child_by_field_name("superclasses") or node.child_by_field_name("heritage")
        bases = [_text(ch, raw).strip() for ch in bases_node.named_children] if bases_node else []
        item = ClassSymbol(
            id=f"{source_file.path}::{name}", name=name, file_path=source_file.path,
            start_line=node.start_point.row + 1, end_line=node.end_point.row + 1,
            language=source_file.language, bases=bases,
        )
        result.classes.append(item)

    function_nodes = {"function_definition", "function_declaration", "generator_function_declaration", "method_definition"}
    for node, owner, parent_type, _ in nodes_with_context:
        function_node = node
        kind = node.type
        if kind == "decorated_definition":
            function_node = next((c for c in node.named_children if c.type == "function_definition"), None)
            if function_node is None:
                continue
            kind = "function_definition"
        elif kind == "function_definition" and parent_type == "decorated_definition":
            continue
        elif kind == "variable_declarator":
            value = node.child_by_field_name("value")
            if value is None or value.type not in {"arrow_function", "function_expression"}:
                continue
            function_node = value
            kind = value.type
        elif kind not in function_nodes | {"arrow_function", "function_expression"}:
            continue
        name = _node_name(node if node.type != "decorated_definition" else function_node, raw)
        if not name and node.type == "variable_declarator":
            name_node = node.child_by_field_name("name")
            name = _text(name_node, raw).strip() if name_node else "<anonymous>"
        if not name:
            continue
        qualified = f"{owner}.{name}" if owner else name
        line = node.start_point.row + 1
        identifier = f"{source_file.path}::{qualified}@{line}"
        params = function_node.child_by_field_name("parameters")
        if params is None and function_node.type == "arrow_function":
            params = function_node.child_by_field_name("parameter")
        return_node = function_node.child_by_field_name("return_type")
        if return_node is None:
            return_node = function_node.child_by_field_name("type")
        source_snippet = _text(node, raw)
        if len(source_snippet) > 10000:
            source_snippet = source_snippet[:10000] + "\n… source truncated …"
        function_type = "method" if owner or function_node.type == "method_definition" else (
            "arrow" if function_node.type == "arrow_function" else "function"
        )
        visibility = "private" if name.startswith("_") or name.startswith("#") else "public"
        symbol = FunctionSymbol(
            id=identifier, name=name, qualified_name=qualified, function_type=function_type,
            file_path=source_file.path, start_line=line, end_line=node.end_point.row + 1,
            parameters=_param_names(params, raw),
            return_annotation=_text(return_node, raw).strip() if return_node else None,
            parent_class=owner, visibility=visibility, language=source_file.language,
            source=source_snippet, start_byte=node.start_byte, end_byte=node.end_byte,
        )
        result.functions.append(symbol)
        if owner:
            class_match = next((cls for cls in result.classes if cls.name == owner), None)
            if class_match and identifier not in class_match.methods:
                class_match.methods.append(identifier)

    functions_sorted = sorted(result.functions, key=lambda f: (f.start_byte, f.end_byte))
    class_names = {cls.name for cls in result.classes}
    for node, _, _, inside_decorator in nodes_with_context:
        result.endpoints.extend(_python_endpoints(node, raw, source_file.path))
        if source_file.language != "python":
            result.endpoints.extend(_js_endpoints(node, raw, source_file.path, source_file.language))
        if inside_decorator:
            continue
        if node.type not in {"call", "call_expression", "new_expression"}:
            continue
        caller = next((fn for fn in sorted(functions_sorted, key=lambda f: f.end_byte - f.start_byte)
                      if fn.start_byte <= node.start_byte and node.end_byte <= fn.end_byte), None)
        if caller is None:
            continue
        if node.type == "call":
            callee_node = node.child_by_field_name("function")
        elif node.type == "call_expression":
            callee_node = node.child_by_field_name("function")
        else:
            callee_node = node.child_by_field_name("constructor") or (node.named_children[0] if node.named_children else None)
        if callee_node is None:
            continue
        called = _text(callee_node, raw).strip()
        if not called:
            continue
        call_type = "constructor" if node.type == "new_expression" or called.rsplit(".", 1)[-1] in class_names else ("method" if "." in called else "direct")
        result.calls.append(CallSite(
            caller_id=caller.id, called_symbol=called, file_path=source_file.path,
            line=node.start_point.row + 1, call_type=call_type,
        ))

    # Routes declared as Express-like calls at module scope are also extracted from call nodes.
    result.endpoints = list({endpoint.id: endpoint for endpoint in result.endpoints}.values())
    result.endpoints.sort(key=lambda endpoint: (endpoint.file_path, endpoint.line, endpoint.method, endpoint.route))
    result.calls.sort(key=lambda call: (call.file_path, call.line, call.caller_id, call.called_symbol))
    result.functions.sort(key=lambda fn: (fn.file_path, fn.start_line, fn.qualified_name))
    result.classes.sort(key=lambda cls: (cls.file_path, cls.start_line, cls.name))
    return result
