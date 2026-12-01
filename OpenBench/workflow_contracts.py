import copy
import json
import math
import re

from django.core.exceptions import ValidationError


TYPES = ('dataset', 'parameters', 'network', 'checkpoint', 'metrics', 'artifact')
PORTS = {
    'workflow_input': ({}, {'value': 'text'}),
    'workflow_output': ({'value': 'text'}, {}),
    'datagen': ({'network': 'network?', 'parameters': 'parameters?', 'base_network': 'network?', 'base_parameters': 'parameters?'}, {'data': 'dataset', 'metrics': 'metrics'}),
    'load_data': ({}, {'data': 'dataset'}),
    'load_parameters': ({}, {'parameters': 'parameters'}),
    'load_network': ({}, {'network': 'network'}),
    'load_checkpoint': ({}, {'checkpoint': 'checkpoint', 'network': 'network'}),
    'load_artifact': ({}, {'artifact': 'artifact'}),
    'merge': ({'data': 'dataset[]'}, {'data': 'dataset'}),
    'select': ({'data': 'dataset'}, {'matched': 'dataset', 'remaining': 'dataset'}),
    'split': ({'data': 'dataset'}, {'training': 'dataset', 'validation': 'dataset', 'metrics': 'metrics'}),
    'convert': ({'data': 'dataset'}, {'data': 'dataset', 'metrics': 'metrics'}),
    'upload': ({'dataset': 'dataset'}, {'data': 'dataset'}),
    'train': ({'dataset': 'dataset?', 'checkpoint': 'checkpoint?', 'parameters': 'parameters?'}, {'network': 'network', 'checkpoint': 'checkpoint', 'metrics': 'metrics'}),
    'test': ({'network': 'network?', 'parameters': 'parameters?', 'base_network': 'network?', 'base_parameters': 'parameters?'}, {'network': 'network', 'metrics': 'metrics'}),
    'tune': ({'network': 'network?', 'parameters': 'parameters?'}, {'parameters': 'parameters', 'metrics': 'metrics'}),
    'decision': ({'source': 'metrics'}, {'metrics': 'metrics'}),
    'approval': ({}, {}),
    'task': ({'data': 'artifact[]?'}, {'artifact': 'artifact'}),
}
DEFAULT_OUTPUT = {'datagen': 'data', 'upload': 'data', 'train': 'network', 'test': 'network', 'decision': 'metrics', 'tune': 'parameters'}


def ports(node, include_outcome=True):
    inputs, outputs = copy.deepcopy(PORTS[node['kind']])
    if node['kind'] == 'workflow_input':
        outputs['value'] = 'text' if node.get('config', {}).get('type', 'text') in ('choice', 'file_patterns') else node.get('config', {}).get('type', 'text')
    elif node['kind'] == 'workflow_output':
        inputs['value'] = node.get('config', {}).get('type', 'text')
    else:
        from OpenBench.workflow_io import fields
        for name, kinds in fields(node['kind']).items():
            if name in ('parameters.dev_network', 'parameters.base_network', 'network') or name == 'dataset' and node['kind'] != 'load_data':
                continue
            inputs['setting_' + name.replace('.', '__')] = kinds[0] + '?'
    if include_outcome and node['kind'] not in ('workflow_output', 'task'):
        outputs['outcome'] = 'text'
    if node['kind'] == 'test':
        outputs.update(games='integer', llr='number', elo='number', candidate_revision='branch', baseline_revision='branch')
    if node['kind'] == 'train' and node.get('config', {}).get('stage_inputs'):
        inputs.pop('dataset')
        for stage in training_stages(node):
            inputs[stage_port(stage)] = 'dataset?'
    if node['kind'] == 'task':
        for direction, target in (('inputs', inputs), ('outputs', outputs)):
            custom = node.get('config', {}).get(direction)
            if custom is None:
                continue
            if not isinstance(custom, dict) or len(custom) > 32:
                raise ValidationError('Use at most 32 named ports.')
            target.clear()
            for name, kind in custom.items():
                if not isinstance(name, str) or not re.fullmatch(r'[a-z][a-z0-9_]{0,63}', name) or not isinstance(kind, str) or kind.removesuffix('?').removesuffix('[]') not in TYPES:
                    raise ValidationError('Invalid port name or asset type.')
                if direction == 'outputs' and kind not in TYPES:
                    raise ValidationError('Output ports require a single asset type.')
                target[name] = kind
    return inputs, outputs


def training_stages(node):
    from OpenBench.models import TrainingSchedule
    from OpenBench.schedule_builder import dataset_stages, schedule_dataset_stages
    from OpenBench.training_stage_manifest import custom_dataset_stages
    config = node.get('config', {})
    if config.get('schedule') and not config.get('spec') and 'files' not in config:
        schedule = TrainingSchedule.objects.filter(pk=config['schedule']).first()
        stages = schedule_dataset_stages(schedule) if schedule else []
    elif 'files' in config:
        stages = custom_dataset_stages(config['files'])
    elif config.get('spec'):
        stages = dataset_stages(config['spec'])
    else:
        stages = []
    return stages or [{}]


def stage_port(stage):
    return 'dataset_%s_%s' % (stage['start'], stage['end']) if stage else 'dataset_all'


def references(value):
    return value if isinstance(value, list) else [value]


