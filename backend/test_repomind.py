"""
Unit Tests for RepoMind
Tests for fetch_repo and analyze_repo functions
"""

import unittest
from unittest.mock import patch, MagicMock, mock_open
import tempfile
import os
import shutil
from pathlib import Path

# Import functions to test
from repo_handler import fetch_repo, _get_file_priority, _should_skip_directory, _should_skip_file
from analyzer import analyze_repo, _create_prompt
import gemini_client
from main import app
from fastapi.testclient import TestClient


class TestFetchRepo(unittest.TestCase):
    """Test cases for fetch_repo function"""
    
    def test_fetch_repo_invalid_url(self):
        """Test 1: fetch_repo should handle invalid URLs gracefully"""
        # Test with empty string
        result = fetch_repo("")
        self.assertIn("error", result)
        self.assertEqual(result["error"], "Invalid GitHub URL provided")
        self.assertEqual(result["file_tree"], [])
        self.assertEqual(result["file_contents"], {})
        
        # Test with None
        result = fetch_repo(None)
        self.assertIn("error", result)
        self.assertEqual(result["error"], "Invalid GitHub URL provided")
    
    @patch('repo_handler.git.Repo.clone_from')
    def test_fetch_repo_repository_not_found(self, mock_clone):
        """Test 2: fetch_repo should handle repository not found errors"""
        # Mock GitCommandError for repository not found
        from git.exc import GitCommandError
        mock_clone.side_effect = GitCommandError(
            'git clone',
            128,
            stderr='fatal: repository not found'
        )
        
        result = fetch_repo("https://github.com/nonexistent/repo")
        
        self.assertIn("error", result)
        self.assertIn("not found", result["error"].lower())
        self.assertEqual(result["file_tree"], [])
        self.assertEqual(result["file_contents"], {})
    
    @patch('repo_handler.git.Repo.clone_from')
    @patch('repo_handler._collect_files')
    @patch('repo_handler._read_file_safely')
    @patch('repo_handler.tempfile.mkdtemp')
    @patch('repo_handler.shutil.rmtree')
    @patch('repo_handler.os.path.exists', return_value=True)
    def test_fetch_repo_successful_clone(self, mock_exists, mock_rmtree, mock_mkdtemp,
                                         mock_read_file, mock_collect, mock_clone):
        """Test 3: fetch_repo should successfully clone and analyze a repository"""
        # Setup mocks
        temp_dir = "/tmp/test_repo"
        mock_mkdtemp.return_value = temp_dir
        
        # Mock repository clone
        mock_repo = MagicMock()
        mock_clone.return_value = mock_repo
        
        # Mock file collection
        mock_collect.return_value = [
            ("README.md", 0),
            ("src/main.py", 2),
            ("requirements.txt", 1)
        ]
        
        # Mock file reading
        def read_file_side_effect(filepath):
            if "README.md" in filepath:
                return "# Test Repository\nThis is a test."
            elif "main.py" in filepath:
                return "def main():\n    pass"
            elif "requirements.txt" in filepath:
                return "fastapi\nuvicorn"
            return None
        
        mock_read_file.side_effect = read_file_side_effect
        
        # Execute
        result = fetch_repo("https://github.com/test/repo")
        
        # Assertions
        self.assertIsNone(result["error"])
        self.assertEqual(len(result["file_tree"]), 3)
        self.assertIn("README.md", result["file_tree"])
        self.assertIn("src/main.py", result["file_tree"])
        self.assertIn("requirements.txt", result["file_tree"])
        
        # Check file contents
        self.assertEqual(len(result["file_contents"]), 3)
        self.assertIn("README.md", result["file_contents"])
        self.assertIn("# Test Repository", result["file_contents"]["README.md"])
        
        # Verify cleanup was attempted (may be called in finally block)
        self.assertTrue(mock_rmtree.called)


