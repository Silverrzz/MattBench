(() => {
    const runForm = document.getElementById('workflow-run');
    if (!runForm) return;
    const form = runForm;
    const feedback = document.getElementById('workflow-feedback');
    const container = document.getElementById('workflow-steps');
    const token = form.querySelector('[name=csrfmiddlewaretoken]').value;
    const element = (tag, text, className) => {
        const node = document.createElement(tag);
        if (text !== undefined) node.textContent = text;
        if (className) node.className = className;
        return node;
    };
    async function request(url, data) {
        const response = await fetch(url, {method: data ? 'POST' : 'GET', headers: data ? {'Content-Type': 'application/json', 'X-CSRFToken': token} : {}, body: data ? JSON.stringify(data) : undefined});
        if (!response.headers.get('Content-Type')?.includes('application/json')) throw new Error('The session is unavailable. Reload and sign in again.');
        const result = await response.json();
        if (!response.ok || result.error) throw new Error(result.error || 'Request failed.');
        return result;
    }
    let data = JSON.parse(document.getElementById('workflow-run-data').textContent);
    const endpoint = `/workflows/runs/${data.id}/`;
    async function action(value, step) {
        try { data = await request(endpoint, {action: value, step}); render(); feedback.textContent = ''; }
        catch (error) { feedback.textContent = error.message; }
    }
    function render() {
        document.getElementById('workflow-state').textContent = data.state;
        const inputSummary = document.getElementById('workflow-input-summary'), inputFields = document.getElementById('workflow-input-summary-fields');
        inputSummary.hidden = !data.input_definitions?.length; inputFields.replaceChildren();
        for (const input of data.input_definitions || []) {
            const row = element('div', undefined, 'workflow-card');
            row.append(element('strong', input.name), element('p', String(data.inputs?.[input.id] ?? 'Not set')));
            inputFields.append(row);
        }
        const report = document.getElementById('workflow-report'), reportFields = document.getElementById('workflow-report-fields');
        report.hidden = !data.report?.length; reportFields.replaceChildren();
        for (const entry of data.report || []) {
            const step = data.steps.find(row => row.id === entry.node), row = element('div', undefined, 'workflow-card');
            row.append(element('strong', entry.name));
            if (!step) row.append(element('p', 'Node unavailable'));
            else if (entry.field === 'job' && step.url) { const link = element('a', 'Open job', 'button'); link.href = step.url; row.append(link); }
            else {
                const output = step.outputs || {}, metrics = output.artifacts?.metrics?.values || output.metrics || {};
                const revision = entry.field === 'candidate_revision' ? step.revisions?.dev : entry.field === 'baseline_revision' ? step.revisions?.base : null;
                const asset = output.artifacts?.value;
                const value = entry.field === 'node_output' ? (asset?.lower !== undefined && asset?.upper !== undefined ? `${Number(asset.value).toFixed(2)} (${Number(asset.lower).toFixed(2)} to ${Number(asset.upper).toFixed(2)})` : asset?.value ?? asset?.network_name ?? asset?.network ?? asset?.values ?? (asset?.sources ? `${asset.sources.length} dataset source(s)` : asset?.checkpoint ? `Checkpoint ${asset.checkpoint}` : asset?.files ? `${asset.files.length} file(s)` : null)) : entry.field === 'state' ? step.state : entry.field === 'outcome' ? step.outcome : entry.field === 'elo' && step.elo ? `${step.elo.estimate} (${step.elo.lower} to ${step.elo.upper})` : entry.field === 'metrics' ? metrics : entry.field === 'network' ? output.network_name || output.network || output.artifacts?.network?.network_name : entry.field === 'games' || entry.field === 'llr' ? output[entry.field] ?? metrics[entry.field] : revision?.sha ? `${revision.name} · ${revision.sha}` : null;
                row.append(element('p', value === null || value === undefined || value === '' ? 'Not available yet' : typeof value === 'object' ? JSON.stringify(value, null, 2) : String(value)));
                const upstream = data.steps.find(candidate => candidate.id === entry.source);
                if (upstream?.url) { const link = element('a', 'Open source job', 'button'); link.href = upstream.url; row.append(link); }
            }
            reportFields.append(row);
        }
        for (const button of runForm.querySelectorAll('[data-run-action]')) button.disabled = button.dataset.runAction === 'pause' ? data.state !== 'RUNNING' : button.dataset.runAction === 'resume' ? data.state !== 'PAUSED' : !['RUNNING', 'PAUSED'].includes(data.state);
        container.replaceChildren();
        for (const step of data.steps) {
            const card = element('article', undefined, 'workflow-card');
            card.append(element('h2', step.name), element('p', `${step.state}${step.outcome ? ' · ' + step.outcome : ''} · Attempts: ${step.attempts}`, 'workflow-state'), element('p', step.message));
            if (step.url) { const link = element('a', 'Open job', 'button'); link.href = step.url; card.append(link); }
            if (step.state === 'WAITING') for (const [label, value] of [['Approve', 'approve'], ['Decline', 'decline']]) {
                const button = element('button', label, 'button'); button.type = 'button'; button.addEventListener('click', () => action(value, step.id)); card.append(button);
            }
            const details = element('details'); details.append(element('summary', 'Outputs, worker settings and attempts'), element('pre', JSON.stringify({outputs: step.outputs, worker: step.worker, previous_attempts: step.history}, null, 2))); card.append(details);
            container.append(card);
        }
    }
    runForm.querySelectorAll('[data-run-action]').forEach(button => button.addEventListener('click', () => action(button.dataset.runAction)));
    async function refresh() {
        try { data = await request(endpoint + '?format=json'); render(); }
        catch (error) { feedback.textContent = error.message; }
        if (['RUNNING', 'PAUSED', 'CANCELLING'].includes(data.state)) setTimeout(refresh, document.hidden ? 10000 : 3000);
    }
    render();
    setTimeout(refresh, 3000);
})();
