"""Compile Veto's ABP-style subset; no browser or network access required."""
import re
from collections.abc import Iterable
from typing import NamedTuple

from .options import NAVIGATION_TYPES, Options, dns_hostname
from .page_rules import PageRules


# RFC 3986 ASCII URL characters (except brackets, fragments and the option
# delimiter), plus the two pattern operators. Do not reinterpret list syntax.
_BODY = re.compile(r"[a-zA-Z0-9._~:/?!&'()+,;=@%*^-]+")
_SEPARATOR = r'(?:[^a-z0-9_%.-]|\Z)'
_HOST_TAIL = re.compile(r'[:/?^]')
_PORT = re.compile(r':([0-9]{1,5})(?=[/?^]|\Z)')
_AUTHORITY_END = re.compile(r'[:/?]')
_HEADER = re.compile(r'\[Adblock(?: Plus(?: [0-9]+(?:\.[0-9]+)*)?)?\]')
_NEWLINE = re.compile(r'\r\n?|\n')
_LABEL = re.compile(r'[a-zA-Z0-9][a-zA-Z0-9._-]{0,31}')
_REDIRECT_COMMENT = re.compile(r'!\s*redirect\s*:', re.IGNORECASE)
_MAX_LINES = 250_000
_MAX_LINE = 4096
_MAX_PATTERN_WORK = 2 * 1024 * 1024


class Rule(NamedTuple):
    block: bool
    text: str
    line: int
    source: str


class _Pattern:
    """Search fixed-width-or-EOF chunks in order; never backtrack across '*'."""
    __slots__ = ('body', 'start', 'end', 'parts')

    def __init__(self, body: str, start: bool, end: bool):
        self.body = body  # Data-only cache recipe; never persist or trust a regex.
        self.end = end
        self.start = start and not body.startswith('*')
        chunks = [chunk for chunk in body.split('*') if chunk] or ['']  # ||host|
        self.parts = []
        for i, chunk in enumerate(chunks):
            expr = _SEPARATOR.join(re.escape(s) for s in chunk.split('^'))
            if end and i == len(chunks) - 1 and not body.endswith('*'):
                expr += r'\Z'
            self.parts.append(re.compile(expr))

    def matches(self, url: str, pos: int) -> bool:
        for i, part in enumerate(self.parts):
            hit = part.match(url, pos) if i == 0 and self.start else part.search(url, pos)
            if hit is None:
                return False
            pos = hit.end()
        return True


def _pattern_work(body):
    return len(body) + 64 * (1 + body.count('*') + body.count('^'))


class _Entry(NamedTuple):
    rule: Rule
    options: Options
    pattern: _Pattern | None  # None for the common ||hostname^ case
    order: int


def _parse_pattern(text: str) -> tuple[str | None, str, bool, bool]:
    if text.startswith('/') and text.endswith('/') and len(text) > 1:
        raise ValueError('regular expression filters are not supported')
    host_anchor = text.startswith('||')
    start = text.startswith('|')
    body = text[2:] if host_anchor else text[1:] if start else text
    end = body.endswith('|')
    if end:
        body = body[:-1]
    if not _BODY.fullmatch(body):
        raise ValueError('expected an ASCII network URL pattern')
    body = body.lower()
    if not host_anchor:
        if not body.strip('*^'):
            raise ValueError('URL patterns need at least one literal character')
        return None, body, start, end

    boundary = _HOST_TAIL.search(body)
    split = boundary.start() if boundary else len(body)
    host = dns_hostname(body[:split])
    if host is None:
        raise ValueError('expected an ASCII DNS hostname')
    return host, _host_tail(body[split:], end), True, end


def _host_tail(tail, end):
    if not tail and not end:
        raise ValueError('expected a boundary after the DNS hostname')
    if tail.startswith(':'):
        port = _PORT.match(tail)
        if not port or int(port[1]) > 65535:
            raise ValueError('expected a literal port between 0 and 65535')
        if port.end() == len(tail) and not end:
            tail += '^'  # :80 must not match :8080.
    return tail


def _longest_literal(body):
    return max(re.split(r'[*^]+', body), key=len)


