(() => {
    const form = document.getElementById('workflow-run');
    if (!form) return;
    const byId = id => document.getElementById('workflow-' + id);
    const feedback = byId('feedback'), viewport = byId('graph-viewport'), space = byId('graph-space'), world = byId('graph-world'), nodes = byId('graph-nodes'), edges = byId('graph-edges');
    const token = form.querySelector('[name=csrfmiddlewaretoken]').value;
    const make = (tag, text, className) => { const node = document.createElement(tag); if (text !== undefined) node.textContent = text; if (className) node.className = className; return node; };
    const svg = (tag, attrs) => { const node = document.createElementNS('http://www.w3.org/2000/svg', tag); for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value); return node; };
    const iconNames = {workflow_input: 'arrow-right-to-bracket', workflow_output: 'flag-checkered', load_data: 'folder-open', load_parameters: 'sliders', load_network: 'microchip', load_checkpoint: 'floppy-disk', load_artifact: 'file', datagen: 'database', merge: 'code-merge', select: 'filter', split: 'code-branch', convert: 'arrows-rotate', tune: 'sliders', task: 'terminal', upload: 'cloud-arrow-up', train: 'bolt', test: 'chess-knight', decision: 'code-branch', approval: 'hand'};
    const kindNames = {workflow_input: 'Workflow input', workflow_output: 'Workflow output', load_data: 'Load data', load_parameters: 'Load parameters', load_network: 'Load network', load_checkpoint: 'Load checkpoint', load_artifact: 'Load artifact', datagen: 'Generate data', merge: 'Merge datasets', select: 'Select files', split: 'Split dataset', convert: 'Convert dataset', tune: 'SPSA tune', task: 'Custom task', upload: 'Upload dataset', train: 'Train network', test: 'Engine test', decision: 'Condition', approval: 'Approval'};
    let data = JSON.parse(byId('run-data').textContent), selected = null, zoom = 1, dimensions = {width: 1, height: 1}, initialFit = false;
    const endpoint = `/workflows/runs/${data.id}/`;
    const title = value => String(value || '').toLowerCase().replaceAll('_', ' ').replace(/\b\w/g, char => char.toUpperCase());
    const icon = name => { const node = make('i', undefined, 'fa-solid fa-' + name); node.setAttribute('aria-hidden', 'true'); return node; };
    const tone = step => step.state === 'RUNNING' ? 'running' : step.state === 'WAITING' ? 'waiting' : step.state === 'CANCELLED' || step.outcome === 'error' || step.outcome === 'fail' ? 'error' : step.state === 'COMPLETED' ? 'done' : 'pending';
    const status = step => step.outcome ? title(step.outcome) : title(step.state);
    const number = value => Number(value || 0).toLocaleString();
    const time = value => value ? new Date(value).toLocaleString(undefined, {dateStyle: 'medium', timeStyle: 'short'}) : '—';
    function duration(start, end) {
        if (!start) return '—';
        const seconds = Math.max(0, Math.floor(((end ? new Date(end) : new Date()) - new Date(start)) / 1000));
        if (seconds < 60) return `${seconds}s`;
        if (seconds < 3600) return `${Math.floor(seconds / 60)}m ${seconds % 60}s`;
        const hours = Math.floor(seconds / 3600); return `${hours}h ${Math.floor(seconds % 3600 / 60)}m`;
    }
    function progress(step) {
        const live = step.live || {};
        if (step.state === 'RUNNING' && step.kind === 'test' && live.target > 0 && ['GAMES', 'DATAGEN'].includes(live.mode)) return {value: Math.min(100, 100 * live.games / live.target), label: `${number(live.games)} / ${number(live.target)} games`};
        if (step.state === 'RUNNING' && Number.isFinite(live.progress) && live.progress_known !== 0) return {value: Math.max(0, Math.min(100, live.progress)), label: `${live.phase || title(live.state) || 'In progress'} · ${Math.round(live.progress)}%`};
        return null;
    }
    function stepMessage(step) {
        const live = step.live || {}, amount = progress(step);
        if (amount) return amount.label;
        if (step.state === 'RUNNING' && step.kind === 'test' && live.games !== undefined) return `${number(live.games)} games · LLR ${Number(live.llr || 0).toFixed(2)}`;
        return step.message || (step.state === 'PENDING' ? 'Waiting for upstream steps' : step.state === 'SKIPPED' ? 'Route not taken' : step.state === 'WAITING' ? 'Waiting for your decision' : step.state === 'RUNNING' ? 'In progress' : step.outcome ? title(step.outcome) : title(step.state));
    }
    async function request(url, payload) {
        const response = await fetch(url, {method: payload ? 'POST' : 'GET', headers: payload ? {'Content-Type': 'application/json', 'X-CSRFToken': token} : {}, body: payload ? JSON.stringify(payload) : undefined});
        if (!response.headers.get('Content-Type')?.includes('application/json')) throw new Error('The session is unavailable. Reload and sign in again.');
        const result = await response.json();
        if (!response.ok || result.error) throw new Error(result.error || 'Request failed.');
        return result;
    }
    async function action(value, step) {
        try { data = await request(endpoint, {action: value, step}); feedback.textContent = ''; render(); }
        catch (error) { feedback.textContent = error.message; }
    }
    function badge(label, color) { const node = make('span', label, 'wr-badge'); node.dataset.tone = color; return node; }
    function stat(value, label, color) { const node = make('div', undefined, 'wr-stat'); if (color) node.dataset.tone = color; node.append(make('strong', value), make('span', label)); return node; }
    function renderOverview() {
        const counts = {done: 0, running: 0, waiting: 0, attention: 0, settled: 0};
        for (const step of data.steps) {
            if (step.state === 'COMPLETED' && !['error', 'fail', 'cancelled'].includes(step.outcome)) counts.done++;
            if (step.state === 'RUNNING') counts.running++;
            if (step.state === 'WAITING') counts.waiting++;
            if (['error', 'fail', 'cancelled'].includes(step.outcome) || step.state === 'CANCELLED') counts.attention++;
            if (['COMPLETED', 'SKIPPED', 'CANCELLED'].includes(step.state)) counts.settled++;
        }
        const runTone = data.state === 'RUNNING' ? 'running' : data.state === 'COMPLETED' ? 'done' : ['FAILED', 'CANCELLED'].includes(data.state) ? 'error' : 'waiting';
        byId('state').dataset.tone = runTone; byId('state').textContent = title(data.state);
        byId('subtitle').textContent = `Version ${data.version} · Started ${time(data.created)}${data.finished ? ' · Finished ' + time(data.finished) : ''}`;
        byId('updated').textContent = ['RUNNING', 'PAUSED', 'CANCELLING'].includes(data.state) ? 'Updates automatically' : 'Final status';
        byId('stats').replaceChildren(stat(data.steps.length, 'total steps'), stat(counts.done, 'completed'), stat(counts.running, 'running', 'running'), stat(counts.attention || counts.waiting, counts.attention ? 'need attention' : 'awaiting approval', counts.attention ? 'error' : 'waiting'));
        const percentage = data.steps.length ? Math.round(counts.settled * 100 / data.steps.length) : 0;
        byId('progress').setAttribute('aria-valuenow', percentage); byId('progress').firstElementChild.style.width = percentage + '%';
        byId('progress-label').textContent = `${counts.settled} of ${data.steps.length} steps settled`;
        for (const button of form.querySelectorAll('[data-run-action]')) {
            const value = button.dataset.runAction;
            button.hidden = value === 'pause' ? data.state !== 'RUNNING' : value === 'resume' ? data.state !== 'PAUSED' : !['RUNNING', 'PAUSED'].includes(data.state);
        }
    }
    function positions() {
        const saved = data.layout?.nodes || {}, result = {}, levels = new Map();
        const level = (id, seen = new Set()) => {
            if (levels.has(id)) return levels.get(id);
            if (seen.has(id)) return 0;
            const parents = (data.edges || []).filter(edge => edge.to === id).map(edge => edge.from);
            const value = parents.length ? 1 + Math.max(...parents.map(parent => level(parent, new Set([...seen, id])))) : 0;
            levels.set(id, value); return value;
        };
        const rows = new Map();
        for (const step of data.steps) {
            const savedPoint = saved[step.id];
            if (savedPoint && Number.isFinite(savedPoint.x) && Number.isFinite(savedPoint.y)) result[step.id] = {x: savedPoint.x, y: savedPoint.y};
            else { const column = level(step.id), row = rows.get(column) || 0; rows.set(column, row + 1); result[step.id] = {x: column * 300, y: row * 160}; }
        }
        const all = Object.values(result);
        const minX = all.length ? Math.min(...all.map(point => point.x)) : 0, minY = all.length ? Math.min(...all.map(point => point.y)) : 0;
        for (const point of all) { point.x = Math.max(0, point.x - minX) + 55; point.y = Math.max(0, point.y - minY) + 55; }
        return result;
    }
    function setZoom(value) {
        zoom = Math.max(.15, Math.min(1.6, value));
        world.style.transform = `scale(${zoom})`;
        space.style.width = Math.ceil(dimensions.width * zoom) + 'px'; space.style.height = Math.ceil(dimensions.height * zoom) + 'px';
        byId('fit').textContent = Math.round(zoom * 100) + '%';
    }
    function fit() { setZoom(Math.min(1, (viewport.clientWidth - 35) / dimensions.width, (viewport.clientHeight - 35) / dimensions.height)); viewport.scrollLeft = 0; viewport.scrollTop = 0; }
    function renderGraph() {
        const scrollX = viewport.scrollLeft, scrollY = viewport.scrollTop, focused = document.activeElement?.dataset?.step, points = positions();
        const steps = new Map(data.steps.map(step => [step.id, step]));
        nodes.replaceChildren(); edges.replaceChildren();
        const all = Object.values(points);
        dimensions = {width: Math.max(400, ...all.map(point => point.x + 280)), height: Math.max(300, ...all.map(point => point.y + 165))};
        world.style.width = dimensions.width + 'px'; world.style.height = dimensions.height + 'px';
        const rectangles = Object.entries(points).map(([id, point]) => ({id, left: point.x, top: point.y, right: point.x + 218, bottom: point.y + 105}));
        const route = window.MattBenchRouting?.create(rectangles);
        for (const edge of data.edges || []) {
            const from = points[edge.from], to = points[edge.to], source = steps.get(edge.from);
            if (!from || !to || !source) continue;
            const horizontal = Math.abs(to.x - from.x) >= Math.abs(to.y - from.y);
            const start = horizontal ? {x: from.x + (to.x >= from.x ? 218 : 0), y: from.y + 52} : {x: from.x + 109, y: from.y + (to.y >= from.y ? 105 : 0)};
            const end = horizontal ? {x: to.x + (to.x >= from.x ? 0 : 218), y: to.y + 52} : {x: to.x + 109, y: to.y + (to.y >= from.y ? 0 : 105)};
            const fallback = `M${start.x},${start.y} L${end.x},${end.y}`;
            const path = svg('path', {d: route ? route(start, end, horizontal, edge.from, edge.to).path : fallback, class: 'wr-edge'});
            path.dataset.tone = tone(source); path.dataset.active = String(!source.outcome || (edge.on || []).includes(source.outcome));
            const tooltip = svg('title', {}); tooltip.textContent = `${source.name} → ${steps.get(edge.to)?.name || 'step'}${edge.output ? ' · ' + edge.output.replaceAll('_', ' ') : ''}`; path.append(tooltip); edges.append(path);
        }
        for (const step of data.steps) {
            const point = points[step.id], button = make('button', undefined, 'wr-node');
            button.type = 'button'; button.style.left = point.x + 'px'; button.style.top = point.y + 'px'; button.dataset.tone = tone(step); button.dataset.step = step.id; button.setAttribute('aria-pressed', String(step.id === selected)); button.setAttribute('aria-label', `${step.name}: ${status(step)}. ${stepMessage(step)}`);
            const head = make('span', undefined, 'wr-node-top'), symbol = make('span', undefined, 'wr-node-icon'), copy = make('span', undefined, 'wr-node-copy');
            symbol.append(icon(iconNames[step.kind] || 'circle-nodes')); copy.append(make('span', kindNames[step.kind] || title(step.kind), 'wr-node-kind'), make('span', step.name, 'wr-node-name')); head.append(symbol, copy);
            const lower = make('span', undefined, 'wr-node-bottom'); lower.append(make('span', stepMessage(step), 'wr-node-message'), badge(status(step), tone(step))); button.append(head, lower);
            const amount = progress(step);
            if (amount) { const track = make('span', undefined, 'wr-node-progress'), fill = make('span'); fill.style.width = amount.value + '%'; track.append(fill); button.append(track); }
            button.addEventListener('click', () => { selected = step.id; renderGraph(); renderDetail(); }); nodes.append(button);
        }
        setZoom(zoom);
        if (focused) nodes.querySelector(`[data-step="${CSS.escape(focused)}"]`)?.focus({preventScroll: true});
        if (!initialFit) { initialFit = true; requestAnimationFrame(fit); } else { viewport.scrollLeft = scrollX; viewport.scrollTop = scrollY; }
    }
    function fact(list, label, value) { const row = make('div'), key = make('dt', label), result = make('dd', value); row.append(key, result); list.append(row); }
    function renderDetail() {
        const container = byId('step-detail'), step = data.steps.find(item => item.id === selected), expanded = container.querySelector('details')?.open; container.replaceChildren();
        if (!step) { container.append(make('p', 'Select a node on the map to view its progress.', 'wr-muted')); return; }
        const heading = make('div', undefined, 'wr-detail-title'), text = make('div');
        text.append(make('strong', step.name), make('small', kindNames[step.kind] || title(step.kind))); heading.append(text, badge(status(step), tone(step))); container.append(heading);
        container.append(make('p', stepMessage(step), 'wr-detail-message'));
        const amount = progress(step);
        if (amount) { const block = make('div', undefined, 'wr-detail-progress'), track = make('div', undefined, 'wr-progress-track'), fill = make('span'); fill.style.width = amount.value + '%'; track.append(fill); block.append(track, make('div', amount.label, 'wr-progress-caption')); container.append(block); }
        const facts = make('dl', undefined, 'wr-detail-facts');
        fact(facts, 'Started', time(step.started)); fact(facts, step.finished ? 'Duration' : 'Elapsed', duration(step.started, step.finished));
        if (step.attempts) fact(facts, 'Attempt', String(step.attempts));
        if (step.live?.games !== undefined) { fact(facts, 'Games', number(step.live.games)); if (step.live.mode === 'SPRT') fact(facts, 'LLR', Number(step.live.llr || 0).toFixed(2)); }
        if (step.elo) fact(facts, 'Elo estimate', `${step.elo.estimate} (${step.elo.lower} to ${step.elo.upper})`);
        if (step.live?.superbatch) fact(facts, 'Superbatch', number(step.live.superbatch));
        if (step.live?.profile) fact(facts, 'Training profile', step.live.profile);
        if (step.live?.dataset_format) fact(facts, 'Expected data', step.live.dataset_format.toUpperCase());
        container.append(facts);
        const actions = make('div', undefined, 'wr-detail-actions');
        if (step.url) { const link = make('a', 'Open job', 'wr-button'); link.href = step.url; actions.append(link); }
        if (step.state === 'WAITING') for (const [label, value] of [['Approve', 'approve'], ['Decline', 'decline']]) { const button = make('button', label, 'wr-button'); button.type = 'button'; button.addEventListener('click', () => action(value, step.id)); actions.append(button); }
        container.append(actions);
        const more = make('details'), summary = make('summary', 'Outputs and previous attempts'), pre = make('pre', JSON.stringify({outputs: step.outputs, worker: step.worker, previous_attempts: step.history}, null, 2)); more.open = Boolean(expanded); more.append(summary, pre); container.append(more);
    }
    function renderInputs() {
        const panel = byId('input-summary'), fields = byId('input-summary-fields'); panel.hidden = !data.input_definitions?.length; fields.replaceChildren();
        for (const input of data.input_definitions || []) { const row = make('div', undefined, 'wr-key-value'), value = data.input_labels?.[input.id] ?? data.inputs?.[input.id] ?? 'Not set'; row.append(make('span', input.name), make('strong', String(value))); fields.append(row); }
    }
    function reportValue(entry, step) {
        const output = step.outputs || {}, metrics = output.artifacts?.metrics?.values || output.metrics || {}, asset = output.artifacts?.value;
        const revision = entry.field === 'candidate_revision' ? step.revisions?.dev : entry.field === 'baseline_revision' ? step.revisions?.base : null;
        if (entry.field === 'node_output') {
            if (asset?.lower !== undefined && asset?.upper !== undefined) return `${Number(asset.value).toFixed(2)} (${Number(asset.lower).toFixed(2)} to ${Number(asset.upper).toFixed(2)})`;
            return asset?.value ?? asset?.network_name ?? asset?.network ?? asset?.values ?? (asset?.sources ? `${asset.sources.length} dataset source(s)` : asset?.checkpoint ? `Checkpoint ${asset.checkpoint}` : asset?.files ? `${asset.files.length} file(s)` : null);
        }
        if (entry.field === 'state') return title(step.state);
        if (entry.field === 'outcome') return step.outcome ? title(step.outcome) : null;
        if (entry.field === 'elo') return step.elo ? `${step.elo.estimate} (${step.elo.lower} to ${step.elo.upper})` : null;
        if (entry.field === 'metrics') return Object.keys(metrics).length ? metrics : null;
        if (entry.field === 'network') return output.network_name || output.network || output.artifacts?.network?.network_name;
        if (entry.field === 'games' || entry.field === 'llr') return output[entry.field] ?? metrics[entry.field] ?? step.live?.[entry.field];
        return revision?.sha ? `${revision.name} · ${revision.sha}` : null;
    }
    function renderReport() {
        const panel = byId('report'), fields = byId('report-fields'); panel.hidden = !data.report?.length; fields.replaceChildren();
        for (const entry of data.report || []) {
            const step = data.steps.find(row => row.id === entry.node), row = make('div', undefined, 'wr-report-item'); row.append(make('span', entry.name));
            let value = step ? reportValue(entry, step) : null;
            if (entry.field === 'job' && step?.url) value = 'Job available';
            row.append(make('strong', value === null || value === undefined || value === '' ? 'Not available yet' : typeof value === 'object' ? Object.entries(value).map(([key, item]) => `${key}: ${item}`).join('\n') : String(value)));
            const upstream = data.steps.find(candidate => candidate.id === entry.source), url = entry.field === 'job' ? step?.url : upstream?.url;
            if (url) { const link = make('a', 'Open source job ↗'); link.href = url; row.append(link); }
            fields.append(row);
        }
    }
    function render() {
        if (!selected || !data.steps.some(step => step.id === selected)) selected = (data.steps.find(step => step.state === 'WAITING') || data.steps.find(step => step.state === 'RUNNING') || data.steps.find(step => tone(step) === 'error') || data.steps[0])?.id || null;
        renderOverview(); renderGraph(); renderDetail(); renderInputs(); renderReport();
    }
    form.querySelectorAll('[data-run-action]').forEach(button => button.addEventListener('click', () => action(button.dataset.runAction)));
    byId('zoom-out').addEventListener('click', () => setZoom(zoom / 1.2)); byId('zoom-in').addEventListener('click', () => setZoom(zoom * 1.2)); byId('fit').addEventListener('click', fit);
    async function refresh() {
        try { data = await request(endpoint + '?format=json'); feedback.textContent = ''; render(); }
        catch (error) { feedback.textContent = error.message; }
        if (['RUNNING', 'PAUSED', 'CANCELLING'].includes(data.state)) setTimeout(refresh, document.hidden ? 10000 : 3000);
    }
    render();
    if (['RUNNING', 'PAUSED', 'CANCELLING'].includes(data.state)) setTimeout(refresh, 3000);
})();
