"""Veto network rule modifiers. Party rules require libpsl.so.5 with a built-in PSL.

If unavailable, compiling a party rule raises ValueError rather than guessing site
boundaries. Other rules do not load the library. No request history is retained.
"""
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import cache
from ipaddress import IPv4Address, IPv6Address
from socket import inet_aton


RESOURCE_TYPES = frozenset(('document', 'subdocument', 'image', 'stylesheet', 'script',
                            'font', 'xmlhttprequest', 'media', 'object', 'ping',
                            'websocket', 'other', 'csp_report'))
NAVIGATION_TYPES = frozenset(('popup', 'redirect'))
_FILTER_TYPES = RESOURCE_TYPES | NAVIGATION_TYPES
_TYPE_ALIASES = {'xhr': 'xmlhttprequest', 'frame': 'subdocument', 'css': 'stylesheet'}
_PARTY = {'third-party': True, '3p': True, 'first-party': False, '1p': False}
_LABEL = r'[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?'
_DNS_NAME = re.compile(rf'{_LABEL}(?:\.{_LABEL})*')
_Host = str | IPv4Address | IPv6Address
_Site = Callable[[str], bytes]


def normalize_type(name: str) -> str | None:
    """Return the canonical resource name, never substituting 'other' for unknown."""
    if name in _FILTER_TYPES:
        return name
    if not name or not name.isascii():
        return None
    name = name.lower()
    return name if name in _FILTER_TYPES else _TYPE_ALIASES.get(name)


def dns_hostname(host: str) -> str | None:
    """Canonical ASCII DNS name, excluding IP literals and legacy IPv4 forms."""
    host = host.removesuffix('.')
    if len(host) > 253 or not _DNS_NAME.fullmatch(host):
        return None
    if host[0].isdigit():
        try:
            inet_aton(host)
        except OSError:
            pass
        else:
            return None
    return host if host.islower() else host.lower()


def _context_host(host: str) -> _Host | None:
    dns = dns_hostname(host)
    if dns is not None or not host:
        return dns
    try:
        if ':' in host and '%' not in host:
            if host.startswith('[') and host.endswith(']'):
                host = host[1:-1]
            return IPv6Address(host)
        return IPv4Address(host.removesuffix('.'))
    except ValueError:
        return None


@cache
def _load_psl() -> _Site:
    # Called only when compiling party options. psl_builtin() uses compiled-in
    # ICANN and PRIVATE data, unlike psl_latest() which can consult disk.
    import ctypes
    error = 'party modifiers require libpsl.so.5 with a built-in Public Suffix List'
    try:
        lib = ctypes.CDLL('libpsl.so.5')
        lib.psl_builtin.argtypes = ()
        lib.psl_builtin.restype = ctypes.c_void_p
        registrable = lib.psl_registrable_domain
        registrable.argtypes = (ctypes.c_void_p, ctypes.c_char_p)
        registrable.restype = ctypes.c_char_p
    except (OSError, AttributeError) as exc:
        raise ValueError(error) from exc
    context = lib.psl_builtin()
    if not context:
        raise ValueError(error)

    def site(host: str) -> bytes:
        name = host.encode('ascii')
        return registrable(context, name) or name  # A bare public suffix stands alone.

    return site


def _same_site(a: _Host, b: _Host, site: _Site) -> bool:
    if a == b:
        return True
    # IP addresses and single-label hosts are identified by exact host only.
    return (isinstance(a, str) and isinstance(b, str) and '.' in a and '.' in b
            and site(a) == site(b))


def _parse_domains(text: str) -> tuple[frozenset[_Host], frozenset[_Host]]:
    include = set()
    exclude = set()
    for part in text.split('|'):
        host = _context_host(part.removeprefix('~'))
        if host is None:
            raise ValueError(f'invalid domain option: {part!r}')
        if host in include or host in exclude:
            raise ValueError(f'repeated or contradictory domain: {part!r}')
        (exclude if part.startswith('~') else include).add(host)
    return frozenset(include), frozenset(exclude)


@dataclass(frozen=True, slots=True)
class Options:
    types: frozenset[str] = frozenset()
    excluded_types: frozenset[str] = frozenset()
    domains: frozenset[_Host] = frozenset()
    excluded_domains: frozenset[_Host] = frozenset()
    third_party: bool | None = None
    _site: _Site | None = field(default=None, repr=False, compare=False)

    @classmethod
    def parse(cls, text: str) -> 'Options':
        if not text:
            return cls()
        if not text.isascii():
            raise ValueError('expected ASCII modifiers and hosts (use DNS A-labels)')
        types = set()
        excluded_types = set()
        domains = None
        third_party = None
        for option in text.lower().split(','):
            if option.startswith('domain='):
                if domains is not None:
                    raise ValueError('repeated domain option')
                domains = _parse_domains(option[7:])
                continue
            name = option.removeprefix('~')
            negative = name != option
            if name in _PARTY:
                if third_party is not None:
                    raise ValueError('repeated or contradictory party option')
                third_party = _PARTY[name] != negative
                continue
            kind = normalize_type(name)
            if kind is None:
                raise ValueError(f'unsupported network modifier: {option!r}')
            if negative and kind in NAVIGATION_TYPES:
                raise ValueError('navigation modifiers must be positive')
            if kind in types or kind in excluded_types:
                raise ValueError(f'repeated or contradictory resource type: {option!r}')
            (excluded_types if negative else types).add(kind)
        if types & NAVIGATION_TYPES and (types - NAVIGATION_TYPES or excluded_types):
            raise ValueError('use separate rules for navigation events and network resources')
        include, exclude = domains or (frozenset(), frozenset())
        return cls(frozenset(types), frozenset(excluded_types), include, exclude,
                   third_party, _load_psl() if third_party is not None else None)

    def _domain_matches(self, host: _Host) -> bool:
        included = not self.domains
        while True:
            if host in self.excluded_domains:
                return False
            included = included or host in self.domains
            if included and not self.excluded_domains:
                return True
            dot = host.find('.') if isinstance(host, str) else -1
            if dot == -1:
                return included
            host = host[dot + 1:]

    def matches(self, host: str, source: str, kind: str) -> bool:
        if self.types or self.excluded_types:
            kind = normalize_type(kind)
            if kind is None or kind in self.excluded_types or (self.types and kind not in self.types):
                return False
        if not (self.domains or self.excluded_domains or self._site):
            return True
        origin = _context_host(source)
        if origin is None:
            return False
        if (self.domains or self.excluded_domains) and not self._domain_matches(origin):
            return False
        if self._site is None:
            return True
        target = _context_host(host)
        return target is not None and _same_site(origin, target, self._site) != self.third_party
