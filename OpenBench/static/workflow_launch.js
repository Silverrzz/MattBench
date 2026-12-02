(() => {
    function render(container, inputs, options) {
        container.replaceChildren();
        for (const item of inputs) {
            const label = document.createElement('label'); label.className = 'workflow-launch-field';
            const heading = document.createElement('span'); heading.className = 'workflow-launch-label'; heading.textContent = item.name;
            if (item.required === false) { const optional = document.createElement('span'); optional.className = 'workflow-launch-optional'; optional.textContent = 'Optional'; heading.append(optional); }
            const list = item.type === 'choice' ? (item.choices || []).map(value => ({id: value, name: value})) : options[item.type];
            const input = document.createElement(list ? 'select' : item.type === 'file_patterns' ? 'textarea' : 'input');
            input.name = item.id; input.required = item.required !== false;
            if (list) {
                input.append(new Option('Choose ' + item.name, ''));
                for (const row of list) input.append(new Option(row.name, String(row.id)));
            } else if (item.type === 'integer' || item.type === 'number') {
                input.type = 'number'; input.step = item.type === 'integer' ? '1' : 'any';
            } else if (item.type !== 'file_patterns') input.type = 'text';
            input.value = item.default ?? '';
            label.append(heading, input); container.append(label);
        }
    }
    globalThis.MattBenchWorkflowLaunch = {render};
})();
