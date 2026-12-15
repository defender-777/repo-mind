/* Browser integration for RepoMind's source-grounded execution-path API. */
let executionResult = null;
let executionGraphScale = 1;
let executionGraphOffset = { x: 0, y: 0 };
let executionSelectedFunction = null;

function openExecutionPathExplorer() {
    if (!currentRepoData || !currentRepoUrl) {
        showError('Analyze a repository first to explore its execution paths.');
        return;
    }
    const panel = document.getElementById('executionPathSection');
    panel.classList.add('active');
    panel.scrollIntoView({ behavior: 'smooth', block: 'start' });
    document.getElementById('executionQuestion').focus({ preventScroll: true });
}

function setExecutionStatus(message) {
    document.getElementById('executionStatus').textContent = message;
}

function setExecutionError(message) {
    document.getElementById('executionError').textContent = message || '';
}

function validateIndexPayload(data) {
    if (!data || data.success !== true || !data.status || !Array.isArray(data.status.entry_points)) {
        throw new Error('Indexing returned an incomplete response.');
    }
}

function validateTracePayload(data) {
    if (!data || data.success !== true || !data.workflow || !data.explanation ||
        !Array.isArray(data.execution_paths) || !Array.isArray(data.nodes) ||
        !Array.isArray(data.edges) || !Array.isArray(data.candidates) || !Array.isArray(data.limitations) ||
        data.execution_paths.some((path) => !path || !Array.isArray(path.steps))) {
        throw new Error('Execution-path analysis returned an incomplete response.');
    }
}

function validateSourcePayload(data) {
    if (!data || data.success !== true || typeof data.name !== 'string' ||
        typeof data.file_path !== 'string' || !Array.isArray(data.lines) ||
        data.lines.some((line) => !line || typeof line.line !== 'number' || typeof line.text !== 'string')) {
        throw new Error('Source inspection returned an incomplete response.');
    }
}

async function analyzeExecutionPath(selectedFunction = null) {
    if (!currentRepoData || !currentRepoUrl) {
        setExecutionError('Repository not loaded. Analyze a repository first.');
        return;
    }
    const question = document.getElementById('executionQuestion').value.trim();
    if (!question && !selectedFunction) {
        setExecutionError('Enter a workflow question or select a matching function.');
        return;
    }
    const button = document.getElementById('executionAnalyzeButton');
    const results = document.getElementById('executionResults');
    button.disabled = true;
    results.hidden = true;
    setExecutionError('');
    setExecutionStatus('Indexing the loaded source snapshot…');
    const snapshot = {
        repository_id: currentRepoUrl,
        file_tree: currentRepoData.file_tree || [],
        file_contents: currentRepoData.file_contents || {}
    };
    try {
        const indexResponse = await fetch(`${API_BASE}/execution-path/index`, {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(snapshot)
        });
        const indexData = await indexResponse.json().catch(() => ({}));
        if (!indexResponse.ok) throw new Error(indexData.detail || `Indexing failed (${indexResponse.status})`);
        validateIndexPayload(indexData);
        populateExecutionEntries(indexData.status.entry_points || []);
        setExecutionStatus(`Indexed ${indexData.status.files_scanned} source snapshot file(s); ${indexData.status.functions} function(s), ${indexData.status.endpoints} endpoint(s).`);

        const depth = Number(document.getElementById('executionDepth').value || 8);
        const paths = Number(document.getElementById('executionPaths').value || 5);
        const traceResponse = await fetch(`${API_BASE}/execution-path/analyze`, {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                ...snapshot,
                question: question || `Trace ${selectedFunction}`,
                selected_function: selectedFunction || executionSelectedFunction || null,
                entry_point_id: document.getElementById('executionEntryPoint').value || null,
                max_depth: depth, max_paths: paths,
                include_ai_explanation: document.getElementById('executionAiOptIn').checked
            })
        });
        const data = await traceResponse.json().catch(() => ({}));
        if (!traceResponse.ok) throw new Error(data.detail || `Execution-path analysis failed (${traceResponse.status})`);
        validateTracePayload(data);
        executionResult = data;
        renderExecutionResult(data);
        results.hidden = false;
        setExecutionStatus(data.execution_paths.length ? 'Analysis complete. Select any graph node or trace step to inspect its source.' : 'No execution path was found for this question. Select one of the source-backed candidates below.');
    } catch (error) {
        setExecutionError(error.message || 'Execution-path analysis failed.');
        setExecutionStatus('');
        console.error('Execution-path analysis error:', error);
    } finally {
        button.disabled = false;
    }
}

