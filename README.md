# RepoMind

**AI-Powered GitHub Repository Onboarding Copilot**

RepoMind helps developers inspect GitHub repositories through bounded source ingestion, deterministic static analysis, and optional Gemini explanations. It generates architecture and module summaries, answers source-grounded questions, and traces execution paths without running repository code.

---

## Problem Statement

Onboarding to a new codebase is time-consuming and challenging:
- **Information Overload**: Large repositories with hundreds of files are overwhelming
- **Lack of Documentation**: Many projects have outdated or incomplete documentation
- **Context Switching**: Developers spend hours navigating code to understand architecture
- **Knowledge Gaps**: Understanding key flows and module relationships takes significant time

**RepoMind solves this** by providing instant, AI-powered insights into any GitHub repository, reducing onboarding time from hours to minutes.

---

##  Key Features

### **Architecture Summary**
Automatically generates a comprehensive overview of:
- Project purpose and type (web app, library, CLI tool, etc.)
- Primary programming languages and frameworks
- Complete tech stack (frontend, backend, database)
- Architecture patterns (MVC, microservices, monolithic)
- Key dependencies and technologies

### **Module Breakdown**
Provides detailed analysis of:
- Main directories and logical modules (5-8 key components)
- Purpose and contents of each module
- Inter-module relationships and dependencies
- Code organization patterns

###  **Key Flows Analysis**
Explains 2-3 critical workflows such as:
- Authentication/authorization flows
- API request handling
- Data processing pipelines
- User interaction patterns
- Build and deployment processes

###  **Interactive Chat Q&A**
Ask questions about the repository and get instant AI-powered answers:
- "What is the main purpose of this repository?"
- "How does authentication work?"
- "What are the main API endpoints?"
- "Where is the database configuration?"

---

##  Tech Stack

### Backend
- **FastAPI** - Modern, fast Python web framework
- **GitPython** - Repository cloning and file extraction
- **httpx** - HTTP client for Gemini REST calls
- **python-dotenv** - Environment variable management

### AI explanations
- **Google Gemini GenerateContent API** - Optional natural-language explanations
- **Model**: `GEMINI_MODEL` (defaults to `gemini-3.5-flash-lite`)
- **Credential**: `GEMINI_API_KEY`, read by the backend only

### Frontend
- **Vanilla JavaScript** - Lightweight, no framework overhead
- **Modern CSS** - Gradient backgrounds, glassmorphism effects
- **Responsive Design** - Mobile-friendly interface

---

##  Setup Instructions

### Prerequisites
- Python 3.11 or higher (required by the pinned Tree-sitter language pack)
- Git installed on your system
- A Gemini API key for natural-language explanations; deterministic repository loading and Explorer tracing work without it

### 1. Clone the Repository
```bash
git clone https://github.com/defender-777/repo-mind.git
cd repo-mind
```

### 2. Install Dependencies
```bash
python -m venv .venv
source .venv/bin/activate
pip install -r backend/requirements.txt
```

### 3. Configure Environment Variables
Copy the placeholder template to a local backend environment file:

```bash
cp backend/.env.example backend/.env
```

The backend loads `backend/.env` relative to the project location, regardless of the shell's current directory. Set `GEMINI_API_KEY` in `backend/.env` for local development or in the backend runtime's secure environment settings. The template contains placeholders only. Never commit a real key or send it to browser code. Optional settings are `GEMINI_MODEL`, `GEMINI_API_TIMEOUT_SECONDS`, `CORS_ALLOWED_ORIGINS`, and `PORT`.

### 4. Start the application
```bash
cd backend && python -m uvicorn main:app --reload --port 8000
```

Open `http://localhost:8000`. FastAPI serves both the browser UI and API from the same origin. API documentation is at `http://localhost:8000/docs`.

---

##  API Documentation

### Health Check
```http
GET /health
```
Returns API status.

### Analyze Repository
```http
POST /analyze
Content-Type: application/json

{
  "github_url": "https://github.com/user/repo",
  "include_ai_explanation": false
}
```

