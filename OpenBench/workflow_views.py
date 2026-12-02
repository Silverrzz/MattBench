import json
import re
import uuid

from django.contrib.auth.decorators import login_required
from django.core.exceptions import ObjectDoesNotExist, PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.db.models import F, Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from django.shortcuts import redirect
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from OpenBench.models import EngineConfig, Machine, TrainingProfile, TrainingWorker, Test, Workflow, WorkflowRun
from OpenBench.training_profiles import BUILTINS, default_spec, profile_data, profiles, validate_profile
from OpenBench.training_views import enabled, error_text, schedules_for
from OpenBench.workflows import KINDS, finish, start, validate_definition


def body(request):
    if len(request.body) > 2 * 1024 ** 2:
        raise ValidationError('Workflow definition exceeds 2 MiB.')
    value = json.loads(request.body)
    if not isinstance(value, dict):
        raise ValidationError('Invalid request.')
    return value


def example(profile='standard'):
    return {'profile': profile, 'engine': '', 'steps': [], 'edges': [], 'layout': {'nodes': {}, 'viewport': {'x': 0, 'y': 0, 'zoom': 1}}}


def workflows_for(user):
    return Workflow.objects.filter(Q(owner=user) | Q(owner__isnull=True), archived=False).select_related('engine', 'owner')


def may_edit_workflow(user, workflow):
    return workflow.owner_id == user.pk or workflow.owner_id is None and user.is_superuser


