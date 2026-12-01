import copy
import math
import re

from django.core.exceptions import ValidationError


INPUT_TYPES = ('text', 'file_patterns', 'branch', 'integer', 'number', 'choice', 'engine', 'network', 'dataset', 'schedule')
WORKLOAD_FIELDS = {
    'dev_branch': ('branch', 'text'), 'base_branch': ('branch', 'text'),
    'dev_network': ('network',), 'base_network': ('network',),
    'dev_options': ('text',), 'base_options': ('text',),
    'dev_time_control': ('text',), 'base_time_control': ('text',),
    'info': ('text',), 'priority': ('integer',), 'workload_size': ('integer',),
    'test_max_games': ('integer',), 'datagen_max_games': ('integer',),
}
REPORT_FIELDS = ('outcome', 'state', 'games', 'llr', 'elo', 'network', 'metrics', 'job', 'candidate_revision', 'baseline_revision')
OUTPUT_TYPES = ('text', 'branch', 'integer', 'number', 'engine', 'network', 'dataset', 'schedule', 'parameters', 'checkpoint', 'metrics', 'artifact')


def node_inputs(definition):
    return [{'id': node['config'].get('identifier', ''), 'name': node['name'], 'type': node['config'].get('type', 'text'), 'required': node['config'].get('required', True), 'default': node['config'].get('default', ''), 'choices': node['config'].get('choices', [])} for node in definition['steps'] if node['kind'] == 'workflow_input']


def fields(kind):
    if kind in ('test', 'tune', 'datagen'):
        return {'engine': ('engine',), **{'parameters.' + key: value for key, value in WORKLOAD_FIELDS.items()}}
    if kind == 'train':
        return {'engine': ('engine',), 'schedule': ('schedule',), 'training.name': ('text',), 'training.priority': ('integer',), 'training.workload_size': ('integer',), 'training.wdl': ('number', 'integer')}
    if kind == 'load_data':
        return {'dataset': ('dataset',), 'repo': ('text',), 'ref': ('branch', 'text'), 'filter_patterns': ('text',), 'workload': ('integer',)}
    if kind == 'load_network':
        return {'network': ('network',)}
    if kind == 'upload':
        return {'repo': ('text',), 'branch': ('branch', 'text')}
    if kind == 'decision':
        return {'value': ('number', 'integer')}
    return {}


def validate(definition):
    inputs = definition.get('run_inputs', [])
    reports = definition.get('report', [])
    if not isinstance(inputs, list) or len(inputs) > 64 or not isinstance(reports, list) or len(reports) > 64:
        raise ValidationError('Use at most 64 workflow inputs and report fields.')
    names = {}
    for item in [*inputs, *node_inputs(definition)]:
        if not isinstance(item, dict) or set(item) - {'id', 'name', 'type', 'required', 'default', 'choices'}:
            raise ValidationError('Invalid workflow input.')
        key, name, kind = item.get('id'), item.get('name'), item.get('type')
        if not isinstance(key, str) or not re.fullmatch(r'[a-z][a-z0-9_]{0,63}', key) or key in names:
            raise ValidationError('Give each workflow input a unique identifier.')
        if not isinstance(name, str) or not name.strip() or len(name) > 128 or kind not in INPUT_TYPES or type(item.get('required', True)) is not bool:
            raise ValidationError('Choose a valid name and type for each workflow input.')
        choices = item.get('choices', [])
        if not isinstance(choices, list) or len(choices) > 100 or any(not isinstance(c, str) or not c or len(c) > 256 for c in choices) or len(set(choices)) != len(choices) or kind == 'choice' and not choices:
            raise ValidationError('Choice inputs need unique, nonempty options.')
        names[key] = item
    output_names = set()
    for node in definition['steps']:
        if node['kind'] == 'workflow_output':
            identifier = node['config'].get('identifier', '')
            if not isinstance(identifier, str) or not re.fullmatch(r'[a-z][a-z0-9_]{0,63}', identifier) or identifier in output_names or node['config'].get('type', 'text') not in OUTPUT_TYPES:
                raise ValidationError('Choose a valid identifier and type for ' + node['name'] + '.')
            output_names.add(identifier)
        bindings = node.get('bindings', {})
        if not isinstance(bindings, dict):
            raise ValidationError('Invalid workflow input bindings.')
        allowed = fields(node['kind'])
        if node['kind'] == 'load_data':
            connected = set(node.get('inputs', {}))
            if 'setting_dataset' in connected and connected.intersection({'setting_repo', 'setting_ref', 'setting_workload'}) or 'setting_workload' in connected and connected.intersection({'setting_repo', 'setting_ref', 'setting_filter_patterns'}):
                raise ValidationError('Choose one data source for ' + node['name'] + '.')
        if node['kind'] in ('test', 'datagen') and node['config'].get('template') and 'parameters' not in node['config'] and any(field.startswith('parameters.') for field in bindings):
            raise ValidationError('Configure the workload before binding run inputs on ' + node['name'] + '.')
        for field, key in bindings.items():
            if field not in allowed or key not in names or names[key]['type'] not in allowed[field] and not (names[key]['type'] == 'choice' and 'text' in allowed[field]):
                raise ValidationError('Choose a compatible workflow input for ' + node['name'] + '.')
    nodes = {node['id']: node for node in definition['steps']}
    for edge in definition.get('edges', []):
        source = nodes[edge['from']]
        if source['kind'] == 'workflow_input' and source['config'].get('type') in ('network', 'dataset') and source['config'].get('required', True) is False:
            raise ValidationError('A connected network or dataset input must be required.')
    keys = {node['id'] for node in definition['steps']}
    for report in reports:
        if not isinstance(report, dict) or set(report) != {'name', 'node', 'field'} or not isinstance(report['name'], str) or not report['name'].strip() or len(report['name']) > 128 or report['node'] not in keys or report['field'] not in REPORT_FIELDS:
            raise ValidationError('Choose a name, node and supported value for every report field.')
    return copy.deepcopy(inputs), copy.deepcopy(reports)


