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
        const legend = document.createElement('p');
        legend.className = 'wf-input-legend';
        legend.textContent = 'Use the connection icon beside a field to show it as a workflow input.';
        form.prepend(legend);
        for (const path of Object.keys(payload.setting_ports)) {
            if (['parameters.dev_network', 'parameters.base_network', 'dataset', 'network'].includes(path)) continue;
            const name = path === 'engine' && form.id === 'workload-form' ? 'dev_engine' : path.replace(/^parameters\./, '').replace(/^training\./, '');
            const input = form.elements.namedItem(name);
            const field = input?.closest?.('.field');
            if (!field || field.hidden) continue;
            const label = form.querySelector(`label[for="${CSS.escape(input.id)}"]`)?.textContent.trim() || name.replaceAll('_', ' ');
            const control = document.createElement('div');
            control.className = 'wf-input-control';
            input.replaceWith(control);
            const button = document.createElement('button');
            button.type = 'button'; button.className = 'wf-expose-input';
            const icon = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
            icon.setAttribute('viewBox', '0 0 20 20'); icon.setAttribute('aria-hidden', 'true');
            const line = document.createElementNS('http://www.w3.org/2000/svg', 'path');
            line.setAttribute('d', 'M6 10h8');
            const left = document.createElementNS('http://www.w3.org/2000/svg', 'circle');
            left.setAttribute('cx', '4'); left.setAttribute('cy', '10'); left.setAttribute('r', '2');
            const right = document.createElementNS('http://www.w3.org/2000/svg', 'circle');
            right.setAttribute('cx', '16'); right.setAttribute('cy', '10'); right.setAttribute('r', '2');
            icon.append(line, left, right); button.append(icon);
            const update = () => {
                const active = exposedInputs.has(path);
                button.setAttribute('aria-pressed', String(active));
                button.setAttribute('aria-label', (active ? 'Hide' : 'Expose') + ' workflow input for ' + label);
                button.title = connected.has(path) ? 'Disconnect this input on the canvas before hiding it' : active ? 'Hide workflow input for ' + label : 'Expose workflow input for ' + label;
                button.disabled = connected.has(path);
            };
            button.addEventListener('click', () => { if (exposedInputs.has(path)) exposedInputs.delete(path); else exposedInputs.add(path); update(); });
            control.append(input, button); update();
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
