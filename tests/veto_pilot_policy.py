"""Stage reproducible stock-hosts and Veto inputs outside any live qutebrowser profile."""
from hashlib import sha256
from io import BytesIO, StringIO
from ipaddress import ip_address
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit

from qutebrowser.qt.core import QCoreApplication, QEventLoop

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'config'))
from veto import download
from veto.options import dns_hostname
from veto.repository import RuleRepository


# Packaged content.blocking.hosts.lists default, and the documented Veto subscription.
_STOCK = ('stevenblack', 'https://raw.githubusercontent.com/StevenBlack/hosts/master/hosts')
_VETO = ('hagezi-light', 'https://raw.githubusercontent.com/hagezi/dns-blocklists/main/adblock/light.txt')
_HOST = re.compile(r'[\w.-]+')


def _entries(feeds):
    if feeds is None:
        return _STOCK, _VETO
    if not isinstance(feeds, (tuple, list)) or len(feeds) != 2:
        raise ValueError('feeds must specify exactly two literal loopback URLs: stock, veto')
    for url in feeds:
        try:
            loopback = isinstance(url, str) and ip_address(urlsplit(url).hostname or '').is_loopback
        except ValueError:
            loopback = False
        if not loopback:
            raise ValueError('fixture feeds require literal loopback URLs')
    # download.fetch also validates scheme, authority, duplicate URLs and redirect origins.
    return (_STOCK[0], feeds[0]), (_VETO[0], feeds[1])


def _fetch(entries):
    app = QCoreApplication.instance() or QCoreApplication([])
    loop = QEventLoop(app)
    result = None

    def done(payload, error):
        nonlocal result
        result = payload, error
        loop.quit()

    job = download.fetch(entries, done)  # Keep the bounded batch alive across the nested loop.
    loop.exec()
    if result is None:
        raise RuntimeError('pilot list download event loop exited without a result')
    payload, error = result
    if error is not None:
        raise ValueError(f'pilot list download failed: {error}')
    return payload


def _hosts(body):
    # HostBlocker._read_hosts_line semantics: strip comments, discard the address
    # in a hosts row, keep dotted names verbatim (except .localdomain and 0.0.0.0).
    # Also check the row format: HTML or an ABP list must not masquerade as hosts.
    hosts = set()
    for number, line in enumerate(BytesIO(body), 1):
        fields = line.partition(b'#')[0].decode('utf-8').split()
        if not fields:
            continue
        if len(fields) != 1:
            address, *fields = fields
            if address not in ('0.0.0.0', '127.0.0.1'):
                try:
                    ip_address(address)
                except ValueError:
                    raise ValueError(f'stock hosts line {number}: expected an IP address') from None
        for host in fields:
            if not _HOST.fullmatch(host):
                raise ValueError(f'stock hosts line {number}: invalid hostname token')
            if '.' in host and not host.endswith('.localdomain') and host != '0.0.0.0':
                hosts.add(host)
    if not hosts:
        raise ValueError('stock hosts feed contains no blockable hosts')
    return hosts


def _repository(seed):
    return RuleRepository(seed / 'config' / 'veto.txt', seed / 'data')


def _shared_hosts(repo, installation):
    """Project the *installed* subscription, all or nothing, into native hosts rows."""
    cached = repo.store.read()
    if cached is None or cached[0] != installation.version:
        raise ValueError('matched baseline requires the active validated generation')
    local, subscription = cached[1]  # No dropping extra sources or local filters.
    if local != ('veto.txt', '') or subscription[0] != _VETO[0]:
        raise ValueError('unexpected policy sources in the staged seed')
    found_header = False
    hosts = set()
    for number, raw in enumerate(StringIO(subscription[1], newline=None), 1):
        line = raw.rstrip('\n')
        if not line.strip():
            continue
        if not found_header:
            # RuleRepository.update already validated the mandatory subscription header.
            found_header = True
            continue
        if line.startswith('!'):
            continue
        host = dns_hostname(line[2:-1]) if line.startswith('||') and line.endswith('^') else None
        if not host or '.' not in host or host.endswith('.localdomain'):
            return {'available': False, 'reason': 'rule not representable by native hosts', 'line': number}
        hosts.add(host)
    if not hosts:
        raise ValueError('no blockable domains in the matched baseline')
    digest = sha256()
    size = 0
    with repo.local.with_name('veto-shared-hosts').open('xb') as stream:
        for host in sorted(hosts):
            row = (host + '\n').encode('ascii')
            stream.write(row)
            digest.update(row)
            size += len(row)
    return {'available': True, 'name': subscription[0], 'backend': 'hosts',
            'generation': installation.version, 'hosts': len(hosts), 'block_subdomains': True,
            'sha256': digest.hexdigest(), 'bytes': size}


def stage(seed: Path, *, feeds=None, veto_only=False) -> dict:
    """Fetch once and install the requested policy inputs in an empty seed.

    Input hashes and byte counts cover the UTF-8 texts returned by Veto's fetcher
    (it removes an optional transport BOM, but does not normalize line endings).
    """
    entries = _entries(feeds)
    seed.mkdir(mode=0o700, exist_ok=True)
    if any(seed.iterdir()):
        raise ValueError('pilot policy seed directory must be empty')
    payloads = _fetch(entries[1:] if veto_only else entries)
    veto = payloads[-1]
    repo = _repository(seed)
    repo.local.parent.mkdir(mode=0o700)
    repo.manifest.write_text(f'{entries[1][0]} {entries[1][1]}\n', encoding='utf-8')
    installation = repo.update(repo.configured(), (veto,), expected=None)

    veto_body = veto[1].encode('utf-8')
    meta = {
        'fixture': feeds is not None,
        'hash_basis': 'downloaded UTF-8 text without optional BOM; original line endings',
        'veto': {'name': veto[0], 'backend': 'veto', 'url': entries[1][1],
                 'rules': len(installation.rules), 'generation': installation.version,
                 'sha256': sha256(veto_body).hexdigest(), 'bytes': len(veto_body)},
    }
    if not veto_only:
        stock = payloads[0]
        stock_body = stock[1].encode('utf-8')
        hosts = _hosts(stock_body)
        with (seed / 'config' / 'blocked-hosts').open('x', encoding='utf-8') as stream:
            stream.writelines(f'{host}\n' for host in sorted(hosts))
        meta['stock'] = {'name': stock[0], 'backend': 'hosts', 'url': entries[0][1],
                         'hosts': len(hosts), 'sha256': sha256(stock_body).hexdigest(), 'bytes': len(stock_body)}
        meta['shared'] = _shared_hosts(repo, installation)
    return meta


def candidate(seed: Path, local_rule: str) -> dict:
    """Add one local filter to a fresh staged copy, without consulting the network."""
    if (not local_rule or local_rule != local_rule.strip() or len(local_rule.splitlines()) != 1
            or local_rule.startswith('!')):
        raise ValueError('pilot candidate requires one local filter')
    repo = _repository(seed)
    expected = repo.store.head()
    if expected is None:
        raise ValueError('candidate requires a staged subscription snapshot')
    with repo.local.open('x', encoding='utf-8') as stream:
        stream.write(local_rule + '\n')
    try:
        installed = repo.reload(expected)
    except (OSError, ValueError):
        repo.local.unlink()
        raise
    return {'local_rule': local_rule, 'rules': len(installed.rules), 'generation': installed.version}