def bind_connections(definition, values):
    nodes = {node['id']: node for node in definition['steps']}
    for node in definition['steps']:
        for port, reference in node.get('inputs', {}).items():
            if not port.startswith('setting_'):
                continue
            source = nodes[reference['node']]
            if source['kind'] != 'workflow_input' or reference['port'] != 'value':
                continue
            value = values[source['config']['identifier']]
            if value is None:
                continue
            path = port.removeprefix('setting_').replace('__', '.')
            target = node['config']
            for part in path.split('.')[:-1]:
                target = target.setdefault(part, {})
            target[path.split('.')[-1]] = value
            if path == 'schedule':
                node['config'].pop('spec', None)
                node['config'].pop('files', None)
                node['config']['schedule_mode'] = 'saved'
            elif node['kind'] == 'load_data' and path in ('dataset', 'repo', 'workload'):
                node['config']['provider'] = {'dataset': 'registry', 'repo': 'huggingface', 'workload': 'datagen'}[path]


def has_deferred_settings(node, nodes):
    return any(port.startswith('setting_') and (nodes[reference['node']]['kind'] != 'workflow_input' or reference['port'] != 'value') for port, reference in node.get('inputs', {}).items())


def bind_runtime_settings(node, inputs):
    for port, asset in inputs.items():
        if not port.startswith('setting_'):
            continue
        path = port.removeprefix('setting_').replace('__', '.')
        value = asset.get('value')
        if node['kind'] == 'load_data' and path == 'dataset' and value is None:
            sources = asset.get('sources', [])
            if len(sources) != 1 or not sources[0].get('registry_id'):
                raise ValidationError('Connect a MattBench dataset selection to ' + node['name'] + '.')
            value = sources[0]['registry_id']
        if value is None:
            continue
        target = node['config']
        for part in path.split('.')[:-1]:
            target = target.setdefault(part, {})
        target[path.split('.')[-1]] = value
        if path == 'schedule':
            node['config'].pop('spec', None)
            node['config'].pop('files', None)
            node['config']['schedule_mode'] = 'saved'
        elif node['kind'] == 'load_data' and path in ('dataset', 'repo', 'workload'):
            node['config']['provider'] = {'dataset': 'registry', 'repo': 'huggingface', 'workload': 'datagen'}[path]


def bind(definition, submitted, user):
    from OpenBench.models import EngineConfig, Network, TrainingDataset
    from OpenBench.training_views import schedules_for
    if not isinstance(submitted, dict):
        raise ValidationError('Invalid workflow input values.')
    definitions = definition.get('run_inputs', [])
    if set(submitted) - {item['id'] for item in definitions}:
        raise ValidationError('Unknown workflow input.')
    values = {}
    for item in definitions:
        key, kind = item['id'], item['type']
        value = submitted.get(key, item.get('default', ''))
        if value is None or value == '':
            if item.get('required', True):
                raise ValidationError('Enter a value for ' + item['name'] + '.')
            values[key] = None
            continue
        if kind == 'integer':
            if isinstance(value, bool) or not re.fullmatch(r'-?\d{1,12}', str(value)):
                raise ValidationError(item['name'] + ' must be an integer.')
            value = int(value)
        elif kind == 'number':
            try:
                value = float(value)
            except (TypeError, ValueError):
                raise ValidationError(item['name'] + ' must be a number.') from None
            if not math.isfinite(value):
                raise ValidationError(item['name'] + ' must be finite.')
        elif not isinstance(value, str) or len(value) > 4096 or '\0' in value:
            raise ValidationError('Invalid value for ' + item['name'] + '.')
        if kind == 'choice' and value not in item['choices']:
            raise ValidationError('Choose an allowed value for ' + item['name'] + '.')
        if kind == 'engine' and not EngineConfig.objects.filter(pk=value, enabled=True).exists():
            raise ValidationError('Choose an available engine for ' + item['name'] + '.')
        if kind == 'network' and not Network.objects.filter(sha256=value).exists():
            raise ValidationError('Choose an available network for ' + item['name'] + '.')
        if kind == 'dataset' and not TrainingDataset.objects.filter(pk=value, owner=user, archived=False).exists():
            raise ValidationError('Choose an available dataset for ' + item['name'] + '.')
        if kind == 'schedule' and not schedules_for(user).filter(pk=value).exists():
            raise ValidationError('Choose an available schedule for ' + item['name'] + '.')
        values[key] = value
    for node in definition['steps']:
        for path, key in node.get('bindings', {}).items():
            value = values[key]
            if value is None:
                continue
            config = node['config']
            parts = path.split('.')
            target = config
            for part in parts[:-1]:
                target = target.setdefault(part, {})
            target[parts[-1]] = value
            if path == 'schedule':
                config.pop('spec', None)
                config.pop('files', None)
                config['schedule_mode'] = 'saved'
            if node['kind'] == 'load_data' and path == 'dataset':
                config['provider'] = 'registry'
    return values