`include_ai_explanation` defaults to `false`. Set it to `true` only after approving transmission of selected repository excerpts to Google Gemini. In the browser UI, the equivalent consent checkbox is off by default. Common credential assignments, common API-token formats, and PEM private-key blocks are redacted best-effort before provider requests; this cannot guarantee detection of every secret, so review the repository before opting in. Repository ingestion and deterministic Explorer tracing do not require Gemini.

**Response:**
```json
{
  "file_tree": ["README.md", "src/main.py", ...],
  "file_contents": {
    "README.md": "# Project Title\n..."
  },
  "architecture_summary": "This is a Python web application...",
  "module_breakdown": "Main modules include...",
  "key_flows": "Key flows: 1. Authentication...",
  "error": null,
  "warning": null
}
```

### Chat Q&A
```http
POST /chat
Content-Type: application/json

{
  "github_url": "https://github.com/user/repo",
  "question": "What is the main purpose of this repository?",
  "include_ai_explanation": true,
  "repo_data": {
    "file_tree": [...],
    "file_contents": {...}
  }
}
```

**Interactive API Documentation:** Visit `http://localhost:8000/docs` for Swagger UI

---

## Configuration and security

The Gemini key is read only by the backend from `GEMINI_API_KEY` and is sent to Google in the `x-goog-api-key` header. It is not included in application responses or logs. The repository ignores `.env` files and includes `.env.example` with placeholders only. AI calls are opt-in for repository summaries and chat; Explorer explanations also require their own explicit opt-in.

Older Git history contains a previously committed backend environment file. Rotate any credentials that may have appeared there. Removing a file from the current tree does not erase it from Git history.

## 📁 Project Structure

```
repomind/
├── backend/
│   ├── main.py              # FastAPI application and endpoints
│   ├── repo_handler.py      # GitHub repository cloning and file extraction
│   ├── analyzer.py          # Gemini summaries with source-grounded prompts
│   ├── gemini_client.py     # Backend-only Gemini REST client
│   ├── requirements.txt     # Python dependencies
├── frontend/
│   └── index.html           # Single-page web application
├── bob_sessions/            # Development session logs with IBM Bob
└── README.md                # This file
```

---

## Features in Action

1. **Paste any GitHub URL** into the input field
2. **Optionally enable Gemini source sharing** before asking for AI-generated summaries or chat answers; otherwise, continue with repository ingestion and deterministic Explorer analysis only
3. **View comprehensive insights** in three organized panels
4. **Ask questions** using the interactive chat interface
5. **Get source-grounded answers** powered by Gemini when the backend key is configured

### Separate frontend origin (optional)

FastAPI serves the frontend and API from one origin by default. If you serve `frontend/index.html` separately during development, set the frontend API base with the `api` query parameter, for example `http://127.0.0.1:3000/?api=http://127.0.0.1:8000`. The backend must allow that exact frontend origin in `CORS_ALLOWED_ORIGINS` (comma-separated origins); never put the Gemini key in the frontend or in the query string.

---


---

## Execution Path Explorer

The Execution Path Explorer complements architecture summaries and chat with deterministic, source-grounded call tracing. It parses source text returned by the existing repository analysis flow; it never imports or executes repository code. The Explorer is integrated into the browser app and prompts users to analyze a repository before tracing.

Supported source languages are Python (`.py`), JavaScript (`.js`, `.jsx`), TypeScript (`.ts`), and TypeScript JSX (`.tsx`). Tree-sitter extracts functions, methods, classes, route declarations, imports, and calls. The resolver connects same-file and imported definitions conservatively, records confidence and unresolved edges, and does not connect unrelated same-named functions across files.

```mermaid
flowchart LR
  A[Loaded repository snapshot] --> B[Bounded source discovery]
  B --> C[Tree-sitter parsers]
  C --> D[Symbols, routes, calls, imports]
  D --> E[Conservative symbol resolver]
  E --> F[Directed NetworkX graph]
  F --> G[Question matching and bounded path tracing]
  G --> H[Trace, source references, limitations]
  H --> I[Interactive browser graph and source panel]
  H -. optional, user-selected .-> J[Gemini explanation]
```

### Use and API