function populateExecutionEntries(entries) {
    const select = document.getElementById('executionEntryPoint');
    const current = select.value;
    select.replaceChildren(new Option('Auto-match', ''));
    entries.forEach((entry) => {
        const description = `${entry.name} — ${entry.certainty}`;
        select.add(new Option(description, entry.id));
    });
    if (entries.some((entry) => entry.id === current)) select.value = current;
}

function renderExecutionResult(data) {
    const summary = document.getElementById('executionSummary');
    summary.replaceChildren();
    const metrics = [
        ['Workflow', data.workflow.name],
        ['Functions', data.workflow.total_functions],
        ['Files', data.workflow.total_files],
        ['Depth', data.workflow.traversal_depth],
        ['Graph', data.workflow.graph_complete ? 'No unresolved edges in shown paths' : 'Incomplete / unresolved']
    ];
    metrics.forEach(([label, value]) => {
        const item = document.createElement('span');
        const strong = document.createElement('strong');
        strong.textContent = `${label}: `;
        item.append(strong, document.createTextNode(String(value)));
        summary.appendChild(item);
    });
    renderExecutionGraph(data);
    renderExecutionTrace(data);
    renderExecutionExplanation(data);
    renderExecutionCandidates(data);
    document.getElementById('executionSourceMeta').textContent = 'Select a trace step or graph node to inspect source and exact line references.';
    document.getElementById('executionSource').replaceChildren();
}

function renderExecutionCandidates(data) {
    const trace = document.getElementById('executionTrace');
    if (data.execution_paths.length) return;
    const wrapper = document.createElement('div');
    const intro = document.createElement('p');
    intro.textContent = data.workflow.needs_selection ? 'Question matching is uncertain. Choose a real indexed symbol:' : 'No connected path was found. Matching indexed candidates:';
    wrapper.appendChild(intro);
    (data.candidates || []).slice(0, 8).forEach((candidate) => {
        const button = document.createElement('button');
        button.type = 'button';
        button.textContent = `${candidate.name} — ${candidate.file_path}:${candidate.line}`;
        button.style.margin = '5px';
        button.addEventListener('click', () => {
            executionSelectedFunction = candidate.id;
            analyzeExecutionPath(candidate.id);
        });
        wrapper.appendChild(button);
    });
    trace.replaceChildren(wrapper);
}

function renderExecutionTrace(data) {
    const container = document.getElementById('executionTrace');
    container.replaceChildren();
    data.execution_paths.forEach((path, pathIndex) => {
        const pathHeading = document.createElement('h4');
        pathHeading.textContent = data.execution_paths.length > 1 ? `Candidate path ${pathIndex + 1}` : 'Source-grounded path';
        container.appendChild(pathHeading);
        path.steps.forEach((step) => {
            const row = document.createElement('div');
            row.className = 'trace-step';
            row.tabIndex = 0;
            const title = document.createElement('strong');
            title.textContent = `Step ${step.sequence} — ${step.name}`;
            const location = document.createElement('div');
            location.innerHTML = '';
            location.textContent = `${step.file_path || 'Unknown file'}:${step.start_line || '?'}–${step.end_line || step.start_line || '?'}`;
            const detail = document.createElement('small');
            detail.textContent = ` ${step.relationship_to_previous || 'entry'} · ${step.resolution_confidence || 'exact'}`;
            row.append(title, location, detail);
            row.addEventListener('click', () => inspectExecutionNode(step.symbol_id));
            row.addEventListener('keydown', (event) => { if (event.key === 'Enter' || event.key === ' ') inspectExecutionNode(step.symbol_id); });
            container.appendChild(row);
        });
    });
}

