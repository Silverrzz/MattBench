(() => {
    const dialog = document.getElementById('workflow-launch-dialog');
    if (!dialog) return;
    const form = document.getElementById('workflow-launch-form');
    const fields = document.getElementById('workflow-launch-fields');
    const error = document.getElementById('workflow-launch-error');
    const submit = form.querySelector('[type=submit]');
    const token = form.querySelector('[name=csrfmiddlewaretoken]').value;
    let workflow, requestId;
    const request = async (url, payload) => {
        const response = await fetch(url, payload ? {method: 'POST', headers: {'Content-Type': 'application/json', 'X-CSRFToken': token}, body: JSON.stringify(payload)} : {});
        const data = await response.json().catch(() => ({}));
        if (!response.ok || data.error || response.redirected) throw new Error(data.error || 'Could not start this workflow. Check your connection and sign-in.');
        return data;
    };
    for (const button of document.querySelectorAll('[data-workflow-remove]')) button.addEventListener('click', async () => {
        if (!confirm(`Remove "${button.dataset.workflowName}" from the workflow list? Existing runs will remain available.`)) return;
        button.disabled = true;
        try {
            await request(`/workflows/${button.dataset.workflowRemove}/`, {action: 'archive', version: Number(button.dataset.workflowVersion)});
            location.reload();
        } catch (cause) { alert(cause.message); button.disabled = false; }
    });
    for (const button of document.querySelectorAll('[data-workflow-run]')) button.addEventListener('click', async () => {
        button.disabled = true;
        error.textContent = ''; workflow = null; fields.replaceChildren();
        document.getElementById('workflow-launch-name').textContent = '';
        try {
            const id = button.dataset.workflowRun;
            const data = await request(`/workflows/${id}/run/`);
            workflow = {id, version: data.version}; requestId = crypto.randomUUID();
            document.getElementById('workflow-launch-name').textContent = data.name;
            MattBenchWorkflowLaunch.render(fields, data.inputs, data.options);
            dialog.showModal();
            if (!data.inputs.length) { fields.textContent = 'This workflow has no run inputs.'; fields.classList.add('is-empty'); }
            else fields.classList.remove('is-empty');
        } catch (cause) { error.textContent = cause.message; dialog.showModal(); }
        finally { button.disabled = false; }
    });
    for (const button of form.querySelectorAll('[data-launch-close]')) button.addEventListener('click', () => dialog.close());
    form.addEventListener('submit', async event => {
        event.preventDefault();
        if (!workflow || !form.reportValidity()) return;
        submit.disabled = true; error.textContent = '';
        try {
            const inputs = Object.fromEntries(new FormData(form)); delete inputs.csrfmiddlewaretoken;
            const result = await request(`/workflows/${workflow.id}/run/`, {version: workflow.version, request_id: requestId, inputs});
            location.assign(result.url);
        } catch (cause) { error.textContent = cause.message; }
        finally { submit.disabled = false; }
    });
})();
