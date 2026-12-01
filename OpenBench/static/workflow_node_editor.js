(() => {
    if (window.parent === window) return;
    let resolve;
    const initial = new Promise(done => { resolve = done; });
    let exposedInputs = new Set();
    window.addEventListener('message', event => {
        if (event.origin !== location.origin || event.source !== window.parent || event.data?.type !== 'mattbench-node-init') return;
        resolve(event.data.payload);
    });
    const send = value => window.parent.postMessage({type: 'mattbench-node-config', value}, location.origin);
    const apply = (form, values) => {
        for (const input of form.elements) {
            if (!(input.name in values)) continue;
            if (input.type === 'checkbox') input.checked = values[input.name] === true || values[input.name] === 'on';
            else if (input.type !== 'hidden' || input.name !== 'csrfmiddlewaretoken') input.value = values[input.name] ?? '';
        }
    };
    window.WorkflowNodeEditor = {receive: () => initial, send, apply};
    const ready = document.readyState === 'loading' ? new Promise(done => document.addEventListener('DOMContentLoaded', done, {once: true})) : Promise.resolve();
    Promise.all([initial, ready]).then(([payload]) => {
        exposedInputs = new Set(payload.exposed_inputs || []);
        const connected = new Set(payload.connected_inputs || []);
        const form = document.getElementById('workload-form') || document.getElementById('training-new-form');
        if (!form || !payload.setting_ports) return;
        for (const path of Object.keys(payload.setting_ports)) {
            if (['parameters.dev_network', 'parameters.base_network', 'dataset', 'network'].includes(path)) continue;
            const name = path === 'engine' && form.id === 'workload-form' ? 'dev_engine' : path.replace(/^parameters\./, '').replace(/^training\./, '');
            const input = form.elements.namedItem(name);
            const field = input?.closest?.('.field');
            if (!field || field.hidden) continue;
            const button = document.createElement('button');
            button.type = 'button'; button.className = 'wf-expose-input';
            const update = () => {
                const active = exposedInputs.has(path);
                button.textContent = active ? 'Workflow input enabled' : 'Expose workflow input';
                button.setAttribute('aria-pressed', String(active));
                button.title = connected.has(path) ? 'Disconnect this input on the canvas before hiding it.' : active ? 'Use only the configured value' : 'Show an input port on the workflow node';
                button.disabled = connected.has(path);
            };
            button.addEventListener('click', () => { if (exposedInputs.has(path)) exposedInputs.delete(path); else exposedInputs.add(path); update(); });
            field.append(button); update();
        }
    });
    document.addEventListener('submit', event => {
        if (!['workload-form', 'training-new-form'].includes(event.target.id)) return;
        event.preventDefault();
        const values = Object.fromEntries(new FormData(event.target));
        delete values.csrfmiddlewaretoken; delete values.submit;
        for (const input of event.target.querySelectorAll('input[type=checkbox][name]')) values[input.name] = event.target.id === 'workload-form' ? (input.checked ? 'on' : 'off') : input.checked;
        for (const key of Object.keys(values)) if (key.startsWith('environment-row-')) delete values[key];
        send({values, preset: typeof selectedPreset === 'undefined' ? '' : selectedPreset?.id || '', edited: typeof editedFields === 'undefined' ? [] : [...editedFields], exposed_inputs: [...exposedInputs]});
    });
    window.parent.postMessage({type: 'mattbench-node-ready'}, location.origin);
})();