def _lines(text: str):
    """Only CR, LF and CRLF are line breaks; don't allocate an unbounded split list."""
    start = 0
    for newline in _NEWLINE.finditer(text):
        yield text[start:newline.start()]
        start = newline.end()
    if start < len(text):
        yield text[start:]


class RuleSet:
    def __init__(self):
        self._requests = _Index()
        self._navigation = _Index()
        self._labels = ()
        self._count = 0
        self.has_navigation = False
        self.pages = PageRules()

    @classmethod
    def parse(cls, lines: Iterable[str]) -> 'RuleSet':
        return cls._compile((('veto.txt', lines),), aggregate=False)

    @classmethod
    def from_sources(cls, payload: tuple[tuple[str, str], ...]) -> 'RuleSet':
        """Compile one complete candidate. Only veto.txt uses the local file format."""
        if not payload or payload[0][0] != 'veto.txt' or len(payload) > 9:
            raise ValueError('expected veto.txt followed by up to eight subscriptions')
        labels = set()
        for source, _ in payload:
            if not _LABEL.fullmatch(source) or source.lower() in labels:
                raise ValueError('invalid or repeated source label')
            labels.add(source.lower())
        return cls._compile(((source, _lines(text)) for source, text in payload), aggregate=True)

    @classmethod
    def _compile(cls, sources, *, aggregate):
        candidate = cls()
        compiler = _Compiler(candidate)
        total_lines = errors = 0
        examples = []

        def reject(source, line, reason):
            nonlocal errors
            errors += 1
            if not aggregate:
                raise ValueError(f'line {line}: {reason}') from None
            if len(examples) < 4:
                examples.append(f'{source} line {line}: {str(reason)[:160]}')

        for source, lines in sources:
            candidate._labels += (source,)
            remote = source != 'veto.txt'
            needs_header = remote
            initial_errors = errors
            found = False
            number = 0
            for number, raw in enumerate(lines, 1):
                total_lines += 1
                if total_lines > _MAX_LINES:
                    raise ValueError(f'{source} line {number}: ruleset exceeds {_MAX_LINES} lines')
                text = raw.rstrip('\r\n')
                if len(text) > _MAX_LINE:
                    reject(source, number, f'line exceeds {_MAX_LINE} characters')
                    continue
                if not text or text.isspace():
                    continue
                if needs_header:
                    if not _HEADER.fullmatch(text):
                        reject(source, number, 'expected an [Adblock] or [Adblock Plus] list header')
                        break
                    needs_header = False
                    continue
                if text.startswith('!'):
                    if '!#' in text or _REDIRECT_COMMENT.match(text):
                        reject(source, number, 'list directives and subscription redirects are unsupported')
                    continue
                try:
                    compiler.add(text, source, number, remote)
                except ValueError as error:
                    reject(source, number, error)
                else:
                    found = True  # A valid duplicate is still a filter in this source.
            if remote and not found and errors == initial_errors:
                reject(source, number or 1, 'empty subscription: expected a header and at least one filter')
        if errors:
            raise ValueError(f'{errors} incompatible line(s): ' + '; '.join(examples))
        candidate._count = len(compiler.seen) + len(candidate.pages)
        return candidate

    def __len__(self) -> int:
        return self._count

    def match(self, url: str, host: str, source: str, kind: str) -> Rule | None:
        index = self._navigation if kind in NAVIGATION_TYPES else self._requests
        return index.match(url, host, source, kind, self._labels)