@login_required(login_url='/login/')
@require_http_methods(['GET', 'POST'])
def editor(request, identifier=None, create=False):
    from OpenBench.views import render
    enabled(request.user)
    row = get_object_or_404(workflows_for(request.user), pk=identifier) if identifier else None
    if request.method == 'POST':
        try:
            data = body(request)
            if row and not may_edit_workflow(request.user, row):
                raise PermissionDenied
            if row and data.get('action') == 'archive':
                if type(data.get('version')) is not int or not Workflow.objects.filter(pk=row.pk, version=data['version'], archived=False).update(archived=True, version=F('version') + 1, updated=timezone.now()):
                    return JsonResponse({'error': 'This workflow changed. Reload before removing it.'}, status=409)
                return JsonResponse({'url': '/workflows/'})
            definition = validate_definition(data.get('definition'), draft=True)
            name = data.get('name', '').strip()
            if not name or len(name) > 128:
                raise ValidationError('Enter a workflow name of at most 128 characters.')
            scope = data.get('scope', row.scope if row else 'personal')
            if scope not in ('personal', 'engine', 'global'):
                raise ValidationError('Choose a workflow scope.')
            if scope != 'personal' and not request.user.is_superuser:
                raise PermissionDenied
            owner = request.user if scope == 'personal' else None
            engine = get_object_or_404(EngineConfig, pk=data.get('scope_engine'), enabled=True) if scope == 'engine' else None
            if row:
                if type(data.get('version')) is not int or not Workflow.objects.filter(pk=row.pk, version=data['version'], archived=False).update(name=name, definition=definition, owner=owner, engine=engine, version=F('version') + 1, updated=timezone.now()):
                    return JsonResponse({'error': 'This workflow changed. Reload before saving.'}, status=409)
                row.refresh_from_db()
            else:
                row = Workflow.objects.create(owner=owner, engine=engine, name=name, definition=definition)
            return JsonResponse({'id': str(row.pk), 'version': row.version, 'url': '/workflows/%s/' % row.pk})
        except (ValidationError, ValueError, TypeError, AttributeError) as error:
            return JsonResponse({'error': error_text(error)}, status=400)
    if not row and not create:
        rows = list(workflows_for(request.user))
        for workflow in rows:
            workflow.editable = may_edit_workflow(request.user, workflow)
        return render(request, 'workflows.html', {'page_title': 'Workflows', 'workflows': rows, 'runs': WorkflowRun.objects.filter(owner=request.user).select_related('workflow')[:50]})
    from OpenBench.schedule_builder import builder_state, schedule_dataset_stages
    schedules = []
    for schedule in schedules_for(request.user):
        state = builder_state(schedule)
        spec = state[0]
        schedules.append({'id': str(schedule.pk), 'name': schedule.name, 'profile': (schedule.settings.get('training_profile') or {}).get('id', (spec or {}).get('training_profile', 'standard')),
                          'engine': str(schedule.engine_id or ''), 'spec': spec, 'stages': schedule_dataset_stages(schedule, state)})
    from OpenBench.models import Network, OpeningBook, TrainingArtifact, TrainingCheckpoint, TrainingDataset, WorkflowArtifact
    engine_rows = list(EngineConfig.objects.filter(enabled=True))
    workers = [{'id': 'cpu:%d' % worker.pk, 'name': worker.info.get('machine_name') or 'CPU worker %d' % worker.pk} for worker in Machine.objects.filter(user=request.user).order_by('-updated')[:500]]
    workers += [{'id': 'gpu:' + str(worker.pk), 'name': worker.name + (' · CPU' if worker.info.get('backend') == 'cpu' else ' · GPU')} for worker in TrainingWorker.objects.filter(owner=request.user, enabled=True, machine__isnull=True)]
    from OpenBench.workflow_contracts import PORTS
    from OpenBench.workflow_io import fields
    profile_rows = profiles()
    if not profile_rows:
        return redirect('/training/profiles/')
    default_profile = next((profile['id'] for profile in profile_rows if profile['id'] == 'standard'), profile_rows[0]['id'])
    return render(request, 'workflow_editor.html', {'page_title': row.name if row else 'New workflow', 'workflow_data': {
        'id': str(row.pk) if row else '', 'version': row.version if row else 0, 'name': row.name if row else '', 'definition': row.definition if row else example(default_profile),
        'scope': row.scope if row else 'personal', 'scope_engine': str(row.engine_id) if row and row.engine_id else '', 'editable': not row or may_edit_workflow(request.user, row), 'may_share': request.user.is_superuser,
        'profiles': [profile_data(profile) for profile in profile_rows], 'engines': [{'id': str(engine.pk), 'name': engine.name} for engine in engine_rows], 'schedules': schedules, 'workers': workers,
        'books': [{'id': book.name, 'name': book.name, 'variants': [variant.name for variant in book.variants.all()]} for book in OpeningBook.objects.filter(enabled=True).prefetch_related('variants')],
        'networks': list(Network.objects.values('sha256', 'name', 'engine')),
        'ports': PORTS, 'setting_ports': {kind: fields(kind) for kind in KINDS}, 'schedule_defaults': {profile['id']: default_spec(profile) for profile in profile_rows},
        'datasets': [{'id': str(row.pk), 'name': row.name} for row in TrainingDataset.objects.filter(owner=request.user, archived=False)],
        'datagens': [{'id': row['pk'], 'name': '#%d - %s' % (row['pk'], row['info'] or row['dev_engine'])} for row in Test.objects.filter(author=request.user.username, test_mode='DATAGEN', deleted=False).order_by('-pk').values('pk', 'info', 'dev_engine')[:500]],
        'tunes': [{'id': row['pk'], 'name': '#%d - %s' % (row['pk'], row['info'] or row['dev_engine'])} for row in Test.objects.filter(author=request.user.username, test_mode='SPSA', deleted=False).order_by('-pk').values('pk', 'info', 'dev_engine')[:500]],
        'checkpoints': [{'id': row['pk'], 'name': '%s - SB %d' % (row['run__name'], row['superbatch'])} for row in TrainingCheckpoint.objects.filter(run__owner=request.user).values('pk', 'run__name', 'superbatch')[:500]],
        'workflow_artifacts': [{'id': row['pk'], 'name': '%s / %s' % (row['task__snapshot__node__name'], row['name'])} for row in WorkflowArtifact.objects.filter(task__owner=request.user).order_by('-pk').values('pk', 'task__snapshot__node__name', 'name')[:500]],
        'artifacts': [{'id': row['pk'], 'name': '%s / %s' % (row['run__name'], row['name'])} for row in TrainingArtifact.objects.filter(run__owner=request.user).order_by('-pk').values('pk', 'run__name', 'name')[:500]],
    }})


