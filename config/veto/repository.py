"""Build a complete Veto policy before changing either the disk or live generation."""
from dataclasses import dataclass, replace
from pathlib import Path

from .download import sources
from .engine import RuleSet
from .matcher_cache import MatcherCache
from .pages import PageBundle
from .snapshots import SnapshotStore


@dataclass(frozen=True, slots=True)
class Installation:
    rules: RuleSet
    page_bundle: PageBundle | None
    labels: tuple[str, ...]
    version: int | None
    recovered: bool = False
    cache_hit: bool = False


def _read(path, limit, *, optional=False):
    try:
        with path.open('rb') as stream:
            raw = stream.read(limit + 1)
    except FileNotFoundError:
        if optional:
            return ''
        raise ValueError(f'File not found: {path}') from None
    if len(raw) > limit:
        raise ValueError(f'{path.name} exceeds the {limit}-byte limit')
    try:
        return raw.decode('utf-8-sig')
    except UnicodeDecodeError:
        raise ValueError(f'{path.name}: expected UTF-8 text') from None


def _installation(rules, labels, *, version=None, required=True, recovered=False, cache_hit=False):
    if required and not len(rules):
        raise ValueError('No rules; refusing to activate an empty policy.')
    bundle = PageBundle(rules.pages) if len(rules.pages) else None
    return Installation(rules, bundle, labels, version, recovered=recovered, cache_hit=cache_hit)


def _compile(payload, *, required=True):
    return _installation(RuleSet.from_sources(payload), tuple(name for name, _ in payload[1:]),
                         required=required)


class RuleRepository:
    def __init__(self, local: Path, data: Path):
        self.local = local
        self.manifest = local.with_name('veto-sources.txt')
        self.store = SnapshotStore(data / 'veto' / 'subscriptions.sqlite3')
        self.cache = MatcherCache(self.store.path.parent)

    def configured(self, *, optional=False):
        return sources(_read(self.manifest, 32 * 1024, optional=optional))

    def _local(self, *, optional):
        return (self.local.name, _read(self.local, 16 * 1024 * 1024, optional=optional))

    def local_policy(self, *, missing_ok, required):
        return _compile((self._local(optional=missing_ok),), required=required)

    def _installed(self, snapshot, *, recovered=False, repair=True):
        version, payload, digest = snapshot
        labels = tuple(name for name, _ in payload)
        rules = self.cache.read(version, digest, labels)
        if rules is not None and len(rules):
            return _installation(rules, labels[1:], version=version, recovered=recovered,
                                 cache_hit=True)
        candidate = _installation(RuleSet.from_sources(payload), labels[1:], version=version,
                                  recovered=recovered)
        if repair:
            self.cache.write(version, digest, candidate.rules)
        return candidate

    def restore(self, *, missing_ok, required):
        # Startup / :veto-on never consult a publisher or an edited manifest. In the
        # absence of a subscription installation preserve the local-file workflow.
        try:
            active = self.store.read_with_digest()
            if active is not None:
                return self._installed(active)
        except (ValueError, OSError):
            previous = self.store.read_with_digest(previous=True)
            if previous is None:
                raise
            return self._installed(previous, recovered=True)
        return self.local_policy(missing_ok=missing_ok, required=required)

    def _publish(self, candidate, payload, expected):
        version, digest = self.store.save_with_digest(payload, expected)
        self.cache.write(version, digest, candidate.rules)
        return replace(candidate, version=version)

    def update(self, configured, downloaded, expected):
        payload = (self._local(optional=True), *downloaded)
        candidate = _compile(payload)
        if self.configured() != configured:
            raise ValueError('Subscription configuration changed during update; retry.')
        return self._publish(candidate, payload, expected)

    def reload(self, expected):
        active = self.store.read()
        if active is None or active[0] != expected:
            raise ValueError('Installed snapshot changed; retry.')
        payload = (self._local(optional=True), *active[1][1:])
        candidate = _compile(payload)
        return self._publish(candidate, payload, expected)

    def rollback(self, expected):
        previous = self.store.read_with_digest(previous=True)
        if previous is None:
            raise ValueError('No previous subscription snapshot to restore.')
        candidate = self._installed(previous, repair=False)
        version = self.store.rollback(expected=expected)
        self.cache.write(version, previous[2], candidate.rules)
        return replace(candidate, version=version)