class TestAnalyzeRepo(unittest.TestCase):
    """Test cases for analyze_repo function"""
    
    def test_analyze_repo_with_error_in_repo_data(self):
        """Test 4: analyze_repo should handle errors from fetch_repo"""
        repo_data = {
            "file_tree": [],
            "file_contents": {},
            "error": "Repository not found"
        }
        
        result = analyze_repo(repo_data)
        
        self.assertIn("error", result)
        self.assertIn("Cannot analyze repository", result["error"])
        self.assertEqual(result["architecture_summary"], "")
        self.assertEqual(result["module_breakdown"], "")
        self.assertEqual(result["key_flows"], "")
    
    def test_analyze_repo_with_empty_data(self):
        """Test 5: analyze_repo should handle empty repository data"""
        repo_data = {
            "file_tree": [],
            "file_contents": {},
            "error": None
        }
        
        result = analyze_repo(repo_data)
        
        self.assertIn("error", result)
        self.assertEqual(result["error"], "No repository data to analyze")
        self.assertEqual(result["architecture_summary"], "")
        self.assertEqual(result["module_breakdown"], "")
        self.assertEqual(result["key_flows"], "")

    def test_analyze_repo_does_not_share_source_without_opt_in(self):
        repo_data = {"file_tree": ["src/app.py"], "file_contents": {"src/app.py": "def run(): pass"}}
        with patch("analyzer.generate_text") as mock_gemini:
            result = analyze_repo(repo_data)
        self.assertIn("not enabled", result["error"])
        mock_gemini.assert_not_called()
    
    @patch('analyzer.generate_text')
    def test_analyze_repo_successful_analysis(self, mock_gemini):
        """Test 6: analyze_repo should successfully generate all three analyses"""
        # Setup mock repository data
        repo_data = {
            "file_tree": [
                "README.md",
                "src/main.py",
                "src/utils.py",
                "requirements.txt",
                "tests/test_main.py"
            ],
            "file_contents": {
                "README.md": "# Test Project\nA Python web application",
                "requirements.txt": "fastapi\nuvicorn\npydantic",
                "src/main.py": "from fastapi import FastAPI\napp = FastAPI()"
            },
            "error": None
        }
        
        # Mock Gemini explanations without making a live provider call.
        mock_responses = [
            "This is a Python web application built with FastAPI framework. It follows a modular architecture with separate source and test directories.",
            "Main modules:\n1. src/ - Contains application source code\n2. tests/ - Contains unit tests\n3. Root configuration files",
            "Key flows:\n1. API Request Flow: Client -> FastAPI -> Handler -> Response\n2. Testing Flow: pytest -> test files -> assertions"
        ]
        mock_gemini.side_effect = mock_responses
        
        # Execute
        result = analyze_repo(repo_data, include_ai_explanation=True)
        
        # Assertions
        self.assertIsNone(result["error"])
        self.assertIn("Python web application", result["architecture_summary"])
        self.assertIn("Main modules", result["module_breakdown"])
        self.assertIn("Key flows", result["key_flows"])
        
        # Verify Gemini was called once for each analysis section.
        self.assertEqual(mock_gemini.call_count, 3)


