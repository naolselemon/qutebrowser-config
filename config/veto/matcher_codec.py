"""Data-only Veto matcher index. The repository binds it to verified source bytes.

Bump FORMAT for changes to compiler semantics as well as the storage layout.
Each bounded JSON line is one index record; only the simple-host fast path is
batched. No regex, callable, CSS program or JavaScript program is deserialized.
"""
import json

from . import engine, page_rules
from .engine import Rule, RuleSet
from .options import (NAVIGATION_TYPES, RESOURCE_TYPES, Options, _context_host,
                      _load_psl, dns_hostname)
from .scriptlets import invocation

FORMAT = 1
MAX_BYTES = 64 * 1024 * 1024
_MAX_ROW = 160 * 1024
_BATCH = 512
_TYPES = sorted(RESOURCE_TYPES | NAVIGATION_TYPES)
_EMPTY = Options()


def _check(condition):
    if not condition:
        raise ValueError('invalid Veto matcher cache')


def _mask(types):
    return sum(1 << i for i, name in enumerate(_TYPES) if name in types)


def encode(rules: RuleSet) -> bytes:
    labels = rules._labels or ('veto.txt',)
    bases = {label: i << engine._LINE_BITS for i, label in enumerate(labels)}
    out = bytearray()

    def emit(*fields):
        row = json.dumps(fields, separators=(',', ':')).encode('ascii')
        _check(len(row) <= _MAX_ROW and len(out) + len(row) + 1 <= MAX_BYTES)
        out.extend(row)
        out.append(10)

    emit('veto', FORMAT, labels, len(rules))
    options = {_EMPTY: 0}

    def entry(kind, key, item):
        rule, opts, pattern, _ = item
        opt_id = options.get(opts)
        if opt_id is None:
            opt_id = options[opts] = len(options)
            emit('o', _mask(opts.types), _mask(opts.excluded_types),
                 sorted(map(str, opts.domains)), sorted(map(str, opts.excluded_domains)),
                 opts.third_party)
        emit(kind, key, bases[rule.source] + rule.line, rule.text, opt_id,
             pattern.body if pattern else None,
             int(pattern.start) + 2 * pattern.end if pattern else 0)

    for index in (rules._requests, rules._navigation):
        batch = []
        first = 0
        for host, bucket in index._hosts.items():
            if type(bucket) is int:  # Re-encoding an already restored generation.
                pos = bucket
            elif (len(bucket) == 1 and bucket[0].pattern is None and bucket[0].options == _EMPTY
                  and bucket[0].rule.block and bucket[0].rule.text == f'||{host}^'):
                rule = bucket[0].rule
                pos = bases[rule.source] + rule.line
            else:
                for item in bucket:
                    entry('n', host, item)
                continue
            if batch and (pos != first + len(batch) or len(batch) == _BATCH):
                emit('h', first, batch)
                batch.clear()
            if not batch:
                first = pos
            batch.append(host)
        if batch:
            emit('h', first, batch)
        for buckets in index._grams.values():
            for gram, entries in buckets.items():
                for item in entries:
                    entry('g', gram, item)

    for (included, item), reason in rules.pages._seen.items():
        emit('p', bases[reason.source] + reason.line, reason.text, included,
             item.excluded, item.excepted, item.action)
    return bytes(out)


def _rows(data):
    _check(type(data) is bytes and 0 < len(data) <= MAX_BYTES)
    start = 0
    while start < len(data):
        end = data.find(b'\n', start, start + _MAX_ROW + 1)
        _check(end >= 0)
        try:
            row = json.loads(data[start:end].decode('ascii'))
        except RecursionError as exc:
            raise ValueError('invalid nested matcher record') from exc
        _check(type(row) is list and row and type(row[0]) is str)
        yield row
        start = end + 1


def _host(name):
    return type(name) is str and dns_hostname(name) == name


def _domains(names, *, page=False):
    _check(type(names) is list and all(type(s) is str for s in names))
    _check(names == sorted(set(names)))
    if page:
        _check(all(map(_host, names)))
        return tuple(names)
    hosts = []
    for name in names:
        host = _context_host(name)
        _check(host is not None and str(host) == name)
        hosts.append(host)
    return frozenset(hosts)


def _types(mask):
    _check(type(mask) is int and 0 <= mask < 1 << len(_TYPES))
    return frozenset(name for i, name in enumerate(_TYPES) if mask & (1 << i))


def _options(row):
    _, positive, negative, included, excluded, party = row
    types, neg = _types(positive), _types(negative)
    _check(types.isdisjoint(neg) and neg.isdisjoint(NAVIGATION_TYPES))
    _check(types.isdisjoint(NAVIGATION_TYPES) or (types <= NAVIGATION_TYPES and not neg))
    _check(party is None or type(party) is bool)
    domains, outside = _domains(included), _domains(excluded)
    _check(domains.isdisjoint(outside))
    return Options(types, neg, domains, outside, party, _load_psl() if party is not None else None)