function renderExecutionExplanation(data) {
    const container = document.getElementById('executionExplanation');
    container.replaceChildren();
    const text = document.createElement('p');
    text.textContent = data.explanation.text || data.explanation.overview || 'No explanation is available.';
    container.appendChild(text);
    if (data.explanation.provider) {
        const attribution = document.createElement('small');
        attribution.textContent = `Optional explanation generated by ${data.explanation.provider} from the cited trace evidence.`;
        container.appendChild(attribution);
    }
    const list = document.getElementById('executionLimitations');
    list.replaceChildren();
    (data.limitations || []).forEach((limitation) => {
        const item = document.createElement('li');
        item.textContent = limitation;
        list.appendChild(item);
    });
}

function renderExecutionGraph(data) {
    const container = document.getElementById('executionGraph');
    container.replaceChildren();
    const nodes = data.nodes || [];
    if (!nodes.length) {
        const empty = document.createElement('p');
        empty.className = 'muted';
        empty.textContent = 'No graph nodes match this question.';
        container.appendChild(empty);
        return;
    }
    const depthById = new Map();
    data.execution_paths.forEach((path) => path.steps.forEach((step) => {
        const depth = step.sequence - 1;
        depthById.set(step.symbol_id, Math.min(depthById.get(step.symbol_id) ?? Infinity, depth));
    }));
    nodes.forEach((node) => { if (!depthById.has(node.id)) depthById.set(node.id, 0); });
    const groups = new Map();
    nodes.forEach((node) => {
        const depth = depthById.get(node.id) || 0;
        if (!groups.has(depth)) groups.set(depth, []);
        groups.get(depth).push(node);
    });
    groups.forEach((group) => group.sort((a, b) => (a.file_path || '').localeCompare(b.file_path || '') || (a.start_line || 0) - (b.start_line || 0) || a.id.localeCompare(b.id)));
    const positions = new Map();
    const cardWidth = 220, cardHeight = 62, columnGap = 80, rowGap = 35, left = 25, top = 25;
    let maxRows = 1;
    groups.forEach((group, depth) => {
        maxRows = Math.max(maxRows, group.length);
        group.forEach((node, row) => positions.set(node.id, { x: left + depth * (cardWidth + columnGap), y: top + row * (cardHeight + rowGap) }));
    });
    const maxDepth = Math.max(...groups.keys());
    const width = left * 2 + (maxDepth + 1) * cardWidth + maxDepth * columnGap;
    const height = top * 2 + maxRows * (cardHeight + rowGap);
    const ns = 'http://www.w3.org/2000/svg';
    const svg = document.createElementNS(ns, 'svg');
    svg.setAttribute('viewBox', `0 0 ${width} ${height}`);
    svg.setAttribute('role', 'img');
    svg.setAttribute('aria-label', 'Directed call graph from caller to callee');
    const defs = document.createElementNS(ns, 'defs');
    const marker = document.createElementNS(ns, 'marker');
    marker.setAttribute('id', 'arrowhead'); marker.setAttribute('markerWidth', '10'); marker.setAttribute('markerHeight', '7'); marker.setAttribute('refX', '9'); marker.setAttribute('refY', '3.5'); marker.setAttribute('orient', 'auto');
    const triangle = document.createElementNS(ns, 'polygon'); triangle.setAttribute('points', '0 0, 10 3.5, 0 7'); triangle.setAttribute('fill', '#9299c6');
    marker.appendChild(triangle); defs.appendChild(marker); svg.appendChild(defs);
    const viewport = document.createElementNS(ns, 'g'); viewport.id = 'executionGraphViewport';
    (data.edges || []).forEach((edge) => {
        const source = positions.get(edge.source), target = positions.get(edge.target);
        if (!source || !target) return;
        const line = document.createElementNS(ns, 'path');
        const x1 = source.x + cardWidth, y1 = source.y + cardHeight / 2;
        const x2 = target.x, y2 = target.y + cardHeight / 2;
        const middle = (x1 + x2) / 2;
        line.setAttribute('d', `M ${x1} ${y1} C ${middle} ${y1}, ${middle} ${y2}, ${x2} ${y2}`);
        line.setAttribute('class', 'graph-edge');
        line.setAttribute('aria-label', `${edge.source} calls ${edge.target}`);
        viewport.appendChild(line);
    });
    nodes.forEach((node) => {
        const point = positions.get(node.id);
        const group = document.createElementNS(ns, 'g');
        const cls = node.entity_type === 'api_endpoint' ? 'endpoint' : node.entity_type;
        group.setAttribute('class', `graph-node ${cls}`);
        group.setAttribute('transform', `translate(${point.x}, ${point.y})`);
        group.setAttribute('tabindex', '0'); group.setAttribute('role', 'button');
        group.setAttribute('aria-label', `${node.name}, ${node.file_path}:${node.start_line}`);
        const rect = document.createElementNS(ns, 'rect'); rect.setAttribute('width', cardWidth); rect.setAttribute('height', cardHeight); group.appendChild(rect);
        const label = document.createElementNS(ns, 'text'); label.setAttribute('x', '11'); label.setAttribute('y', '23'); label.textContent = String(node.name || 'symbol').slice(0, 30); group.appendChild(label);
        const detail = document.createElementNS(ns, 'text'); detail.setAttribute('x', '11'); detail.setAttribute('y', '45'); detail.textContent = `${String(node.file_path || '').split('/').pop()}:${node.start_line || '?'}`.slice(0, 32); detail.setAttribute('fill', '#c0c4d8'); group.appendChild(detail);
        group.addEventListener('click', () => inspectExecutionNode(node.id));
        group.addEventListener('keydown', (event) => { if (event.key === 'Enter' || event.key === ' ') inspectExecutionNode(node.id); });
        viewport.appendChild(group);
    });
    svg.appendChild(viewport);
    container.appendChild(svg);
    executionGraphScale = 1; executionGraphOffset = { x: 0, y: 0 }; applyExecutionGraphTransform();
    let dragging = false, last = null;
    svg.addEventListener('pointerdown', (event) => { if (event.target.closest('.graph-node')) return; dragging = true; last = { x: event.clientX, y: event.clientY }; svg.setPointerCapture(event.pointerId); });
    svg.addEventListener('pointermove', (event) => {
        if (!dragging || !last) return;
        executionGraphOffset.x += (event.clientX - last.x) / executionGraphScale;
        executionGraphOffset.y += (event.clientY - last.y) / executionGraphScale;
        last = { x: event.clientX, y: event.clientY }; applyExecutionGraphTransform();
    });
    svg.addEventListener('pointerup', () => { dragging = false; last = null; });
    svg.addEventListener('wheel', (event) => { event.preventDefault(); zoomExecutionGraph(event.deltaY < 0 ? 1.1 : 0.9); }, { passive: false });
}

