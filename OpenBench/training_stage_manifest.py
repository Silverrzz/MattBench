import json

from django.core.exceptions import ValidationError


MANIFEST = 'mattbench-stages.json'


def custom_dataset_stages(files):
    if MANIFEST not in files:
        return []
    if 'mattbench-builder.json' in files:
        raise ValidationError('Use either a custom stage manifest or a builder schedule.')
    try:
        value = json.loads(files[MANIFEST])
    except (TypeError, ValueError):
        raise ValidationError('Custom stage metadata must contain valid JSON.') from None
    if not isinstance(value, dict) or set(value) != {'version', 'stages'} or type(value['version']) is not int or value['version'] != 1:
        raise ValidationError('Custom stage metadata requires version 1 and stages.')
    stages = value['stages']
    if not isinstance(stages, list) or not 1 <= len(stages) <= 256:
        raise ValidationError('Declare between 1 and 256 custom dataset stages.')
    start = 1
    for stage in stages:
        if not isinstance(stage, dict) or set(stage) != {'start', 'end'} or any(type(stage[key]) is not int for key in ('start', 'end')) or stage['start'] != start or not start <= stage['end'] <= 10000000:
            raise ValidationError('Custom dataset stages must be consecutive superbatch ranges starting at 1.')
        start = stage['end'] + 1
    return stages
