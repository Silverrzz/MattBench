import hashlib
import json
import re
from pathlib import Path, PurePosixPath
from urllib.parse import quote, urlsplit

import requests
from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
from django.core.exceptions import ValidationError

from OpenBench.models import HuggingFaceCredential
from OpenBench.bullet import DEFAULT_BULLET_COMMIT, pinned_bullet_commit
from OpenBench.training_sources import has_multiple_sources, stage_sources


DEFAULT_SETTINGS = {
    'training_profile': {}, 'dataset_format': 'vf',
    'bullet_repo': 'https://github.com/jw1912/bullet',
    'bullet_ref': DEFAULT_BULLET_COMMIT,
    'build': ['cargo', 'build', '--release', '--manifest-path', 'crates/bullet_lib/Cargo.toml', '--example', 'mattbench', '--features', 'cuda'],
    'run': ['target/release/examples/mattbench'],
    'example_name': 'mattbench',
    'example_manifest': 'crates/bullet_lib/Cargo.toml',
    'example_source': 'examples/mattbench.rs',
    'backend': 'cuda',
    'threads': 4,
    'max_hours': 72,
    'network_glob': '**/quantised.bin',
    'network_min_bytes': 64,
    'network_max_bytes': 1073741824,
    'skip_broken_games': True,
    'fill_missing_evals': '',
    'delete_uploaded_checkpoints': True,
    'checkpoint_keep_last': 3,
    'resume_supported': False,
    'shuffle': True,
    'shuffle_seed': 42,
    'interleave': True,
    'shuffle_memory_mb': 256,
    'interleave_fan_in': 32,
    'dataset_shard_mb': 512,
    'analyse_dataset': True,
    'dataset_expansion_factor': 8,
    'disk_reserve_gb': 10,
    'execution_image': '',
}
DATA_SUFFIXES = ('.pgn.tar', '.tar', '.tar.gz', '.tgz', '.tar.bz2', '.tar.zst', '.pgn', '.pgn.bz2', '.pgn.gz', '.pgn.zst', '.vf', '.viri', '.vf.bz2', '.vf.gz', '.vf.zst', '.viri.zst', '.wf')


def default_settings():
    return {**DEFAULT_SETTINGS, 'bullet_ref': pinned_bullet_commit()}


def worker_requirement_errors(info, config, disk_required=None, dataset=None):
    errors = []
    if config.get('training_profile', {}).get('data_tool') and 'profile-dataset-tools-v1' not in info.get('capabilities', []):
        errors.append('Update this worker to install the profile’s dataset tools when claiming a workload.')
    from OpenBench.training_adapters import DATA_TOOLS
    provider = DATA_TOOLS.get(config.get('training_profile', {}).get('data_tool', {}).get('kind'))
    if provider is None:
        provider = next((tool for tool in DATA_TOOLS.values() if config.get('dataset_format', 'vf') in tool['formats']), {})
    for capability in provider.get('capabilities', []):
        if capability not in info.get('capabilities', []):
            errors.append('Update this worker to support %s (%s).' % (provider['label'], capability))
    minimum = config.get('training_profile', {}).get('rust_minimum')
    reported = re.search(r'rustc (\d+)\.(\d+)\.(\d+)', info.get('runtime', {}).get('rust', ''))
    if minimum and not info.get('execution_image') and (not reported or tuple(map(int, reported.groups())) < tuple(map(int, minimum.split('.')))) and 'rustup-toolchains-v1' not in info.get('capabilities', []):
        errors.append('This training profile requires Rust %s or newer.' % minimum)
    if dataset and has_multiple_sources(dataset) and 'multi-dataset-stages' not in info.get('capabilities', []):
        errors.append('Update this worker to support multiple datasets per stage.')
    if info.get('backend') != config['backend']:
        errors.append('GPU backend: worker reports %s; schedule requires %s.' % (info.get('backend', 'unknown'), config['backend']))
    disk = info.get('disk_gb', 0)
    required = disk_required or 0
    if disk < required:
        errors.append('Free disk: worker reports %.2f GiB; training requires %.2f GiB.' % (disk, required))
    return errors


def vault():
    key = settings.TRAINING_CREDENTIAL_KEY
    if settings.TRAINING_CREDENTIAL_KEY_FILE:
        try:
            key = Path(settings.TRAINING_CREDENTIAL_KEY_FILE).read_bytes().strip()
        except OSError:
            raise ValidationError('The credential encryption key is unavailable. Contact the administrator.') from None
    if not key:
        raise ValidationError('Hugging Face connections need a server encryption key. Ask the administrator to configure MATTBENCH_CREDENTIAL_KEY_FILE.')
    try:
        return Fernet(key)
    except (ValueError, TypeError):
        raise ValidationError('The server credential encryption key is invalid.') from None


