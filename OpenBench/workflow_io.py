import copy
import math
import re

from django.core.exceptions import ValidationError


INPUT_TYPES = ('text', 'branch', 'integer', 'number', 'choice', 'engine', 'network', 'dataset', 'schedule')
WORKLOAD_FIELDS = {
    'dev_branch': ('branch', 'text'), 'base_branch': ('branch', 'text'),
    'dev_network': ('network',), 'base_network': ('network',),
    'dev_options': ('text',), 'base_options': ('text',),
    'dev_time_control': ('text',), 'base_time_control': ('text',),
    'info': ('text',), 'priority': ('integer',), 'workload_size': ('integer',),
    'test_max_games': ('integer',), 'datagen_max_games': ('integer',),
}
REPORT_FIELDS = ('outcome', 'state', 'games', 'llr', 'elo', 'network', 'metrics', 'job', 'candidate_revision', 'baseline_revision')


def fields(kind):
    if kind in ('test', 'tune', 'datagen'):
        return {'engine': ('engine',), **{'parameters.' + key: value for key, value in WORKLOAD_FIELDS.items()}}
    if kind == 'train':
        return {'engine': ('engine',), 'schedule': ('schedule',), 'training.name': ('text',), 'training.priority': ('integer',), 'training.workload_size': ('integer',), 'training.wdl': ('number', 'integer')}
    if kind == 'load_data':
        return {'dataset': ('dataset',), 'repo': ('text',), 'ref': ('branch', 'text')}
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
    for item in inputs:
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
    for node in definition['steps']:
        bindings = node.get('bindings', {})
        if not isinstance(bindings, dict):
            raise ValidationError('Invalid workflow input bindings.')
        allowed = fields(node['kind'])
        if node['kind'] in ('test', 'datagen') and node['config'].get('template') and 'parameters' not in node['config'] and any(field.startswith('parameters.') for field in bindings):
            raise ValidationError('Configure the workload before binding run inputs on ' + node['name'] + '.')
        for field, key in bindings.items():
            if field not in allowed or key not in names or names[key]['type'] not in allowed[field] and not (names[key]['type'] == 'choice' and 'text' in allowed[field]):
                raise ValidationError('Choose a compatible workflow input for ' + node['name'] + '.')
    keys = {node['id'] for node in definition['steps']}
    for report in reports:
        if not isinstance(report, dict) or set(report) != {'name', 'node', 'field'} or not isinstance(report['name'], str) or not report['name'].strip() or len(report['name']) > 128 or report['node'] not in keys or report['field'] not in REPORT_FIELDS:
            raise ValidationError('Choose a name, node and supported value for every report field.')
    return copy.deepcopy(inputs), copy.deepcopy(reports)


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
