"""Compile local cosmetic and isolated-world scriptlet rules without a browser."""
import re
from typing import NamedTuple

from .options import dns_hostname
from .scriptlets import invocation


_MARKER = re.compile(r'#@?#')
_IDENT = r'-?[a-zA-Z_][a-zA-Z0-9_-]*'
_VALUE = rf'''(?:{_IDENT}|"[a-zA-Z0-9_. -]*"|'[a-zA-Z0-9_. -]*')'''
_ATTR = rf'\[[ \t]*{_IDENT}(?:[ \t]*=[ \t]*{_VALUE})?[ \t]*\]'
_QUALIFIER = rf'(?:[.#]{_IDENT}|{_ATTR})'
_COMPOUND = re.compile(rf'(?:{_IDENT}|{_QUALIFIER}){_QUALIFIER}*')
_COMBINATOR = re.compile(r'[ \t]*>[ \t]*|[ \t]+')
_MAX_PAGE_WORK = 2 * 1024 * 1024


def _selector(text: str) -> str:
    pos = 0
    while compound := _COMPOUND.match(text, pos):
        pos = compound.end()
        if pos == len(text):
            return text
        separator = _COMBINATOR.match(text, pos)
        if not separator:
            break
        pos = separator.end()
    raise ValueError('expected a simple CSS selector (tag, .class, #id or [attribute])')


def _domains(text: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    included, excluded = set(), set()
    if text:
        for token in text.split(','):
            host = dns_hostname(token.removeprefix('~'))
            if host is None:
                raise ValueError('expected an ASCII DNS hostname in page rule')
            (excluded if token.startswith('~') else included).add(host)
    return tuple(sorted(included)), tuple(sorted(excluded))


class _Entry(NamedTuple):
    excluded: tuple[str, ...]
    excepted: bool
    action: str | tuple[str, ...]


class _Reason(NamedTuple):
    order: int
    excepted: bool
    source: str
    line: int
    text: str


class _Payload(dict):
    """Read-only JSON object; its values and their descendants are tuples/atoms."""
    __slots__ = ()

    def _readonly(self, *args, **kwargs):
        raise TypeError('page rule payload is read-only')

    __init__ = __setitem__ = __delitem__ = __ior__ = _readonly
    clear = pop = popitem = setdefault = update = _readonly


def _order(entry: _Entry):
    return entry.excepted, isinstance(entry.action, tuple), entry.action, entry.excluded


class PageRules:
    def __init__(self):
        self._seen: dict[tuple[tuple[str, ...], _Entry], _Reason] = {}
        self._index: dict[str, dict[_Entry, _Reason]] = {}
        self._page_work = 0

    def __len__(self):
        return len(self._seen)

    def add(self, text: str, number: int = 0, source: str = 'veto.txt') -> bool:
        """Consume ##/#@#; an invalid page rule raises without changing this compilation."""
        if text.startswith('!') or not (marker := _MARKER.search(text)):
            return False
        included, excluded = _domains(text[:marker.start()])
        body = text[marker.end():].strip(' \t')
        if body.startswith('+js('):
            if not included:
                raise ValueError('scriptlet rules require a positive DNS hostname')
            if not body.endswith(')'):
                raise ValueError('expected +js(name, args...)')
            action = invocation(tuple(field.strip(' \t') for field in body[4:-1].split(',')))
        else:
            action = _selector(body)
        excepted = marker[0] == '#@#'
        entry = _Entry(excluded, excepted, action)
        self._insert(included, entry, text, number, source)
        return True

    def _insert(self, included, entry, text, number, source):
        key = included, entry
        if key not in self._seen:
            # Each positive domain gets its own copy of the action and exclusions in
            # the serialized page program. Bound expansion before adding any buckets.
            work = max(len(included), 1) * (len(text) + 32)
            if self._page_work + work > _MAX_PAGE_WORK:
                raise ValueError('ruleset exceeds expanded page filter budget')
            self._page_work += work
            reason = _Reason(len(self._seen), entry.excepted, source, number, text)
            self._seen[key] = reason
            for host in included or ('',):
                self._index.setdefault(host, {}).setdefault(entry, reason)

    def payload(self) -> dict:
        """Snapshot indexed by DNS include suffix ('' matches any eligible frame)."""
        snapshot = dict.__new__(_Payload)
        dict.update(snapshot, ((host, tuple(sorted(entries, key=_order)))
                               for host, entries in self._index.items()))
        return snapshot

    def reasons(self, host: str, kind: str):
        """Yield (exception, source label, original line, text) in compilation order."""
        if kind not in ('cosmetic', 'scriptlet'):
            raise ValueError('expected cosmetic or scriptlet')
        suffixes = {''}
        suffix = dns_hostname(host)
        while suffix:
            suffixes.add(suffix)
            suffix = suffix.partition('.')[2]
        scriptlets = kind == 'scriptlet'
        winners = {}
        for suffix in suffixes:
            bucket = self._index.get(suffix)
            if bucket is None:
                continue
            for (excluded, excepted, action), reason in bucket.items():
                if isinstance(action, tuple) != scriptlets or not suffixes.isdisjoint(excluded):
                    continue
                previous = winners.get(action)
                if (previous is None or excepted > previous.excepted
                        or (excepted == previous.excepted and reason.order < previous.order)):
                    winners[action] = reason
        for reason in sorted(winners.values(), key=lambda reason: reason.order):
            yield reason[1:]