def save_credential(user, token):
    wrapper = vault()
    if not re.fullmatch(r'hf_[A-Za-z0-9]{10,250}', token):
        raise ValidationError('Enter a Hugging Face access token.')
    try:
        response = requests.get('https://huggingface.co/api/whoami-v2', headers={'Authorization': 'Bearer ' + token}, timeout=20)
        response.raise_for_status()
        account = response.json()['name']
    except (requests.RequestException, ValueError, KeyError):
        raise ValidationError('Hugging Face could not verify this token. Check its permissions and try again.') from None
    key = Fernet.generate_key()
    HuggingFaceCredential.objects.update_or_create(user=user, defaults={
        'account': account,
        'wrapped_key': wrapper.encrypt(key).decode(),
        'ciphertext': Fernet(key).encrypt(token.encode()).decode(),
    })


def hf_token(user_id):
    credential = HuggingFaceCredential.objects.filter(user_id=user_id).first()
    if not credential:
        raise ValidationError('Connect Hugging Face in your profile first.')
    try:
        key = vault().decrypt(credential.wrapped_key.encode())
        return Fernet(key).decrypt(credential.ciphertext.encode()).decode()
    except (InvalidToken, ValueError):
        raise ValidationError('Hugging Face credentials could not be decrypted. Reconnect the account or restore the server key.') from None


def repo_id(value):
    value = value.strip().rstrip('/')
    if value.startswith('https://huggingface.co/datasets/'):
        value = value.removeprefix('https://huggingface.co/datasets/')
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,95}/[A-Za-z0-9][A-Za-z0-9_.-]{0,95}', value) or '..' in value:
        raise ValidationError('Use a Hugging Face dataset URL or namespace/dataset.')
    return value


def relative_path(value):
    if not isinstance(value, str) or not value or len(value) > 512 or '\\' in value or ':' in value:
        raise ValidationError('Use a relative file path with forward slashes.')
    path = PurePosixPath(value)
    if path.is_absolute() or any(part in ('..', '.', '.git') for part in value.split('/')) or any(ord(c) < 32 for c in value):
        raise ValidationError('File paths must stay inside the training directory.')
    return value