@login_required(login_url='/login/')
@require_http_methods(['GET', 'POST'])
def launch(request, identifier):
    enabled(request.user)
    if request.method == 'GET':
        from OpenBench.models import Network, TrainingDataset
        from OpenBench.workflow_io import node_inputs
        workflow = get_object_or_404(workflows_for(request.user), pk=identifier)
        inputs = [*workflow.definition.get('run_inputs', []), *node_inputs(workflow.definition)]
        types = {item['type'] for item in inputs}
        options = {}
        if 'engine' in types:
            options['engine'] = [{'id': str(row.pk), 'name': row.name} for row in EngineConfig.objects.filter(enabled=True)]
        if 'network' in types:
            options['network'] = [{'id': row.sha256, 'name': row.name + ' · ' + row.engine} for row in Network.objects.only('sha256', 'name', 'engine')]
        if 'dataset' in types:
            options['dataset'] = [{'id': str(row.pk), 'name': row.name} for row in TrainingDataset.objects.filter(owner=request.user, archived=False)]
        if 'schedule' in types:
            options['schedule'] = [{'id': str(row.pk), 'name': row.name} for row in schedules_for(request.user)]
        return JsonResponse({'name': workflow.name, 'version': workflow.version, 'inputs': inputs, 'options': options})
    try:
        with transaction.atomic():
            workflow = get_object_or_404(workflows_for(request.user).select_for_update(of=('self',)), pk=identifier)
            data = body(request)
            if data.get('version') != workflow.version:
                return JsonResponse({'error': 'Save and reload the current workflow version before running.'}, status=409)
            identifier = uuid.UUID(data.get("request_id", ""))
            run = WorkflowRun.objects.filter(pk=identifier, workflow=workflow, owner=request.user).first() or start(workflow, request.user, identifier, data.get('inputs', {}))
        return JsonResponse({'url': '/workflows/runs/%s/' % run.pk})
    except IntegrityError:
        return JsonResponse({'error': 'This run identifier is already in use. Reload before running.'}, status=409)
    except (ValidationError, ValueError, TypeError, AttributeError) as error:
        return JsonResponse({'error': error_text(error)}, status=400)


def run_data(run):
    nodes = {node['id']: node for node in run.snapshot['steps']}
    steps = []
    for step in run.steps.select_related('test', 'training', 'task'):
        node = nodes[step.key]
        url = '/training/%d/' % step.training_id if step.training_id else '/%s/%d/' % ('datagen' if node['kind'] == 'datagen' else 'test', step.test_id) if step.test_id else '/workflows/tasks/%d/' % step.task_id if step.task_id else ''
        elo = None
        if step.test_id and node['kind'] == 'test' and step.test.games >= 2:
            from OpenBench.stats import Elo
            lower, estimate, upper = Elo(step.test.results())
            elo = {'estimate': round(estimate, 2), 'lower': round(lower, 2), 'upper': round(upper, 2)}
        workload = node['config'].get('workload', {})
        revisions = {side: workload.get(side, {}) for side in ('dev', 'base')}
        live = {}
        if step.test_id:
            test = step.test
            live = {'games': test.games, 'wins': test.wins, 'draws': test.draws, 'losses': test.losses, 'llr': test.currentllr, 'target': test.max_games, 'mode': test.test_mode, 'approved': test.approved}
        elif step.training_id:
            training = step.training
            while training.recovery_run_id:
                training = training.recovery_run
            url = '/training/%d/' % training.pk
            metrics = training.metrics or {}
            settings = training.snapshot.get('settings', {})
            profile = settings.get('training_profile') or {}
            live = {'state': training.state, 'progress': metrics.get('progress'), 'progress_known': metrics.get('progress_known', 1), 'phase': metrics.get('preparation_step', ''), 'superbatch': metrics.get('superbatch', training.completed_superbatches), 'profile': profile.get('name') or profile.get('id', ''), 'dataset_format': settings.get('dataset_format', '')}
        elif step.task_id:
            task = step.task
            live = {'state': task.state, 'progress': task.metrics.get('progress'), 'progress_known': task.metrics.get('progress_known', 1), 'phase': task.metrics.get('preparation_step', '')}
        steps.append({'id': step.key, 'name': node['name'], 'kind': node['kind'], 'state': step.state, 'outcome': step.outcome, 'attempts': step.attempts,
                      'message': step.message, 'outputs': step.outputs, 'history': step.history, 'url': url, 'worker': node['worker'], 'task': step.task_id, 'elo': elo, 'revisions': revisions, 'live': live, 'started': step.started.isoformat() if step.started else None, 'finished': step.finished.isoformat() if step.finished else None})
    outputs = [{'id': node['config']['identifier'], 'name': node['name'], 'node': node['id'], 'field': 'node_output', 'source': node.get('inputs', {}).get('value', {}).get('node')} for node in run.snapshot['steps'] if node['kind'] == 'workflow_output']
    definitions = run.snapshot.get('input_definitions', run.snapshot.get('run_inputs', []))
    values = run.snapshot.get('input_values', {})
    labels = {}
    from OpenBench.models import Network, TrainingDataset, TrainingSchedule
    for item in definitions:
        value = values.get(item['id'])
        if not value:
            continue
        if item['type'] == 'dataset':
            labels[item['id']] = TrainingDataset.objects.filter(pk=value).values_list('name', flat=True).first() or value
        elif item['type'] == 'schedule':
            labels[item['id']] = TrainingSchedule.objects.filter(pk=value).values_list('name', flat=True).first() or value
        elif item['type'] == 'engine':
            labels[item['id']] = EngineConfig.objects.filter(pk=value).values_list('name', flat=True).first() or value
        elif item['type'] == 'network':
            labels[item['id']] = Network.objects.filter(sha256=value).values_list('name', flat=True).first() or value
    return {'id': str(run.pk), 'state': run.state, 'version': run.version, 'profile': run.snapshot['training_profile'], 'steps': steps, 'message': run.message, 'inputs': values, 'input_labels': labels, 'input_definitions': definitions, 'report': [*run.snapshot.get('report', []), *outputs], 'edges': run.snapshot.get('edges', []), 'layout': run.snapshot.get('layout', {}), 'created': run.created.isoformat(), 'finished': run.finished.isoformat() if run.finished else None}


