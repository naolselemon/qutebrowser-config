"""Benchmark verified SQLite text compilation vs. compiled-cache restore. Never open the user profile for writing."""
import argparse
from contextlib import closing
from dataclasses import replace
from hashlib import sha256
from io import StringIO
import gc
import json
from pathlib import Path
import sqlite3
from statistics import median
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter_ns

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'config'))
from veto.repository import RuleRepository, _compile


def repository(root):
    return RuleRepository(root / 'veto.txt', root / 'data')


def from_text(repo):
    """The uncached startup path, without charging it for writing a new cache."""
    version, payload = repo.store.read()
    return replace(_compile(payload), version=version)


def rss():
    with Path('/proc/self/smaps_rollup').open() as stream:
        return int(next(line.split()[1] for line in stream if line.startswith('Rss:')))


def sample(root, mode, probes):
    repo = repository(Path(root))
    gc.collect()
    before = rss()
    start = perf_counter_ns()
    policy = repo.restore(missing_ok=False, required=True) if mode == 'cache' else from_text(repo)
    elapsed = (perf_counter_ns() - start) / 1e6
    assert not policy.recovered and policy.cache_hit == (mode == 'cache'), 'Wrong startup path'
    gc.collect()
    delta = (rss() - before) / 1024
    # Outside the timed region: compare full decisions (including source, line, action) and page program.
    verdicts = [policy.rules.match(*probe) for probe in probes]
    page = policy.page_bundle.program if policy.page_bundle else ''
    signature = [policy.version, policy.labels, len(policy.rules), verdicts, sha256(page.encode()).hexdigest()]
    return dict(ms=elapsed, mib=delta, rules=len(policy.rules), signature=signature)


def setup(root, db):
    repo = repository(root)
    if db:
        target = repo.store.path
        target.parent.mkdir(parents=True)
        with (closing(sqlite3.connect(db.resolve().as_uri() + '?mode=ro', uri=True)) as source,
              closing(sqlite3.connect(target)) as copy):
            source.backup(copy)
    else:
        # Mixed, small smoke workload; includes a scoped exception, navigation, and a page filter.
        local = '@@||allow.host0.test^\n||offers.test^$popup,domain=news.test\nnews.test##.sponsor\n'
        feeds = '[Adblock Plus]\n' + ''.join(f'||host{i}.test^\n' for i in range(2048))
        repo.store.save((('veto.txt', local), ('fixture', feeds)), expected=None)
    saved = repo.store.read()
    if not saved:
        raise ValueError('The database has no installed Veto snapshot')
    _, sources = saved
    probes = [('https://www.googletagservices.com/tag/js/gpt.js', 'www.googletagservices.com',
               site, kind) for site, kind in [('www.theverge.com', 'script'), ('elsewhere.test', 'script'),
                                              ('www.theverge.com', 'image')]]
    probes += [('https://offers.test/', 'offers.test', 'news.test', 'popup'),
               ('https://allow.host0.test/', 'allow.host0.test', 'news.test', 'image')]
    for _, body in sources:
        host = next((line[2:-1] for s in StringIO(body) if (line := s.strip()).startswith('||')
                     and line.endswith('^') and not any(ch in line[2:-1] for ch in '/$*^')), None)
        if host:
            probes.append(('https://' + host + '/', host, 'news.test', 'script'))
    policy = repo.restore(missing_ok=False, required=True)  # prime outside timed children
    if policy.recovered:
        raise ValueError('The active snapshot is unusable; not benchmarking the rollback copy')
    return probes, repo.cache.path(policy.version).stat().st_size


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--snapshot', type=Path, help='copy and benchmark an installed subscriptions.sqlite3 (default: fixture)')
    parser.add_argument('--rounds', type=int, choices=range(1, 10), default=5)
    args = parser.parse_args()
    worker = ('import json,sys; from veto_startup import sample; '
              'print(json.dumps(sample(*json.load(sys.stdin))))')
    rows = {'text': [], 'cache': []}
    with TemporaryDirectory(prefix='veto-startup-') as temp:
        probes, size = setup(Path(temp), args.snapshot)
        reference = None
        for n in range(args.rounds):
            for mode in (('text', 'cache') if n % 2 == 0 else ('cache', 'text')):
                row = json.loads(subprocess.check_output([sys.executable, '-B', '-c', worker],
                                     cwd=Path(__file__).resolve().parent,
                                     input=json.dumps((temp, mode, probes)), text=True))
                if reference is None:
                    reference = row['signature']
                if row['signature'] != reference:
                    raise ValueError('Cache and source compilation disagree on decisions or page filters')
                rows[mode].append(row)
    print(f'{reference[2]:,} rules; {size:,} cache bytes; {args.rounds} fresh processes per mode; warm OS file cache.')
    for mode, group in rows.items():
        print(f'{mode:5}  median {median(r["ms"] for r in group):8.2f} ms; '
              f'median RSS increase {median(r["mib"] for r in group):6.1f} MiB')
    print(f'{median(r["ms"] for r in rows["text"])/median(r["ms"] for r in rows["cache"]):.2f}x '
          'matcher restore speedup (not whole-browser startup).')


if __name__ == '__main__':
    main()