def validate_schedule(files, config):
    if not isinstance(files, dict) or not 1 <= len(files) <= 32:
        raise ValidationError('Upload between 1 and 32 schedule files.')
    if len(json.dumps(files).encode()) > 1024 * 1024:
        raise ValidationError('Schedule files must total less than 1 MB.')
    for name, source in files.items():
        relative_path(name)
        if not isinstance(source, str) or '\x00' in source:
            raise ValidationError('Schedules must contain text files.')
        if name != 'Cargo.lock' and not name.endswith(('.rs', '.toml', '.json', '.py', '.sh', '.txt')):
            raise ValidationError('Supported schedule files: Rust, TOML, JSON, Python, shell and text.')
    if not any(name.endswith('.rs') and source.strip() for name, source in files.items()):
        raise ValidationError('Add your Rust training schedule before saving.')
    from OpenBench.training_stage_manifest import custom_dataset_stages
    custom_dataset_stages(files)
    if isinstance(config, dict):
        config = {key: value for key, value in config.items() if key not in ('min_vram_gb', 'min_disk_gb')}
    if not isinstance(config, dict) or set(config) - set(DEFAULT_SETTINGS):
        raise ValidationError('Unknown schedule settings.')
    config = {**DEFAULT_SETTINGS, **config}
    from OpenBench.training_adapters import ADAPTERS
    if config['dataset_format'] not in {adapter['format'] for adapter in ADAPTERS.values()}:
        raise ValidationError('Choose a supported dataset format.')
    if not isinstance(config['training_profile'], dict):
        raise ValidationError('Choose a valid training profile.')
    if config['training_profile']:
        from OpenBench.training_profiles import resolve_profile
        profile = resolve_profile(config['training_profile'].get('id'), config['training_profile'])
        if any(config[key] != profile[key] for key in ('bullet_repo', 'bullet_ref')) or config['dataset_format'] != profile['format']:
            raise ValidationError('Training source and dataset format must match the selected profile.')
    if not isinstance(config['example_name'], str) or config['example_name'] and not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', config['example_name']):
        raise ValidationError('Use a simple Cargo example name, or leave it empty for a custom build.')
    if config['example_name']:
        relative_path(config['example_manifest'])
        relative_path(config['example_source'])
        if config['example_source'] not in files or not files[config['example_source']].strip():
            raise ValidationError('Add the schedule at %s, or change example_source to its file path.' % config['example_source'])
    if not re.fullmatch(r'https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', config['bullet_repo']):
        raise ValidationError('Use an HTTPS GitHub repository URL without credentials.')
    if not isinstance(config['bullet_ref'], str) or not re.fullmatch(r'[A-Za-z0-9_./-]{1,200}', config['bullet_ref']) or config['bullet_ref'].startswith('-'):
        raise ValidationError('Enter a Bullet branch, tag or commit.')
    if config['backend'] not in ('cuda', 'rocm'):
        raise ValidationError('Choose CUDA or ROCm.')
    for name in ('build', 'run'):
        command = config[name]
        if not isinstance(command, list) or not 1 <= len(command) <= 64 or any(not isinstance(arg, str) or not arg or len(arg) > 1024 or '\x00' in arg for arg in command):
            raise ValidationError('%s must be a JSON array of command arguments.' % name.capitalize())
    for name, minimum, maximum in (
        ('threads', 1, 512),
        ('max_hours', 1, 8760), ('network_min_bytes', 1, 8 * 1024 ** 3), ('network_max_bytes', 1, 8 * 1024 ** 3),
        ('checkpoint_keep_last', 0, 10000),
        ('shuffle_memory_mb', 16, 65536), ('interleave_fan_in', 2, 256),
        ('dataset_shard_mb', 4, 16384),
        ('dataset_expansion_factor', 1, 1000), ('disk_reserve_gb', 1, 10000),
    ):
        if type(config[name]) is not int or not minimum <= config[name] <= maximum:
            raise ValidationError('%s must be between %d and %d.' % (name.replace('_', ' '), minimum, maximum))
    if config['network_min_bytes'] > config['network_max_bytes']:
        raise ValidationError('Minimum network size exceeds maximum size.')
    relative_path(config['network_glob'])
    if type(config['skip_broken_games']) is not bool:
        raise ValidationError('Skip broken games must be true or false.')
    for field in ('delete_uploaded_checkpoints', 'resume_supported', 'shuffle', 'interleave', 'analyse_dataset'):
        if type(config[field]) is not bool:
            raise ValidationError('%s must be true or false.' % field)
    if type(config['shuffle_seed']) is not int or not 0 <= config['shuffle_seed'] < 2 ** 63:
        raise ValidationError('Shuffle seed must be a nonnegative 63-bit integer.')
    fill = str(config['fill_missing_evals'])
    if fill not in ('', 'prev', 'next') and not (re.fullmatch(r'-?\d{1,5}', fill) and -32768 <= int(fill) <= 32767):
        raise ValidationError('Missing evaluations: leave empty, use prev/next, or an integer from -32768 to 32767.')
    config['fill_missing_evals'] = fill
    if not isinstance(config['execution_image'], str) or config['execution_image'] and not re.fullmatch(r'[^\s]+@sha256:[a-f0-9]{64}', config['execution_image']):
        raise ValidationError('Execution images must be pinned by SHA256 digest.')
    return config


def resolve_hf_source(source, repositories, owner_id, stage):
    from huggingface_hub import HfApi
    from OpenBench.dataset_manifest import resolve_dataset
    key = (source['repo'], source['ref'])
    if key not in repositories:
        repositories[key] = HfApi(token=hf_token(owner_id)).dataset_info(source['repo'], revision=source['ref'], files_metadata=True)
    info = repositories[key]
    if not re.fullmatch(r'[0-9a-f]{40}', info.sha):
        raise ValidationError('Could not pin the dataset revision.')
    metadata = resolve_dataset(source['repo'], info, source['patterns'], hf_token(owner_id))
    files = metadata.pop('files')
    if source.get('files'):
        pinned = {file['path']: file for file in source['files']}
        files = [file for file in files if file['path'] in pinned]
        if set(pinned) != {file['path'] for file in files} or any(file['size'] != pinned[file['path']]['size'] or pinned[file['path']].get('sha256') and file.get('sha256') != pinned[file['path']]['sha256'] for file in files):
            raise ValidationError('Pinned dataset file selection changed.')
    return {**metadata, 'commit': info.sha}, [{**file, 'repo': source['repo'], 'commit': info.sha, 'stage': stage} for file in files]