class _Locations:
    """Claim source line spans without allocating a set of tuples per host."""

    def __init__(self, labels):
        self.labels = labels
        self.maps = [bytearray() for _ in labels]
        self.lines = 0

    def take(self, pos, length=1):
        _check(type(pos) is int and 0 <= pos >> engine._LINE_BITS < len(self.labels))
        source, line = pos >> engine._LINE_BITS, pos & engine._LINE_MASK
        end = line + length
        _check(line > 0 and end - 1 <= engine._MAX_LINES)
        used = self.maps[source]
        if end > len(used):
            self.lines += end - max(len(used), 1)
            _check(self.lines <= engine._MAX_LINES)
            used.extend(bytes(end - len(used)))
        _check(used.find(b'\x01', line, end) == -1)
        used[line:end] = b'\x01' * length
        return self.labels[source], line


def _text(value):
    _check(type(value) is str and 0 < len(value) <= engine._MAX_LINE and value.isascii()
           and '\r' not in value and '\n' not in value)


def decode(data: bytes, labels: tuple[str, ...]) -> RuleSet:
    rows = _rows(data)
    tag, version, names, count = next(rows)
    _check(tag == 'veto' and type(version) is int and version == FORMAT and names == list(labels))
    _check(0 < len(labels) <= 9 and labels[0] == 'veto.txt'
           and all(type(s) is str and engine._LABEL.fullmatch(s) for s in labels)
           and len({s.lower() for s in labels}) == len(labels))
    _check(type(count) is int and 0 <= count <= engine._MAX_LINES)
    rules = RuleSet()
    rules._labels = labels
    locations = _Locations(labels)
    options = [_EMPTY]
    pattern_work = 0
    last_page = -1
    for row in rows:
        kind = row[0]
        if kind == 'o':
            _check(len(options) <= count)
            options.append(_options(row))
            continue
        if kind == 'h':
            _, pos, hosts = row
            _check(type(hosts) is list and 1 <= len(hosts) <= _BATCH and all(map(_host, hosts)))
            locations.take(pos, len(hosts))
            buckets = rules._requests._hosts
            before = len(buckets)
            buckets.update(zip(hosts, range(pos, pos + len(hosts))))
            _check(len(buckets) == before + len(hosts))
            rules._count += len(hosts)
        elif kind in ('g', 'n'):
            _, key, pos, text, opt_id, body, flags = row
            source, line = locations.take(pos)
            _text(text)
            _check(type(opt_id) is int and 0 <= opt_id < len(options))
            _check(type(flags) is int and 0 <= flags < 4)
            opts = options[opt_id]
            block = not text.startswith('@@')
            if source != 'veto.txt':
                _check('redirect' not in opts.types and (block or 'document' not in opts.types))
            index = rules._requests
            if opts.types & NAVIGATION_TYPES:
                index = rules._navigation
                rules.has_navigation = True
            if kind == 'n':
                _check(_host(key))
                buckets = index._hosts
            else:
                _check(type(key) is str and 1 <= len(key) <= 3 and type(body) is str)
                buckets = index._grams.setdefault(len(key), {})
            if body is None:
                _check(kind == 'n' and flags == 0)
                pattern = None
            else:
                _check(type(body) is str and len(body) <= engine._MAX_LINE and body == body.lower()
                       and (not body or engine._BODY.fullmatch(body)))
                if kind == 'n':
                    _check(flags & 1 and (not body or body[0] in ':/?^')
                           and engine._host_tail(body, flags & 2) == body)
                else:
                    literal = engine._longest_literal(body)
                    _check(len(key) == min(3, len(literal)) and key in literal)
                pattern_work += engine._pattern_work(body)
                _check(pattern_work <= engine._MAX_PATTERN_WORK)
                # _Pattern escapes every literal. Never pass a disk string to re.compile.
                pattern = engine._Pattern(body, bool(flags & 1), bool(flags & 2))
            entries = buckets.setdefault(key, [])
            _check(type(entries) is list and (not entries or entries[-1].order < pos))
            entries.append(engine._Entry(Rule(block, text, line, source), opts, pattern, pos))
            rules._count += 1
        elif kind == 'p':
            _, pos, text, included, excluded, excepted, action = row
            source, line = locations.take(pos)
            _text(text)
            _check(type(excepted) is bool and pos > last_page)
            last_page = pos
            included = _domains(included, page=True)
            excluded = _domains(excluded, page=True)
            if type(action) is list:
                _check(included and 1 <= len(action) <= 4
                       and all(type(s) is str and len(s) <= engine._MAX_LINE for s in action))
                action = invocation(tuple(action))
                size = sum(map(len, action))
            else:
                _check(type(action) is str and len(action) <= engine._MAX_LINE)
                action = page_rules._selector(action)
                size = len(action)
            # The compiler charges expansion against original text. Don't let a
            # short reason pay for an oversized decoded CSS action or domain list.
            _check(size + sum(map(len, included)) + sum(map(len, excluded)) <= len(text) + 32)
            item = page_rules._Entry(excluded, excepted, action)
            _check((included, item) not in rules.pages._seen)
            rules.pages._insert(included, item, text, line, source)
            rules._count += 1
        else:
            raise ValueError('unknown matcher record')
        _check(rules._count <= count)
    _check(rules._count == count)
    return rules
