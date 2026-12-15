"""Tests for source-grounded execution-path indexing and tracing."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import networkx as nx
from fastapi.testclient import TestClient

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from execution_path.ast_analyzer import analyze_source
from execution_path.explanation_service import explain_trace
from execution_path.graph_builder import build_graph
from execution_path.path_tracer import trace_paths
from execution_path.service import analyze_question, index_repository
from execution_path.source_discovery import SourceFile, discover_sources
from main import app

FIXTURE_ROOT = Path(__file__).parent / "fixtures" / "execution_repo"


def fixture_snapshot():
    contents = {
        path.relative_to(FIXTURE_ROOT).as_posix(): path.read_text(encoding="utf-8")
        for path in sorted(FIXTURE_ROOT.rglob("*.py"))
    }
    return contents, sorted(contents)


class TestSourceDiscovery(unittest.TestCase):
    def test_supported_languages_metadata_and_bounded_files(self):
        sources, skipped = discover_sources({
            "src/main.py": "def run():\n    pass\n",
            "src/page.tsx": "export const Page = () => <main />;",
            "src/vendor.min.js": "// generated",
            "../escape.py": "def x(): pass",
            "src//main.py": "def alias(): pass",
            "node_modules/lib/a.js": "function x() {}",
            "src/big.ts": "x" * 100,
        }, ["src/main.py", "src/page.tsx", "src/missing.js"], max_file_bytes=64)
        self.assertEqual([source.path for source in sources], ["src/main.py", "src/page.tsx"])
        self.assertTrue(any(row["path"] == "src//main.py" and row["reason"] == "unsafe_path" for row in skipped))
        self.assertEqual(sources[0].language, "python")
        self.assertEqual(sources[0].total_lines, 2)
        self.assertTrue(sources[0].extracted_at)
        reasons = {row["reason"] for row in skipped}
        self.assertTrue({"unsafe_path", "ignored_directory", "generated_or_minified", "file_size_limit", "source_not_in_loaded_snapshot"}.issubset(reasons))

    def test_unsupported_files_are_ignored(self):
        sources, skipped = discover_sources({
            "notes.md": "text",
            "picture.png": "data",
            "legacy/main.go": "func main() {}",
            "src/binary.js": "\x00\x01",
            "src/minified.js": "x" * 6000,
        }, ["legacy/missing.go"])
        self.assertEqual(sources, [])
        self.assertEqual({row["reason"] for row in skipped}, {
            "unsupported_language", "binary_content", "generated_or_minified",
        })


def parse(path: str, lang: str, content: str):
    return analyze_source(SourceFile(path, lang, len(content.encode()), len(content.splitlines()), content))


class TestTreeSitterExtraction(unittest.TestCase):
    def test_python_functions_classes_calls_and_routes(self):
        result = parse("app.py", "python", "@app.post('/login')\ndef login(user: str) -> bool:\n    return Auth().check(user)\n\nclass Auth:\n    def check(self, user):\n        return verify(user)\n")
        self.assertEqual({fn.name for fn in result.functions}, {"login", "check"})
        self.assertEqual(result.functions[0].start_line, 1)
        self.assertEqual(result.functions[0].parameters, ["user: str"])
        self.assertEqual(result.functions[0].return_annotation, "bool")
        self.assertEqual(result.functions[1].parent_class, "Auth")
        self.assertEqual([(ep.method, ep.route, ep.handler_name) for ep in result.endpoints], [("POST", "/login", "login")])
        self.assertTrue(any(call.called_symbol == "Auth" and call.call_type == "constructor" for call in result.calls))
        client_decorator = parse("client.py", "python", "@client.get('/remote')\ndef fetch_remote():\n    return 1\n")
        self.assertEqual(client_decorator.endpoints, [])

    def test_javascript_function_extraction(self):
        result = parse("src/a.js", "javascript", "function login(user) { check(user); }\nconst helper = (x) => save(x);\n")
        self.assertEqual({fn.name for fn in result.functions}, {"login", "helper"})
        self.assertIn("check", {call.called_symbol for call in result.calls})
        self.assertIn("save", {call.called_symbol for call in result.calls})

    def test_typescript_and_tsx_function_extraction(self):
        ts = parse("src/a.ts", "typescript", "export function load(id: string): number { return lookup(id); }\n")
        tsx = parse("src/a.tsx", "tsx", "export const Page = (name: string) => <div>{render(name)}</div>;\n")
        self.assertIn("load", {fn.name for fn in ts.functions})
        self.assertIn("Page", {fn.name for fn in tsx.functions})
        self.assertIn("render", {call.called_symbol for call in tsx.calls})

    def test_javascript_express_route(self):
        result = parse("server.js", "javascript", "app.post('/api/login', loginHandler);\naxios.get('/remote');\nfunction loginHandler(req) { return authenticate(req); }\n")
        self.assertEqual(len(result.endpoints), 1)
        self.assertEqual(result.endpoints[0].route, "/api/login")
        self.assertEqual(result.endpoints[0].handler_name, "loginHandler")

    def test_flask_route_and_javascript_import_alias_resolution(self):
        flask = parse("routes.py", "python", "@app.route('/items', methods=['GET', 'POST'])\ndef items():\n    return list_items()\n")
        self.assertEqual({endpoint.method for endpoint in flask.endpoints}, {"GET", "POST"})
        handler = parse("src/handler.js", "javascript", "import { verify as check } from './auth';\nfunction login() { return check(); }\n")
        auth = parse("src/auth.js", "javascript", "export function verify() { return true; }\n")
        _, resolutions = build_graph([handler, auth])
        resolved = next(item for item in resolutions if item.call.called_symbol == "check")
        self.assertEqual(resolved.target_id, "src/auth.js::verify@1")
        self.assertEqual(resolved.confidence, "high")

    def test_parse_failures_are_recorded_or_recoverable(self):
        result = parse("broken.py", "python", "def broken(:\n    return 1\n")
        self.assertIn(result.parse_status, {"partial", "failed"})
        self.assertTrue(result.parse_error)

    def test_deep_ast_is_bounded_and_reported_as_partial(self):
        nested_call = "target(" * 1500 + "None" + ")" * 1500
        result = parse("deep.py", "python", f"def deeply_nested(): return {nested_call}\n")
        self.assertEqual(result.parse_status, "partial")
        self.assertIn("depth limit", result.parse_error or "")


class TestResolutionAndGraph(unittest.TestCase):
    def test_fixture_pipeline_resolves_imports_and_preserves_unresolved_calls(self):
        contents, tree = fixture_snapshot()
        index = index_repository("fixture-repo", contents, tree)
        self.assertGreaterEqual(len(index.graph.nodes), 10)
        self.assertTrue(any(item.target_id and "services/auth.py" in item.target_id for item in index.resolutions))
        self.assertTrue(any(not item.target_id and item.call.called_symbol == "token_response" for item in index.resolutions))
        self.assertTrue(any(attrs.get("entity_type") == "api_endpoint" and attrs.get("name") == "POST /api/login" for _, attrs in index.graph.nodes(data=True)))
        self.assertTrue(any(entry["certainty"] == "confirmed" for entry in index.entry_points))
        self.assertTrue(any(fn.name == "countdown" for analysis in index.analyses for fn in analysis.functions))

    def test_natural_language_authentication_match_is_source_grounded(self):
        contents, tree = fixture_snapshot()
        index = index_repository("auth-question", contents, tree)
        result = analyze_question(index, "How does user authentication work?", max_depth=6, max_paths=5)
        names = {step["name"] for path in result["execution_paths"] for step in path["steps"]}
        self.assertIn("authenticate_user", names)
        self.assertTrue(any("security/passwords.py" in step["file_path"] for path in result["execution_paths"] for step in path["steps"]))

    def test_same_named_functions_are_not_joined_by_name_alone(self):
        files = [
            parse("a.py", "python", "def caller():\n    return validate()\n"),
            parse("b.py", "python", "def validate():\n    return True\n"),
            parse("c.py", "python", "def validate():\n    return False\n"),
        ]
        _, resolutions = build_graph(files)
        result = next(row for row in resolutions if row.call.called_symbol == "validate")
        self.assertIsNone(result.target_id)
        self.assertEqual(result.confidence, "unresolved")

    def test_ambiguous_qualified_module_suffix_stays_unresolved(self):
        files = [
            parse("caller.py", "python", "import auth\ndef login():\n    return auth.verify()\n"),
            parse("pkg_a/auth.py", "python", "def verify():\n    return 'a'\n"),
            parse("pkg_b/auth.py", "python", "def verify():\n    return 'b'\n"),
        ]
        _, resolutions = build_graph(files)
        result = next(row for row in resolutions if row.call.called_symbol == "auth.verify")
        self.assertIsNone(result.target_id)
        self.assertEqual(result.confidence, "unresolved")

    def test_self_recursion_terminates_and_depth_is_bounded(self):
        analysis = parse("rec.py", "python", "def walk(n):\n    if n:\n        return walk(n - 1)\n    return done()\n\ndef done():\n    return 0\n")
        graph, _ = build_graph([analysis])
        root = next(fn.id for fn in analysis.functions if fn.name == "walk")
        result = trace_paths(graph, "walk", selected_function=root, max_depth=2, max_paths=3)
        self.assertLessEqual(max((len(path["steps"]) for path in result["paths"]), default=0), 3)
        self.assertLessEqual(len(result["paths"]), 3)

    def test_bounded_trace_prefers_resolved_local_calls(self):
        graph = nx.DiGraph()
        graph.add_node("root", entity_type="function", name="predict_image", file_path="main.py", start_line=1)
        graph.add_node("external", entity_type="unresolved", name="file.read", file_path="main.py", start_line=2)
        graph.add_node("local", entity_type="function", name="preprocess_image", file_path="z_utils.py", start_line=3)
        graph.add_node("later", entity_type="function", name="interpret_result", file_path="a_service.py", start_line=1)
        graph.add_edge("root", "external", relationship="calls", confidence="unresolved", call_site={"line": 10})
        graph.add_edge("root", "local", relationship="calls", confidence="high", call_site={"line": 36})
        graph.add_edge("root", "later", relationship="calls", confidence="high", call_site={"line": 42})
        result = trace_paths(graph, "predict_image", selected_function="root", max_paths=1)
        self.assertEqual(result["paths"][0]["node_ids"], ["root", "local"])

    def test_graph_is_deterministic(self):
        contents, tree = fixture_snapshot()
        first = index_repository("stable", contents, tree)
        second = index_repository("stable", dict(reversed(list(contents.items()))), list(reversed(tree)))
        self.assertEqual(sorted(first.graph.nodes), sorted(second.graph.nodes))
        self.assertEqual(sorted((a, b, d["relationship"]) for a, b, d in first.graph.edges(data=True)),
                         sorted((a, b, d["relationship"]) for a, b, d in second.graph.edges(data=True)))


class TestExplanationEvidence(unittest.TestCase):
    def test_explanation_prompt_deduplicates_paths_and_keeps_limitations(self):
        route = {
            "symbol_id": "route-predict", "name": "POST /predict", "entity_type": "api_endpoint",
            "file_path": "backend/app/main.py", "start_line": 23, "end_line": 23,
            "relationship_to_previous": "entry", "resolution_confidence": "exact",
            "metadata": {"method": "POST", "route": "/predict", "handler_name": "predict_image"},
        }
        handler = {
            "symbol_id": "fn-predict", "name": "predict_image", "entity_type": "function",
            "file_path": "backend/app/main.py", "start_line": 23, "end_line": 60,
            "relationship_to_previous": "routes_to", "resolution_confidence": "exact",
            "source": "def predict_image(): generate_intelligence(ripeness)",
        }
        paths = [{"steps": [route, handler]}, {"steps": [route, handler]}]
        with patch("execution_path.explanation_service.generate_text", return_value="Grounded summary.") as generate:
            result = explain_trace(
                "Trace image upload",
                paths,
                limitations=["Static analysis cannot establish runtime behavior."],
                unresolved_calls=[{"name": "val_transform", "file_path": "backend/app/utils.py", "start_line": 14}],
            )
        prompt = generate.call_args.args[0]
        self.assertEqual(result, "Grounded summary.")
        self.assertEqual(prompt.count("symbol=fn-predict"), 1)
        self.assertIn("generate_intelligence(ripeness)", prompt)
        self.assertIn("handler=predict_image", prompt)
        self.assertIn("val_transform", prompt)
        self.assertIn("Static-analysis limitations", prompt)


class TestExecutionPathAPI(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)
        self.contents, self.tree = fixture_snapshot()
        self.payload = {"repository_id": "api-fixture", "file_contents": self.contents, "file_tree": self.tree}

    def test_index_trace_status_and_source_inspection(self):
        indexed = self.client.post("/execution-path/index", json=self.payload)
        self.assertEqual(indexed.status_code, 200)
        self.assertGreater(indexed.json()["status"]["functions"], 0)
        response = self.client.post("/execution-path/analyze", json={
            **self.payload, "question": "Trace POST /api/login", "max_depth": 6, "max_paths": 4,
        })
        self.assertEqual(response.status_code, 200)
        result = response.json()
        self.assertTrue(result["execution_paths"])
        names = [step["name"] for path in result["execution_paths"] for step in path["steps"]]
        self.assertIn("POST /api/login", names)
        self.assertIn("authenticate_user", names)
        step = next(step for path in result["execution_paths"] for step in path["steps"] if step["name"] == "authenticate_user")
        source = self.client.post("/execution-path/source", json={**self.payload, "symbol_id": step["symbol_id"]})
        self.assertEqual(source.status_code, 200)
        self.assertTrue(source.json()["lines"])
        status = self.client.get("/execution-path/status", params={"repository_id": "api-fixture"})
        self.assertEqual(status.status_code, 200)

    def test_invalid_request_and_missing_index(self):
        invalid = self.client.post("/execution-path/analyze", json={**self.payload, "question": "  "})
        self.assertEqual(invalid.status_code, 422)
        too_deep = self.client.post("/execution-path/analyze", json={**self.payload, "question": "login", "max_depth": 99})
        self.assertEqual(too_deep.status_code, 422)
        missing = self.client.get("/execution-path/status", params={"repository_id": "unknown"})
        self.assertEqual(missing.status_code, 404)

    def test_no_match_empty_graph_and_ai_failure_fallback(self):
        empty = self.client.post("/execution-path/analyze", json={
            "repository_id": "empty", "file_contents": {}, "file_tree": [], "question": "payments"
        })
        self.assertEqual(empty.status_code, 200)
        self.assertEqual(empty.json()["execution_paths"], [])
        no_match = self.client.post("/execution-path/analyze", json={**self.payload, "question": "unknown subsystem"})
        self.assertEqual(no_match.status_code, 200)
        self.assertEqual(no_match.json()["workflow"]["needs_selection"], True)
        self.assertEqual(no_match.json()["execution_paths"], [])
        self.assertTrue(no_match.json()["candidates"])
        with patch("execution_path.api.explain_trace", return_value=None):
            fallback = self.client.post("/execution-path/analyze", json={
                **self.payload, "question": "POST /api/login", "include_ai_explanation": True,
            })
        self.assertEqual(fallback.status_code, 200)
        self.assertIn("deterministic trace remains available", " ".join(fallback.json()["limitations"]))

    def test_optional_gemini_explanation_keeps_deterministic_graph(self):
        with patch("execution_path.api.explain_trace", return_value="Evidence-based explanation.") as explain:
            response = self.client.post("/execution-path/analyze", json={
                **self.payload, "question": "POST /api/login", "include_ai_explanation": True,
            })
        self.assertEqual(response.status_code, 200)
        result = response.json()
        self.assertTrue(result["execution_paths"])
        self.assertTrue(result["nodes"])
        self.assertEqual(result["explanation"]["text"], "Evidence-based explanation.")
        self.assertEqual(result["explanation"]["provider"], "Gemini")
        explain.assert_called_once()

    def test_oversize_and_unsafe_files_are_reported_not_read(self):
        bad = self.client.post("/execution-path/analyze", json={
            "repository_id": "guard", "question": "main", "file_contents": {"../outside.py": "def run(): pass"},
        })
        self.assertEqual(bad.status_code, 200)
        self.assertIn("unsafe_path", {item["reason"] for item in bad.json()["index_status"]["skipped_files"]})
        oversized = self.client.post("/execution-path/index", json={
            "repository_id": "oversized", "file_contents": {"huge.py": "x" * 300000},
        })
        self.assertEqual(oversized.status_code, 422)


if __name__ == "__main__":
    unittest.main(verbosity=2)