def ref(value, nodes, input_type):
    if isinstance(value, str):
        source = nodes.get(value)
        output = DEFAULT_OUTPUT.get(source['kind'], next(iter(ports(source)[1]), '')) if source else ''
        if source and input_type.rstrip('?').rstrip('[]') == 'metrics' and 'metrics' in ports(source)[1]:
            output = 'metrics'
        value = {'node': value, 'port': output}
    if not isinstance(value, dict) or set(value) != {'node', 'port'} or value['node'] not in nodes or value['port'] not in ports(nodes[value['node']])[1]:
        raise ValidationError('Choose an existing output port.')
    actual = ports(nodes[value['node']])[1][value['port']]
    expected = input_type.removesuffix('?').removesuffix('[]')
    if actual != expected and expected != 'artifact' and not (actual == 'text' and expected == 'branch') and not (actual == 'integer' and expected == 'number'):
        raise ValidationError('Connect compatible asset types: %s cannot supply %s.' % (actual, expected))
    return value


def inputs(node, outputs):
    result = {}
    for name, value in node['inputs'].items():
        def resolve(item):
            asset = read(item, outputs)
            if isinstance(item, str) and not asset.get('type'):
                kind = ports(node)[0][name].removesuffix('?').removesuffix('[]')
                asset = next((entry for entry in asset.get('artifacts', {}).values() if entry.get('type') == kind), None) or legacy_asset(asset, {'dataset': 'data'}.get(kind, kind))
                if asset is None:
                    raise ValidationError('The upstream asset is unavailable.')
            return asset
        result[name] = [resolve(item) for item in value] if isinstance(value, list) else resolve(value)
    return result


def read(reference, outputs):
    if isinstance(reference, str):
        return outputs[reference]
    source = outputs[reference['node']]
    asset = source.get('artifacts', {}).get(reference['port'])
    if asset is None:
        asset = legacy_asset(source, reference['port'])
    if asset is None:
        raise ValidationError('The upstream output %s is unavailable.' % reference['port'])
    return copy.deepcopy(asset)


def legacy_asset(output, port):
    if port == 'data':
        if 'dataset' in output:
            return {'type': 'dataset', 'sources': [output['dataset']]}
        if 'test' in output:
            return {'type': 'dataset', 'sources': [{'provider': 'datagen', 'workload': output['test']}]}
    if port == 'network' and output.get('network'):
        return {'type': 'network', 'network': output['network'], 'network_name': output.get('network_name', '')}
    if port == 'metrics':
        return {'type': 'metrics', 'values': {**{key: value for key, value in output.items() if type(value) in (int, float)}, **output.get('metrics', {})}}


def publish(step, **assets):
    from OpenBench.models import WorkflowAssetPin
    for asset in assets.values():
        if asset.get('type') == 'checkpoint' and asset.get('checkpoint'):
            WorkflowAssetPin.objects.get_or_create(run=step.run, checkpoint_id=asset['checkpoint'])
        for file in asset.get('files', []):
            if file.get('provider') == 'training':
                WorkflowAssetPin.objects.get_or_create(run=step.run, artifact_id=file['artifact'])
    step.outputs = {**step.outputs, 'artifacts': {**step.outputs.get('artifacts', {}), **assets}}


def parameter_values(value):
    if not isinstance(value, dict) or not value or len(value) > 4096:
        raise ValidationError('Supply a nonempty parameter object.')
    for key, number in value.items():
        if not isinstance(key, str) or key != key.strip() or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_. -]{0,127}', key) or type(number) not in (int, float) or not math.isfinite(number):
            raise ValidationError('Parameters require simple names and finite numeric values.')
    return value


def parse_parameters(value):
    if not isinstance(value, str):
        return parameter_values(value)
    if value.lstrip().startswith('{'):
        try:
            return parameter_values(json.loads(value))
        except ValueError:
            raise ValidationError('Enter SPSA outputs as one Name, value pair per line.') from None
    result, names = {}, set()
    for index, line in enumerate(value.splitlines(), 1):
        if not line.strip():
            continue
        cells = [cell.strip() for cell in line.split(',')]
        if len(cells) != 2 or not all(cells):
            raise ValidationError('Line %d: use Name, value copied from SPSA outputs.' % index)
        name, number = cells
        if name.casefold() in names:
            raise ValidationError('Line %d: duplicate parameter %s.' % (index, name))
        try:
            if len(number) > 128:
                raise ValueError
            result[name] = int(number) if re.fullmatch(r'[+-]?\d+', number) else float(number)
        except ValueError:
            raise ValidationError('Line %d: the parameter value must be numeric.' % index) from None
        names.add(name.casefold())
    return parameter_values(result)


def apply_parameters(options, asset):
    values = parameter_values(asset['values'])
    names = {name.casefold() for name in values}
    tokens = re.findall(r'''(?:"[^"]*"|'[^']*'|[^\s"'])+''', options)
    remaining = [token for token in tokens if token.strip('"\'').split('=', 1)[0].casefold() not in names]
    return ' '.join([*remaining, *(('"%s=%s"' if ' ' in key else '%s=%s') % (key, value) for key, value in values.items())])


def metric_values(value, depth=0):
    if not isinstance(value, dict) or depth > 8 or len(value) > 256:
        raise ValidationError('Supply a metric object with at most eight levels.')
    for key, item in value.items():
        if not isinstance(key, str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_-]{0,127}', key):
            raise ValidationError('Use simple metric names.')
        if isinstance(item, dict):
            metric_values(item, depth + 1)
        elif type(item) not in (int, float) or not math.isfinite(item):
            raise ValidationError('Metrics require finite numeric values.')
    return value
