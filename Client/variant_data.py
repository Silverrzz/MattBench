import bz2
import gzip
import json
import multiprocessing
import os
import random
import re
import shutil
import subprocess
import tarfile
import time
from concurrent.futures import ProcessPoolExecutor
from contextlib import ExitStack
from pathlib import Path
from queue import Empty

try:
    from .training_data import publish_prepared
except ImportError:
    from training_data import publish_prepared


HEADER = b'WAKF\x01\x00\x00\x00'


class MergeReporter:
    def __init__(self, stop):
        self.stop = stop
        self.calls = 0

    def check(self):
        self.calls += 1
        if self.calls % 2048 == 0 and self.stop.is_set():
            raise RuntimeError('Wakformat preparation stopped.')


def merge_group(task):
    group_index, inputs, destination, seed, randomise, stop, updates = task
    rng = random.Random(seed)
    reporter = MergeReporter(stop)
    remaining = [count for _, count in inputs]
    iterators = [iter(games(Path(path), reporter)) for path, _ in inputs]
    total = sum(remaining)
    try:
        with Path(destination).open('wb') as output:
            output.write(HEADER)
            for left in range(total, 0, -1):
                ticket = rng.randrange(left) if randomise else 0
                index = 0
                while ticket >= remaining[index]:
                    ticket -= remaining[index]
                    index += 1
                output.write(next(iterators[index]))
                remaining[index] -= 1
                done = total - left + 1
                if done % 8192 == 0:
                    if stop.is_set():
                        raise RuntimeError('Wakformat preparation stopped.')
                    updates.put((group_index, done))
        updates.put((group_index, total))
    finally:
        for iterator in iterators:
            iterator.close()
    return destination, total


def games(path, reporter):
    with path.open('rb') as source:
        if source.read(8) != HEADER:
            raise RuntimeError('Unsupported Wakformat header: ' + path.name)
        buffer = bytearray()
        start = 0
        end = False
        while True:
            reporter.check()
            while len(buffer) - start < 32 and not end:
                if start:
                    del buffer[:start]
                    start = 0
                block = source.read(1024 * 1024)
                end = not block
                buffer.extend(block)
            if len(buffer) - start < 32:
                if len(buffer) != start:
                    raise RuntimeError('Truncated Wakformat game header.')
                return
            records = start + 32
            cursor = records
            while True:
                marker = buffer.find(b'\0' * 5, cursor)
                while marker >= 0 and (marker - records) % 5:
                    marker = buffer.find(b'\0' * 5, marker + 1)
                if marker >= 0:
                    if marker - start > 4 * 1024 ** 2:
                        raise RuntimeError('Wakformat game exceeds 4 MiB.')
                    finish = marker + 5
                    yield bytes(buffer[start:finish])
                    start = finish
                    break
                if len(buffer) - start > 4 * 1024 ** 2 + 5:
                    raise RuntimeError('Wakformat game exceeds 4 MiB.')
                if end:
                    raise RuntimeError('Truncated Wakformat move record.')
                cursor = max(records, len(buffer) - 4)
                block = source.read(1024 * 1024)
                end = not block
                buffer.extend(block)


def build_tool(directory, environment, reporter, command):
    existing = reporter.job.get('worker_info', {}).get('wakformat_path')
    if existing:
        return Path(existing)
    specification = reporter.job['snapshot']['settings']['training_profile']['data_tool']
    root = directory / 'wakformat-tool'
    root.mkdir()
    command(['git', 'init', str(root)], directory, environment, reporter, trusted=True)
    command(['git', '-C', str(root), 'fetch', '--depth=1', specification['repo'], specification['commit']], directory, environment, reporter, trusted=True)
    command(['git', '-C', str(root), 'checkout', '--detach', 'FETCH_HEAD'], directory, environment, reporter, trusted=True)
    arguments = ['cargo', 'build', '--release', '--locked']
    info = reporter.job['worker_info']
    if info.get('execution_image'):
        args = ['docker', 'run', '--rm', '--init', '--user', '%d:%d' % (os.getuid(), os.getgid()), '--mount', 'type=bind,src=%s,dst=%s' % (reporter.directory, reporter.directory), '--workdir', str(root)]
        for key in ('HOME', 'CARGO_HOME', 'CARGO_TARGET_DIR'):
            args += ['--env', key + '=' + environment[key]]
        arguments = args + [info['execution_image'], *arguments]
    command(arguments, root, environment, reporter, trusted=True)
    target = Path(environment['CARGO_TARGET_DIR']) / 'release' / ('wakformat.exe' if os.name == 'nt' else 'wakformat')
    if not target.is_file():
        raise RuntimeError('Wakformat build produced no executable.')
    return target