@login_required(login_url='/login/')
@require_http_methods(['GET', 'POST'])
def detail(request, identifier):
    from OpenBench.views import render
    enabled(request.user)
    run = get_object_or_404(WorkflowRun.objects.select_related('workflow'), pk=identifier, owner=request.user)
    if request.method == 'POST':
        try:
            data = body(request)
            with transaction.atomic():
                run = WorkflowRun.objects.select_for_update().get(pk=run.pk)
                action = data.get('action')
                if action == 'pause' and run.state == 'RUNNING':
                    run.state = 'PAUSED'
                elif action == 'resume' and run.state == 'PAUSED':
                    run.state = 'RUNNING'
                elif action == 'cancel' and run.state in ('RUNNING', 'PAUSED'):
                    run.state = 'CANCELLING'
                elif action in ('approve', 'decline') and run.state in ('RUNNING', 'PAUSED'):
                    step = run.steps.select_for_update().get(key=data.get('step'), state='WAITING')
                    finish(step, 'pass' if action == 'approve' else 'fail', 'Decision recorded by workflow owner.')
                    step.save()
                else:
                    raise ValidationError('This workflow action is unavailable.')
                run.updated = timezone.now()
                run.save(update_fields=['state', 'updated'])
            return JsonResponse(run_data(run))
        except (ValidationError, ValueError, TypeError, ObjectDoesNotExist) as error:
            return JsonResponse({'error': error_text(error)}, status=400)
    if request.GET.get('format') == 'json':
        return JsonResponse(run_data(run))
    return render(request, 'workflow_run.html', {'page_title': run.workflow.name, 'run': run, 'run_data': run_data(run)})