class TestHelperFunctions(unittest.TestCase):
    """Test cases for helper functions"""
    
    def test_get_file_priority(self):
        """Test 7: _get_file_priority should correctly prioritize files"""
        # Critical files (priority 0)
        self.assertEqual(_get_file_priority("README.md"), 0)
        self.assertEqual(_get_file_priority("main.py"), 0)
        self.assertEqual(_get_file_priority("LICENSE"), 0)
        
        # Config files (priority 1)
        self.assertEqual(_get_file_priority("requirements.txt"), 1)
        self.assertEqual(_get_file_priority("package.json"), 1)
        self.assertEqual(_get_file_priority("Dockerfile"), 1)
        
        # Source files in src/ (priority 2)
        self.assertEqual(_get_file_priority("src/module.py"), 2)
        
        # Other files (priority 3 or 4)
        priority = _get_file_priority("tests/test_app.py")
        self.assertIn(priority, [2, 3, 4])
    
    def test_should_skip_directory(self):
        """Test 8: _should_skip_directory should correctly identify excluded directories"""
        # Should skip
        self.assertTrue(_should_skip_directory("node_modules"))
        self.assertTrue(_should_skip_directory(".git"))
        self.assertTrue(_should_skip_directory("__pycache__"))
        self.assertTrue(_should_skip_directory("venv"))
        self.assertTrue(_should_skip_directory(".cache"))
        
        # Should not skip
        self.assertFalse(_should_skip_directory("src"))
        self.assertFalse(_should_skip_directory("tests"))
        self.assertFalse(_should_skip_directory(".github"))  # Special case
    
    def test_should_skip_file(self):
        """Test 9: _should_skip_file should correctly identify excluded files"""
        # Should skip
        self.assertTrue(_should_skip_file(".env"))
        self.assertTrue(_should_skip_file("test.pyc"))
        self.assertTrue(_should_skip_file("package-lock.json"))
        self.assertTrue(_should_skip_file("yarn.lock"))
        self.assertTrue(_should_skip_file(".DS_Store"))
        
        # Should not skip
        self.assertFalse(_should_skip_file("main.py"))
        self.assertFalse(_should_skip_file("README.md"))
        self.assertFalse(_should_skip_file("config.json"))


class TestPromptCreation(unittest.TestCase):
    """Test cases for prompt creation"""
    
    def test_create_prompt_architecture(self):
        """Test 10: _create_prompt should generate proper architecture prompts"""
        repo_data = {
            "file_tree": ["README.md", "src/main.py"],
            "file_contents": {
                "README.md": "# Test Project",
                "src/main.py": "print('hello')"
            }
        }
        
        prompt = _create_prompt(repo_data, "architecture")
        
        self.assertIn("architecture summary", prompt.lower())
        self.assertIn("README.md", prompt)
        self.assertIn("tech stack", prompt.lower())
        self.assertIn("programming language", prompt.lower())
    
    def test_create_prompt_modules(self):
        """Test 11: _create_prompt should generate proper module breakdown prompts"""
        repo_data = {
            "file_tree": ["src/main.py", "tests/test.py"],
            "file_contents": {}
        }
        
        prompt = _create_prompt(repo_data, "modules")
        
        self.assertIn("modules", prompt.lower())
        self.assertIn("directories", prompt.lower())
        self.assertIn("src/main.py", prompt)
    
    def test_create_prompt_flows(self):
        """Test 12: _create_prompt should generate proper key flows prompts"""
        repo_data = {
            "file_tree": ["api/routes.py"],
            "file_contents": {}
        }
        
        prompt = _create_prompt(repo_data, "flows")
        
        self.assertIn("flows", prompt.lower())
        self.assertIn("authentication", prompt.lower())
        self.assertIn("api", prompt.lower())