1. Start the FastAPI backend and load a repository in the existing browser UI.
2. Select **Execution Path Explorer**, enter a question (for example, `Trace POST /api/login`), optionally choose an entry point, then select **Analyze path**.
3. Select a graph node or trace step to view its source excerpt and line numbers. Arrows point from caller to callee; route nodes point to their handlers. Unresolved calls are shown as unresolved rather than guessed.
4. Gemini explanation is off by default. Selecting the opt-in sends only excerpts, references, unresolved calls, and limitations from the computed trace. If Gemini is unconfigured or unavailable, the deterministic trace still returns.

The API uses the file snapshot already returned to the client by `POST /analyze`:

```http
POST /execution-path/analyze
Content-Type: application/json
```

```json
{
  "repository_id": "https://github.com/example/project",
  "question": "Trace POST /api/login",
  "file_tree": ["routes/auth.py", "services/auth.py"],
  "file_contents": {
    "routes/auth.py": "@app.post('/api/login')\ndef login(payload): ...",
    "services/auth.py": "def authenticate_user(payload): ..."
  },
  "max_depth": 8,
  "max_paths": 5,
  "include_ai_explanation": false
}
```

The response contains `workflow`, `execution_paths` with ordered source-referenced steps, graph `nodes` and `edges`, `candidates` when matching is ambiguous or no query tokens match, `entry_points`, deterministic `explanation.overview`, `limitations`, and `index_status`. An unmatched question returns no trace and offers real indexed symbols for explicit selection. Each step includes its symbol identifier, source path, start/end lines, edge relationship, and resolution confidence. `POST /execution-path/index` indexes and reports snapshot status; `GET /execution-path/status?repository_id=...` retrieves the latest in-memory status; `POST /execution-path/source` returns line-numbered source for a selected symbol.

Representative response shape (counts and locations depend on the loaded snapshot):

```json
{
  "success": true,
  "workflow": {
    "name": "authenticate_user",
    "entry_point": "POST /api/login",
    "total_functions": 3,
    "total_files": 3,
    "traversal_depth": 2,
    "graph_complete": false,
    "needs_selection": false
  },
  "execution_paths": [{
    "steps": [{
      "sequence": 1,
      "name": "POST /api/login",
      "symbol_id": "route::POST /api/login::routes/auth.py:12",
      "file_path": "routes/auth.py",
      "start_line": 12,
      "end_line": 12,
      "relationship_to_previous": "entry",
      "resolution_confidence": "exact"
    }]
  }],
  "nodes": [],
  "edges": [],
  "candidates": [],
  "limitations": ["Unresolved calls remain unconnected rather than guessed."]
}
```

### Graph direction and limitations

- `caller → callee`: a syntactic call resolved to an indexed definition.
- `API endpoint → handler`: a detected route declaration resolved to its local handler.
- `unresolved node`: a call site whose target could not be conservatively resolved.
- `class → method` and `subclass → base class`: structural relationships.

The existing repository ingestion returns a bounded snapshot (up to 50 content files, with its existing per-file limit). The Explorer cannot analyze source that is absent from that snapshot; omitted paths and parser failures are reported. The API also bounds per-request source volume, file count, path length, traversal depth, and returned paths. In-memory indexes are content-fingerprinted and bounded to eight repository snapshots. Dynamic dispatch, reflection, framework middleware, runtime-selected branches, and behavior of external dependencies may not appear in the graph; static analysis is not a guarantee of runtime execution.

### Dependencies and tests

`backend/requirements.txt` (or the root `requirements.txt` for the Streamlit installation) adds NetworkX and `tree-sitter-language-pack==2.2.0`. Install with `pip install -r backend/requirements.txt` and run the backend tests with:

```bash
cd backend
python -m unittest discover -v
```

The test suite includes Tree-sitter extraction for all supported languages, route detection, import resolution, unresolved symbols, graph/path traversal, cycle and size limits, API contracts, source inspection, and existing RepoMind regression tests.

## License

This project is licensed under the MIT License.

---

## Acknowledgments

- **IBM Bob** for accelerating the development process
- **FastAPI** for the excellent web framework
- **GitPython** for seamless Git integration

---
