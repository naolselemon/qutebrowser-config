"""Run: python tests/veto_latency.py (requires qutebrowser, its native adblock binding and libpsl).

Offline, warmed request matching only. No browser launch, user config, downloads or enforcement.
"""
from dataclasses import dataclass
from pathlib import Path
from random import Random
from statistics import median
import sys
from tempfile import TemporaryDirectory
from time import perf_counter_ns

from qutebrowser.api import config as config_api
from qutebrowser.components import braveadblock, hostblock
from qutebrowser.config import config, configdata
from qutebrowser.qt.core import QUrl
from qutebrowser.utils import version

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'config'))
from veto.engine import RuleSet


@dataclass(frozen=True, slots=True)
class Request:
    category: str
    url: str
    host: str
    source: str
    kind: str
    block: bool       # intended ABP/Veto decision
    hosts_block: bool # projection onto unconditional hostname rules only


def workload():
    hosts = [f'track-{i}.zone-{i % 17}.example.org' for i in range(1024)]
    rules = [f'||{host}^' for host in hosts]
    rules.extend(f'/slot-{i:03d}/pixel^$image' for i in range(128))
    rules.extend(('||media.example.net/metrics/collect^$xmlhttprequest',
                  '@@||media.example.net/metrics/collect^$xmlhttprequest,domain=account.example.com',
                  '/telemetry/v3/client.js$script,third-party'))
    corpus = []
    for i in range(64):
        tracker = hosts[(i * 113) % len(hosts)]
        news = f'news-{i}.example.com'
        cdn = f'edge-{i % 7}.media.example.net'
        pixel = f'/slot-{(i * 13) % 128:03d}/pixel'
        # Pairs intentionally cross DNS label, URL, type, source-domain and party boundaries.
        rows = (
            ('exact host', tracker, '/banner.js', news, 'script', True, True),
            ('child host', f'img.{tracker}', '/ad.png', news, 'image', True, True),
            ('near hostname', f'not{tracker}', '/hero.png', news, 'image', False, False),
            ('generic pixel', cdn, pixel, news, 'image', True, False),
            ('near pixel', cdn, pixel + 'art', news, 'image', False, False),
            ('scoped endpoint', cdn, '/metrics/collect', news, 'xmlhttprequest', True, False),
            ('account exception', cdn, '/metrics/collect', 'login.account.example.com', 'xmlhttprequest', False, False),
            ('other type', cdn, '/metrics/collect', news, 'stylesheet', False, False),
            ('third-party script', cdn, '/telemetry/v3/client.js', news, 'script', True, False),
            ('same-site script', 'assets.example.com', '/telemetry/v3/client.js', news, 'script', False, False),
            ('article', news, f'/archive/story-{i}', news, 'document', False, False),
            ('font', cdn, '/assets/text.woff2', news, 'font', False, False),
        )
        for category, host, path, source, kind, block, hosts_block in rows:
            corpus.append(Request(category, f'https://{host}{path}?edition={i}', host,
                                  source, kind, block, hosts_block))
    Random(321).shuffle(corpus)
    return hosts, rules, corpus


def stock_hosts(hosts):
    # Packaged defaults in memory, not configinit (which reads a user's config.py).
    configdata.init()
    config.instance = config.Config(yaml_config=None)
    config.val = config_api.val = config.ConfigContainer(config.instance)
    config.instance.set_obj('content.blocking.method', 'hosts')
    with TemporaryDirectory() as tmp:
        data = Path(tmp) / 'data'
        data.mkdir()
        blocker = hostblock.HostBlocker(data_dir=data, config_dir=Path(tmp), has_basedir=True)
        (data / 'blocked-hosts').write_text('\n'.join(hosts), encoding='ascii')
        blocker.read_hosts()
    return blocker


def clock_cost():
    pairs = []
    for _ in range(1001):
        start = perf_counter_ns()
        end = perf_counter_ns()
        pairs.append(end - start)
    return median(pairs)


def main():
    native = braveadblock.adblock
    info = version.MODULE_INFO['adblock']
    if native is None or not info.is_usable():
        raise SystemExit(f'Requires qutebrowser-compatible native adblock (>= {info.min_version}); '
                         'no Brave substitute or partial timing report.')
    hosts, rules, corpus = workload()
    stock = stock_hosts(hosts)
    filters = native.FilterSet()
    filters.add_filter_list('\n'.join(rules))
    brave = native.Engine(filters)
    veto = RuleSet.parse(rules)

    # Precompute each backend's natural arguments, including qutebrowser's resource spelling.
    brave_types = {'document': 'main_frame', 'xmlhttprequest': 'xhr'}
    origins = [f'https://{r.source}/edition/' for r in corpus]
    backends = (
        ('stock hosts', stock._is_blocked,
         [(QUrl(r.url), QUrl(origin)) for r, origin in zip(corpus, origins)],
         bool, [r.hosts_block for r in corpus]),
        ('Brave', brave.check_network_urls,
         [(r.url, origin, brave_types.get(r.kind, r.kind)) for r, origin in zip(corpus, origins)],
         lambda hit: hit.matched and (hit.exception is None or hit.important), [r.block for r in corpus]),
        ('Veto', veto.match, [(r.url, r.host, r.source, r.kind) for r in corpus],
         lambda hit: hit is not None and hit.block, [r.block for r in corpus]),
    )
    # Validate and warm every row before timing; never benchmark a disabled or wrong matcher.
    for name, match, arguments, blocked, expected in backends:
        for r, args, want in zip(corpus, arguments, expected):
            actual = blocked(match(*args))
            if actual != want:
                raise SystemExit(f'{name}: {r.category} {r.kind} {r.url} from {r.source}: '
                                 f'expected block={want}, got {actual}')

    overhead = clock_cost()
    timings = {name: [] for name, *_ in backends}
    for lap in range(6):
        for step in range(len(backends)):
            name, match, arguments, _, _ = backends[(lap + step) % len(backends)]
            samples = timings[name]
            for args in arguments:
                start = perf_counter_ns()
                match(*args)
                end = perf_counter_ns()
                samples.append(end - start)

    print(f'{len(hosts)} stock hostnames; {len(rules)} ABP rules; {len(corpus)} classified requests '
          f'({sum(r.block for r in corpus)} policy blocks); native adblock {info.get_version()}')
    print('Hosts: stock _is_blocked including config/whitelist/QUrl; Brave: native check_network_urls; '
          'Veto: RuleSet.match with parsed hosts. Not end-to-end interceptor times.')
    print(f'Microseconds/request, median clock-pair cost subtracted ({overhead / 1000:.3f} us); '
          'p95 = nearest rank. No timing threshold.')
    print(f'{"backend":<12} {"count":>7} {"median (us)":>12} {"p95 (us)":>12}')
    for name, samples in timings.items():
        samples.sort()
        count = len(samples)
        middle = (samples[(count - 1) // 2] + samples[count // 2]) / 2
        p95 = samples[(95 * count + 99) // 100 - 1]
        print(f'{name:<12} {count:7d} {(middle - overhead) / 1000:12.3f} {(p95 - overhead) / 1000:12.3f}')


if __name__ == '__main__':
    main()