def convert(paths, directory, tool, environment, reporter, command):
    target = directory / 'wakformat'
    target.mkdir()
    output = []
    expanded = 0
    limit = reporter.job['dataset']['size'] * reporter.job['snapshot']['settings'].get('dataset_expansion_factor', 8)
    def copy_limited(source, destination):
        nonlocal expanded
        while block := source.read(1024 * 1024):
            reporter.check()
            expanded += len(block)
            if expanded > limit:
                raise RuntimeError('DuckChess archive exceeds its expansion budget.')
            destination.write(block)
    def one(path, name):
        index = len(output)
        destination = target / ('%05d.wf' % index)
        if name.lower().endswith('.wf'):
            shutil.copyfile(path, destination)
        else:
            args = [str(tool), 'pgn2wf', str(path), '--output', str(destination), '--threads', str(reporter.job['worker_info']['threads'])]
            config = reporter.job['snapshot']['settings']
            if config.get('skip_broken_games', True):
                args.append('--skip-broken-games')
            if config.get('fill_missing_evals'):
                args += ['--fill-missing-evals', config['fill_missing_evals']]
            command(args, directory, environment, reporter)
        if destination.stat().st_size <= 8:
            raise RuntimeError('Dataset conversion produced no DuckChess games.')
        output.append(destination)
    for path in paths:
        lower = path.name.lower()
        if lower.endswith(('.wf', '.pgn', '.pgn.bz2')):
            one(path, path.name)
        elif lower.endswith(('.pgn.gz', '.pgn.zst')):
            plain = target / ('input-%d.pgn' % len(output))
            with ExitStack() as stack:
                stream = stack.enter_context(path.open('rb'))
                if lower.endswith('.gz'):
                    stream = stack.enter_context(gzip.GzipFile(fileobj=stream))
                else:
                    import zstandard
                    stream = stack.enter_context(zstandard.ZstdDecompressor().stream_reader(stream))
                with plain.open('wb') as dest:
                    copy_limited(stream, dest)
            one(plain, plain.name)
            plain.unlink()
        else:
            with ExitStack() as stack:
                stream = stack.enter_context(path.open('rb'))
                if lower.endswith('.zst'):
                    import zstandard
                    stream = stack.enter_context(zstandard.ZstdDecompressor().stream_reader(stream))
                archive = stack.enter_context(tarfile.open(fileobj=stream, mode='r|*'))
                total = 0
                for number, member in enumerate(archive):
                    reporter.check()
                    if number > 100000:
                        raise RuntimeError('DuckChess archive contains too many members.')
                    if not member.isfile() or not member.name.lower().endswith(('.wf', '.pgn', '.pgn.bz2')):
                        continue
                    total += member.size
                    if total > reporter.job['dataset']['size'] * reporter.job['snapshot']['settings'].get('dataset_expansion_factor', 8):
                        raise RuntimeError('DuckChess archive exceeds its expansion budget.')
                    temporary = target / ('input-%d-%s' % (number, Path(member.name).name))
                    with archive.extractfile(member) as source, temporary.open('wb') as dest:
                        copy_limited(source, dest)
                    one(temporary, member.name)
                    temporary.unlink()
    if not output:
        raise RuntimeError('No supported DuckChess dataset files were found.')
    return output