def resolve_inputs(run):
    config = run.snapshot['settings']
    sources = run.dataset.get('stages') or [run.dataset]
    stages = []
    selected = []
    resolved = {}
    repositories = {}
    file_indices = {}
    for index, group in enumerate(sources):
        pinned = []
        for source in stage_sources(group):
            key = (source['repo'], source['ref'], tuple(source['patterns']))
            if key not in resolved:
                if source.get('provider'):
                    from OpenBench.workflow_assets import resolve_source
                    native = resolve_source(source, run.owner)
                    source.update(native)
                    metadata = {**native, 'manifest_present': False}
                    files = [{**file, 'repo': native['repo'], 'commit': native['commit'], 'stage': index} for file in native['files']]
                else:
                    metadata, files = resolve_hf_source(source, repositories, run.owner_id, index)
                indices = []
                for file in files:
                    file_key = (file['repo'], file['commit'], file['path'])
                    if file_key not in file_indices:
                        file_indices[file_key] = len(selected)
                        selected.append(file)
                    indices.append(file_indices[file_key])
                resolved[key] = {**metadata, 'commit': metadata['commit'], 'size': sum(file['size'] for file in files), 'file_indices': indices}
            pinned.append({**source, **resolved[key]})
        indices = list(dict.fromkeys(index for source in pinned for index in source['file_indices']))
        stages.append({**group, 'sources': pinned, 'file_indices': indices, 'size': sum(selected[i]['size'] for i in indices)} if group.get('sources') else pinned[0])
    if len(selected) > 4096:
        raise ValidationError('Select at most 4096 dataset files per run.')
    target = config.get('dataset_format', 'vf')
    incompatible = sorted({file['format'] for file in selected if file['format'] not in ('pgn', target)})
    if incompatible:
        profile = config.get('training_profile') or {}
        name = profile.get('name') or profile.get('id') or 'selected'
        raise ValidationError('The %s training profile expects %s or PGN data, but this dataset contains %s. Choose a compatible schedule/profile or dataset.' % (name, target.upper(), ', '.join(value.upper() for value in incompatible)))
    repository = config['bullet_repo'].removeprefix('https://github.com/')
    bullet_ref = run.snapshot.get('bullet_commit') if run.snapshot.get('resume') else config['bullet_ref']
    response = requests.get('https://api.github.com/repos/%s/commits/%s' % (repository, quote(bullet_ref or config['bullet_ref'], safe='')), timeout=30)
    response.raise_for_status()
    commit = response.json()['sha']
    if not re.fullmatch(r'[0-9a-f]{40}', commit):
        raise ValidationError('Could not pin the dataset and Bullet revisions.')
    snapshot = {**run.snapshot, 'bullet_commit': commit}
    dataset = {**run.dataset, **resolved[next(iter(resolved))], 'commit': stage_sources(stages[0])[0]['commit'], 'files': selected, 'size': sum(file['size'] for file in selected)}
    dataset.pop('file_indices', None)
    if run.dataset.get('stages'):
        dataset['stages'] = stages
    return snapshot, dataset


def download_access(run, file_index, stage=None):
    from huggingface_hub import get_hf_file_metadata, hf_hub_url
    from OpenBench.training_datasets import dataset_input
    dataset = dataset_input(run, stage)
    file = dataset['files'][file_index]
    if file.get('provider'):
        return {'proxy': True, 'size': file['size']}
    revision = file.get('commit', dataset['commit'])
    metadata = get_hf_file_metadata(hf_hub_url(file.get('repo', dataset['repo']), file['path'], repo_type='dataset', revision=revision), token=hf_token(run.owner_id))
    if metadata.size != file['size'] or metadata.commit_hash != revision:
        raise ValidationError('Dataset metadata changed unexpectedly.')
    if metadata.xet_file_data:
        return {'xet_hash': metadata.xet_file_data.file_hash, 'size': file['size']}
    location = urlsplit(metadata.location)
    if location.scheme != 'https' or not location.hostname:
        raise ValidationError('Invalid dataset download location.')
    if location.hostname == 'huggingface.co':
        return {'proxy': True, 'size': file['size']}
    return {'url': metadata.location, 'size': file['size']}


def xet_access(run, file_index=None, stage=None):
    from OpenBench.training_datasets import dataset_input
    dataset = dataset_input(run, stage)
    file = dataset['files'][file_index] if file_index is not None else {}
    url = 'https://huggingface.co/api/datasets/%s/xet-read-token/%s' % (file.get('repo', dataset['repo']), file.get('commit', dataset['commit']))
    response = requests.get(url, headers={'Authorization': 'Bearer ' + hf_token(run.owner_id)}, timeout=25)
    response.raise_for_status()
    result = response.json()
    return {name: result[name] for name in ('accessToken', 'exp', 'casUrl')}


def digest_file(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()