function applyExecutionGraphTransform() {
    const viewport = document.getElementById('executionGraphViewport');
    if (viewport) viewport.setAttribute('transform', `translate(${executionGraphOffset.x}, ${executionGraphOffset.y}) scale(${executionGraphScale})`);
}

function zoomExecutionGraph(factor) {
    executionGraphScale = Math.max(0.45, Math.min(2.5, executionGraphScale * factor));
    applyExecutionGraphTransform();
}

function resetExecutionGraph() {
    executionGraphScale = 1; executionGraphOffset = { x: 0, y: 0 }; applyExecutionGraphTransform();
}

async function inspectExecutionNode(symbolId) {
    if (!currentRepoData || !currentRepoUrl) return;
    const meta = document.getElementById('executionSourceMeta');
    const code = document.getElementById('executionSource');
    meta.textContent = 'Loading source location…';
    code.replaceChildren();
    try {
        const response = await fetch(`${API_BASE}/execution-path/source`, {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                repository_id: currentRepoUrl, file_tree: currentRepoData.file_tree || [],
                file_contents: currentRepoData.file_contents || {}, symbol_id: symbolId
            })
        });
        const data = await response.json().catch(() => ({}));
        if (!response.ok) throw new Error(data.detail || `Source inspection failed (${response.status})`);
        validateSourcePayload(data);
        meta.textContent = `${data.name} — ${data.file_path}:${data.start_line}–${data.end_line} (${data.language})`;
        data.lines.forEach((line) => {
            const row = document.createElement('div'); row.className = 'source-line';
            const number = document.createElement('span'); number.className = 'source-line-number'; number.textContent = line.line;
            const text = document.createElement('span'); text.textContent = line.text;
            row.append(number, text); code.appendChild(row);
        });
    } catch (error) {
        meta.textContent = error.message || 'Source inspection failed.';
    }
}

document.getElementById('executionQuestion').addEventListener('keydown', (event) => {
    if (event.key === 'Enter') analyzeExecutionPath();
});