class _Compiler:
    """Transient state shared across all files, never retained by the active matcher."""

    def __init__(self, rules):
        self.rules = rules
        self.seen = set()
        self.options = {}
        self.pattern_work = 0

    def add(self, text, source, number, remote):
        if '#' in text and self.rules.pages.add(text, number, source):
            return
        block = not text.startswith('@@')
        pattern_text, sep, modifiers = (text if block else text[2:]).partition('$')
        if sep and not modifiers:
            raise ValueError('empty option list')
        host, body, start, end = _parse_pattern(pattern_text)
        options = self.options.get(modifiers)
        if options is None:
            options = self.options[modifiers] = Options.parse(modifiers)
        if remote:
            if 'redirect' in options.types:
                raise ValueError('the Veto redirect event is local-only; resource rewrites are unsupported')
            if not block and 'document' in options.types:
                raise ValueError('whole-site document exceptions are unsupported in subscriptions')
            if '.' in pattern_text and dns_hostname(pattern_text) is not None:
                raise ValueError('ambiguous bare hostname: use an explicit ||hostname^ filter')
        key = block, host, body, start, end, options
        if key in self.seen:
            return
        pattern = None
        if not host or body != '^' or end:
            # Each wildcard creates another compiled chunk; each separator a regex branch.
            # Domain-only lists bypass regex compilation and don't spend this budget.
            work = _pattern_work(body)
            if self.pattern_work + work > _MAX_PATTERN_WORK:
                raise ValueError('ruleset exceeds complex network pattern budget')
            self.pattern_work += work
            pattern = _Pattern(body, start, end)
        entry = _Entry(Rule(block, text, number, source), options, pattern, len(self.seen))
        self.seen.add(key)
        if options.types & NAVIGATION_TYPES:
            self.rules.has_navigation = True
            self.rules._navigation.add(host, body, entry)
        else:
            self.rules._requests.add(host, body, entry)


# A singleton bucket for a canonical unconditional host block needs only its
# location. Recreate the reason on a hit, not 90,000 times during startup.
_LINE_BITS = _MAX_LINES.bit_length()
_LINE_MASK = (1 << _LINE_BITS) - 1


class _Index:
    def __init__(self):
        self._hosts: dict[str, list[_Entry] | int] = {}
        self._grams: dict[int, dict[str, list[_Entry]]] = {}

    def add(self, host, body, entry):
        if host:
            self._hosts.setdefault(host, []).append(entry)
            return
        # Every hit contains this gram, even inside a longer URL token.
        # Favor a less crowded bucket when rules share a URL prefix.
        literal = _longest_literal(body)
        size = min(3, len(literal))
        buckets = self._grams.setdefault(size, {})
        gram = min((literal[i:i + size] for i in range(len(literal) - size + 1)),
                   key=lambda s: len(buckets.get(s, ())))
        buckets.setdefault(gram, []).append(entry)

    def match(self, url: str, host: str, source: str, kind: str, labels) -> Rule | None:
        """Match a fully encoded URL (no credentials/fragment) and its parsed host."""
        suffix = dns_hostname(host) if self._hosts else None
        folded = None
        tail_pos = None
        host_block = None
        while suffix:
            bucket = self._hosts.get(suffix, ())
            if type(bucket) is int:
                if host_block is None:
                    host_block = Rule(True, f'||{suffix}^', bucket & _LINE_MASK,
                                      labels[bucket >> _LINE_BITS])
                bucket = ()
            for rule, options, pattern, _ in bucket:
                if rule.block and host_block is not None:
                    continue
                if pattern is not None:
                    if tail_pos is None:
                        folded = url.lower()
                        # Only reached for a parsed DNS authority (never an IPv6 literal).
                        tail = _AUTHORITY_END.search(folded, folded.index('//') + 2)
                        tail_pos = tail.start() if tail else len(folded)
                    if not pattern.matches(folded, tail_pos):
                        continue
                if options.matches(host, source, kind):
                    if not rule.block:
                        return rule  # Longest hostname, then earliest line.
                    host_block = rule
            dot = suffix.find('.')
            if dot == -1:
                break
            suffix = suffix[dot + 1:]

        if not self._grams:
            return host_block
        if folded is None:
            folded = url.lower()
        best = None
        visited = set()
        for size, buckets in self._grams.items():
            for i in range(len(folded) - size + 1):
                gram = folded[i:i + size]
                entries = buckets.get(gram)
                if entries is None or gram in visited:
                    continue
                visited.add(gram)
                for entry in entries:
                    rule, options, pattern, order = entry
                    if rule.block and (host_block or (best and not best.rule.block)):
                        continue
                    if best and rule.block == best.rule.block and order >= best.order:
                        continue
                    if pattern.matches(folded, 0) and options.matches(host, source, kind):
                        best = entry
        return best.rule if best else host_block