@login_required(login_url='/login/')
@require_http_methods(['GET', 'POST'])
def training_profiles(request):
    from OpenBench.views import render
    enabled(request.user)
    error = ''
    if request.method == 'POST':
        if not request.user.is_superuser:
            raise PermissionDenied
        try:
            identifier = request.POST.get('id', '')
            name = request.POST.get('name', '').strip()
            if not re.fullmatch(r'[a-z][a-z0-9_-]{0,63}', identifier) or not name or len(name) > 128:
                raise ValidationError('Choose a profile identifier and name.')
            generator = request.POST.get('generator')
            from OpenBench.training_adapters import ADAPTERS, DATA_TOOLS
            if generator not in ADAPTERS:
                raise ValidationError('Choose a registered schedule adapter.')
            adapter = ADAPTERS[generator]
            value = {'schema': 2, 'generator': generator, 'variant': request.POST.get('variant', BUILTINS[generator]['variant']),
                     'bullet_repo': request.POST.get('bullet_repo', ''), 'bullet_ref': request.POST.get('bullet_ref', ''),
                     'features': request.POST.getlist('features') if 'schema' in request.POST else adapter['features'],
                     'optimizers': request.POST.getlist('optimizers') if 'schema' in request.POST else adapter['optimizers'],
                     'defaults': json.loads(request.POST.get('defaults', '{}')),
                     'training_settings': json.loads(request.POST.get('training_settings', '{}'))}
            if request.POST.get('rust_minimum'):
                value['rust_minimum'] = request.POST['rust_minimum']
            provider = request.POST.get('tool_kind', BUILTINS[generator]['data_tool']['kind'])
            value['data_tool'] = {'kind': provider, 'repo': request.POST.get('tool_repo', ''), 'commit': request.POST.get('tool_commit', '')}
            if DATA_TOOLS.get(provider, {}).get('combiner'):
                value['data_tool']['combiner'] = {'repo': request.POST.get('combiner_repo', BUILTINS['standard']['data_tool']['combiner']['repo']), 'commit': request.POST.get('combiner_commit', BUILTINS['standard']['data_tool']['combiner']['commit'])}
            value = validate_profile(value)
            from OpenBench.training import validate_schedule
            from OpenBench.training_profiles import profile_runtime
            candidate = {**value, 'id': identifier, 'name': name, 'version': int(request.POST.get('version', 0)) + 1}
            runtime = profile_runtime(candidate)
            validate_schedule({runtime['example_source']: 'fn main() {}'}, runtime)
            with transaction.atomic():
                current = TrainingProfile.objects.select_for_update().filter(pk=identifier).first()
                version = current.version if current else 1 if identifier in BUILTINS else 0
                if int(request.POST.get('version', 0)) != version:
                    raise ValidationError('This profile changed. Reload before saving.')
                TrainingProfile.objects.update_or_create(pk=identifier, defaults={'name': name, 'settings': value, 'version': version + 1, 'enabled': request.POST.get('enabled') == 'on'})
            return redirect('/training/profiles/')
        except (ValidationError, ValueError, TypeError) as exception:
            error = error_text(exception)
    available = profiles()
    disabled = [{**validate_profile(row.settings), 'id': row.pk, 'name': row.name, 'version': row.version, 'disabled': True} for row in TrainingProfile.objects.filter(enabled=False)]
    available = [profile_data(profile) for profile in available]
    disabled = [profile_data(profile) for profile in disabled]
    for profile in [*available, *disabled]:
        profile['feature_labels'] = [feature['short'] for feature in profile['input_features']]
        profile['source_label'] = profile['bullet_repo'].removeprefix('https://github.com/').replace('/', ' / ')
    from OpenBench.training_adapters import ADAPTERS, DATA_TOOLS, INPUT_FEATURES
    return render(request, 'training_profiles.html', {'page_title': 'Training profiles', 'profiles': available, 'disabled_profiles': disabled, 'form_error': error,
        'profile_adapters': [{'id': key, 'label': value['label']} for key, value in ADAPTERS.items()],
        'profile_features': [{'key': key, **value} for key, value in INPUT_FEATURES.items()],
        'profile_tools': [{'id': key, **value} for key, value in DATA_TOOLS.items()],
        'profile_editor_data': {'profiles': [*available, *disabled], 'templates': {key: profile_data({**value, 'id': key}) for key, value in BUILTINS.items()},
                                'tools': DATA_TOOLS, 'error': error, 'submitted': {**request.POST.dict(), 'features': request.POST.getlist('features'), 'optimizers': request.POST.getlist('optimizers')} if error else {}}})


@login_required(login_url='/login/')
@require_http_methods(['GET'])
def task_detail(request, pk, artifact_id=None):
    from OpenBench.models import WorkflowTask
    from OpenBench.training_storage import artifact_path
    from OpenBench.views import render
    enabled(request.user)
    task = get_object_or_404(WorkflowTask.objects.select_related('worker'), pk=pk, owner=request.user)
    if artifact_id:
        artifact = get_object_or_404(task.artifacts, pk=artifact_id)
        from OpenBench.utils import streaming_file_response
        response = streaming_file_response(request, artifact_path(artifact.path).open('rb'), as_attachment=True, filename=artifact.name)
        response['X-Checksum-SHA256'] = artifact.sha256
        return response
    return render(request, 'workflow_task.html', {'page_title': task.snapshot['node']['name'], 'task': task,
        'workflow_run': task.snapshot['workflow']['run'], 'configuration': json.dumps(task.snapshot['node']['config'], indent=2), 'outputs': json.dumps(task.outputs, indent=2)})