class TestGeminiIntegration(unittest.TestCase):
    """Mocked tests for the backend-only Gemini REST integration."""

    def test_missing_credentials_skips_network_call(self):
        with patch.dict(os.environ, {"GEMINI_API_KEY": ""}), patch("gemini_client.httpx.Client") as client:
            self.assertIsNone(gemini_client.generate_text("test prompt"))
            client.assert_not_called()

    def test_request_header_payload_and_response_parsing(self):
        response = MagicMock()
        response.json.return_value = {
            "candidates": [{"content": {"parts": [{"text": "Grounded answer"}]}}]
        }
        http_client = MagicMock()
        http_client.post.return_value = response
        client_factory = MagicMock()
        client_factory.return_value.__enter__.return_value = http_client
        with patch.dict(os.environ, {
            "GEMINI_API_KEY": "unit-test-key",
            "GEMINI_MODEL": "gemini-4-hydrogen",
        }), patch("gemini_client.httpx.Client", client_factory):
            result = gemini_client.generate_text(
                "Explain this source", system_instruction="Use evidence only", max_output_tokens=5000
            )
        self.assertEqual(result, "Grounded answer")
        args, kwargs = http_client.post.call_args
        self.assertIn("models/gemini-4-hydrogen:generateContent", args[0])
        self.assertNotIn("unit-test-key", args[0])
        self.assertEqual(kwargs["headers"]["x-goog-api-key"], "unit-test-key")
        self.assertEqual(kwargs["json"]["contents"][0]["parts"][0]["text"], "Explain this source")
        self.assertEqual(kwargs["json"]["systemInstruction"]["parts"][0]["text"], "Use evidence only")
        self.assertEqual(kwargs["json"]["generationConfig"]["maxOutputTokens"], 4096)
        self.assertLessEqual(client_factory.call_args.kwargs["timeout"], gemini_client.MAX_TIMEOUT_SECONDS)

    def test_sensitive_content_is_redacted_before_provider_request(self):
        response = MagicMock()
        response.json.return_value = {"candidates": [{"content": {"parts": [{"text": "ok"}]}}]}
        http_client = MagicMock()
        http_client.post.return_value = response
        client_factory = MagicMock()
        client_factory.return_value.__enter__.return_value = http_client
        prompt = 'GEMINI_API_KEY="example-sensitive-marker-12345"\nprivate_key = marker-private-67890'
        with patch.dict(os.environ, {"GEMINI_API_KEY": "unit-test-key"}), \
             patch("gemini_client.httpx.Client", client_factory):
            gemini_client.generate_text(prompt)
        sent_text = http_client.post.call_args.kwargs["json"]["contents"][0]["parts"][0]["text"]
        self.assertNotIn("example-sensitive-marker-12345", sent_text)
        self.assertNotIn("marker-private-67890", sent_text)
        self.assertIn("[REDACTED]", sent_text)

    def test_http_errors_are_sanitized_in_logs_and_return_no_text(self):
        import httpx
        request = httpx.Request("POST", "https://example.test/generate")
        response = httpx.Response(401, request=request, text="unit-test-secret-marker")
        http_client = MagicMock()
        http_client.post.return_value = response
        client_factory = MagicMock()
        client_factory.return_value.__enter__.return_value = http_client
        with patch.dict(os.environ, {"GEMINI_API_KEY": "unit-test-key"}), \
             patch("gemini_client.httpx.Client", client_factory), \
             self.assertLogs("gemini_client", level="WARNING") as captured:
            self.assertIsNone(gemini_client.generate_text("test prompt"))
        self.assertNotIn("unit-test-secret-marker", "\n".join(captured.output))

    def test_analysis_failure_is_nonfatal_and_sanitized(self):
        repo_data = {"file_tree": ["src/app.py"], "file_contents": {"src/app.py": "def run(): pass"}}
        with patch("analyzer.generate_text", side_effect=RuntimeError("/private/local/path")):
            result = analyze_repo(repo_data, include_ai_explanation=True)
        self.assertIn("unavailable", result["error"].lower())
        self.assertNotIn("/private/local/path", result["error"])

    def test_analyze_api_defaults_to_no_gemini_source_sharing(self):
        client = TestClient(app)
        snapshot = {
            "file_tree": ["src/app.py"],
            "file_contents": {"src/app.py": "def run(): return 1"},
            "error": None,
        }
        with patch("main.fetch_repo", return_value=snapshot), \
             patch("analyzer.generate_text") as mocked:
            response = client.post("/analyze", json={"github_url": "https://github.com/example/repo"})
        self.assertEqual(response.status_code, 200)
        self.assertIn("not enabled", response.json()["warning"])
        mocked.assert_not_called()

    def test_health_and_repository_api_do_not_expose_credentials_or_local_paths(self):
        client = TestClient(app)
        with patch.dict(os.environ, {"GEMINI_API_KEY": ""}):
            health = client.get("/health")
        self.assertEqual(health.status_code, 200)
        self.assertFalse(health.json()["gemini_configured"])
        self.assertNotIn("GEMINI_API_KEY", health.text)
        with patch("main.fetch_repo", return_value={
            "file_tree": [], "file_contents": {}, "error": "Unexpected error: /home/private/repo"
        }):
            failed = client.post("/analyze", json={"github_url": "https://github.com/example/repo"})
        self.assertEqual(failed.status_code, 502)
        self.assertNotIn("/home/private/repo", failed.text)

    def test_repository_ingestion_survives_missing_gemini_configuration(self):
        client = TestClient(app)
        snapshot = {
            "file_tree": ["src/app.py"],
            "file_contents": {"src/app.py": "def run():\n    return 1"},
            "error": None,
        }
        with patch.dict(os.environ, {"GEMINI_API_KEY": ""}), patch("main.fetch_repo", return_value=snapshot):
            response = client.post("/analyze", json={
                "github_url": "https://github.com/example/repo",
                "include_ai_explanation": True,
            })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["file_tree"], ["src/app.py"])
        self.assertIn("Gemini is unavailable", response.json()["warning"])

    def test_chat_uses_mocked_gemini_and_returns_source_bounded_answer(self):
        client = TestClient(app)
        repo_data = {"file_tree": ["src/app.py"], "file_contents": {"src/app.py": "def run():\n    return 1"}}
        with patch("main.generate_text", return_value="`src/app.py:1` defines run.") as mocked:
            response = client.post("/chat", json={
                "github_url": "https://github.com/example/repo",
                "question": "What does run do?",
                "repo_data": repo_data,
                "include_ai_explanation": True,
            })
        self.assertEqual(response.status_code, 200)
        self.assertIn("src/app.py:1", response.json()["answer"])
        self.assertIn("1: def run()", mocked.call_args.args[0])

    def test_chat_provider_error_is_sanitized(self):
        client = TestClient(app)
        with patch("main.generate_text", side_effect=RuntimeError("/private/provider/path")):
            response = client.post("/chat", json={
                "github_url": "https://github.com/example/repo",
                "question": "Explain this",
                "repo_data": {"file_tree": ["a.py"], "file_contents": {"a.py": "x = 1"}},
                "include_ai_explanation": True,
            })
        self.assertEqual(response.status_code, 500)
        self.assertNotIn("/private/provider/path", response.text)

    def test_chat_defaults_to_no_source_sharing(self):
        client = TestClient(app)
        with patch("main.generate_text") as mocked:
            response = client.post("/chat", json={
                "github_url": "https://github.com/example/repo",
                "question": "Explain this",
                "repo_data": {"file_tree": ["a.py"], "file_contents": {"a.py": "x = 1"}},
            })
        self.assertEqual(response.status_code, 403)
        mocked.assert_not_called()


def run_tests():
    """Run all tests and display results"""
    # Create test suite
    loader = unittest.TestLoader()
    suite = unittest.TestSuite()
    
    # Add all test classes
    suite.addTests(loader.loadTestsFromTestCase(TestFetchRepo))
    suite.addTests(loader.loadTestsFromTestCase(TestAnalyzeRepo))
    suite.addTests(loader.loadTestsFromTestCase(TestHelperFunctions))
    suite.addTests(loader.loadTestsFromTestCase(TestPromptCreation))
    suite.addTests(loader.loadTestsFromTestCase(TestGeminiIntegration))
    
    # Run tests with verbose output
    runner = unittest.TextTestRunner(verbosity=2)
    result = runner.run(suite)
    
    # Print summary
    print("\n" + "="*70)
    print(f"Tests run: {result.testsRun}")
    print(f"Successes: {result.testsRun - len(result.failures) - len(result.errors)}")
    print(f"Failures: {len(result.failures)}")
    print(f"Errors: {len(result.errors)}")
    print("="*70)
    
    return result.wasSuccessful()


if __name__ == "__main__":
    success = run_tests()
    exit(0 if success else 1)

# Made with Bob