def order(paths, directory, config, reporter, shuffle):
    directory.mkdir()
    rng = random.Random(config.get('shuffle_seed', 42))
    budget = config.get('shuffle_memory_mb', 256) * 1024 ** 2
    runs, buffer, size, count = [], [], 0, 0
    last_report = 0.0
    def progress(phase, done, total, detail, force=False):
        nonlocal last_report
        now = time.monotonic()
        if force or now - last_report >= 2:
            reporter.update(preparation_step=phase, current_file=detail,
                            progress=100 * min(done, total) / total if total else 0,
                            progress_known=int(total > 0))
            last_report = now
    def flush():
        nonlocal buffer, size
        if not buffer:
            return
        if shuffle:
            rng.shuffle(buffer)
        path = directory / ('chunk-%05d.wf' % len(runs))
        with path.open('wb') as out:
            out.write(HEADER)
            out.writelines(buffer)
        runs.append((path, len(buffer)))
        buffer, size = [], 0
    total_bytes = sum(path.stat().st_size for path in paths)
    scanned = 0
    progress('Shuffling Wakformat games' if shuffle else 'Reading Wakformat games', 0, total_bytes, 'Starting', True)
    for path in paths:
        scanned += len(HEADER)
        for game in games(path, reporter):
            buffer.append(game)
            size += len(game)
            count += 1
            scanned += len(game)
            if count % 2048 == 0:
                progress('Shuffling Wakformat games' if shuffle else 'Reading Wakformat games', scanned, total_bytes,
                         '%s games · %.2f / %.2f GiB' % (format(count, ','), scanned / 1024 ** 3, total_bytes / 1024 ** 3))
            if size >= budget:
                flush()
    flush()
    if not count:
        raise RuntimeError('No Wakformat games remain.')
    progress('Shuffling Wakformat games' if shuffle else 'Reading Wakformat games', scanned, total_bytes,
             '%s games scanned' % format(count, ','), True)
    generation = 0
    fan_in = min(16, config.get('interleave_fan_in', 32))
    while len(runs) > 1:
        groups = [runs[index:index + fan_in] for index in range(0, len(runs), fan_in)]
        pass_total = sum(number for _, number in runs)
        phase = 'Interleaving Wakformat · pass %d' % (generation + 1)
        workers = min(4, len(groups), max(1, int(reporter.job['worker_info']['threads'])))
        completed = [0] * len(groups)
        progress(phase, 0, pass_total, '%d merge workers' % workers, True)
        context = multiprocessing.get_context('spawn')
        with context.Manager() as manager:
            stop = manager.Event()
            updates = manager.Queue()
            tasks = [(index, [(str(path), number) for path, number in group],
                      str(directory / ('merge-%d-%d.wf' % (generation, index))),
                      rng.getrandbits(64), shuffle or config.get('interleave', True), stop, updates)
                     for index, group in enumerate(groups)]
            with ProcessPoolExecutor(max_workers=workers, mp_context=context) as executor:
                futures = [executor.submit(merge_group, task) for task in tasks]
                try:
                    while not all(future.done() for future in futures):
                        reporter.check()
                        for future in futures:
                            if future.done():
                                future.result()
                        try:
                            index, done = updates.get(timeout=0.5)
                            completed[index] = max(completed[index], done)
                        except Empty:
                            pass
                        done = sum(completed)
                        progress(phase, done, pass_total, '%d workers · %s / %s games' % (workers, format(done, ','), format(pass_total, ',')))
                    merged = [(Path(path), number) for path, number in (future.result() for future in futures)]
                except BaseException:
                    stop.set()
                    for future in futures:
                        future.cancel()
                    raise
        for group in groups:
            for old, _ in group:
                if old.resolve().is_relative_to(directory.resolve()):
                    old.unlink()
        runs, generation = merged, generation + 1
    outputs = []
    progress('Writing Wakformat shards', 0, count, 'Starting', True)
    limit = config.get('dataset_shard_mb', 512) * 1024 ** 2
    stream, size = None, 0
    try:
        for written, game in enumerate(games(runs[0][0], reporter), 1):
            if stream is None or size >= limit:
                if stream:
                    stream.close()
                path = directory / ('%05d.wf' % len(outputs))
                outputs.append(path)
                stream = path.open('wb')
                stream.write(HEADER)
                size = 8
            stream.write(game)
            size += len(game)
            if written % 2048 == 0:
                progress('Writing Wakformat shards', written, count, '%s / %s games · %d files' % (format(written, ','), format(count, ','), len(outputs)))
    finally:
        if stream:
            stream.close()
    runs[0][0].unlink()
    progress('Writing Wakformat shards', count, count, '%d files written' % len(outputs), True)
    return outputs, count


def prepare(connection, job, plan, paths, directory, environment, reporter, command):
    tool = build_tool(directory, environment, reporter, command)
    config = job['snapshot']['settings']
    steps = plan['steps']
    selected = convert(paths, directory, tool, environment, reporter, command) if any(step in steps for step in ('convert', 'extract')) else paths
    statistics = dict(plan.get('statistics', {}))
    if any(step in steps for step in ('shuffle', 'interleave', 'convert', 'extract')):
        reporter.update(progress_known=0, preparation_step='Preparing Wakformat game order')
        help_text = command([str(tool), 'interleave', '--help'], directory, environment, reporter)
        if any(step in steps for step in ('shuffle', 'interleave')) and all(option in help_text for option in ('--seed', '--threads', '--buffer-mb', '--progress', '--shuffle')):
            target = directory / 'ordered-wf' / '00000.wf'
            target.parent.mkdir()
            threads = max(1, int(job['worker_info']['threads']))
            args = [str(tool), 'interleave', *map(str, selected), '-o', str(target),
                    '--seed', str(config.get('shuffle_seed', 42)), '--threads', str(threads),
                    '--buffer-mb', str(config.get('shuffle_memory_mb', 256)), '--progress']
            if 'shuffle' in steps:
                args.append('--shuffle')
            result = command(args, directory, environment, reporter, cpu_threads=threads)
            match = re.search(r'interleaved (\d+) games', result)
            if not match or target.stat().st_size != sum(path.stat().st_size - len(HEADER) for path in selected) + len(HEADER):
                raise RuntimeError('Wakformat interleaving did not preserve the dataset.')
            selected, count = [target], int(match.group(1))
            statistics['ordering_algorithm'] = 'wakformat-native-interleave-v1'
        else:
            selected, count = order(selected, directory / 'ordered-wf', config, reporter, 'shuffle' in steps)
            statistics['ordering_algorithm'] = 'mattbench-wakformat-interleave-v1'
        statistics.update(games=count, source_bytes=job['dataset']['size'], shuffle_seed=config.get('shuffle_seed', 42), format='wf', data_tool=config['training_profile']['data_tool'])
    if 'analyse' in steps:
        reports = []
        total_bytes = sum(path.stat().st_size for path in selected)
        analysed = 0
        for index, path in enumerate(selected):
            reporter.check()
            reporter.update(preparation_step='Analysing Wakformat', progress=100 * analysed / total_bytes if total_bytes else 0,
                            progress_known=int(total_bytes > 0), current_file='File %d of %d · %s' % (index + 1, len(selected), path.name))
            work = directory / ('analysis-wf-%d' % index)
            work.mkdir()
            reports.append(command([str(tool), 'analyse', str(path), '--approximate'], work, environment, reporter))
            analysed += path.stat().st_size
        statistics['analysis'] = '\n'.join(reports)[-48000:]
    statistics.update(converted_bytes=sum(path.stat().st_size for path in selected), converted_files=len(selected))
    job['dataset_statistics'] = statistics
    if plan['mode'] != 'prepare':
        return selected
    return publish_prepared(connection, job, plan, selected, directory, statistics, reporter)
