"""The only data-only uBO calls Veto accepts for its isolated document world."""
import re
from functools import cache
from pathlib import Path


# Unescaped ASCII subset of CSS identifiers. No combinators, pseudo-classes,
# multiple tokens, attribute selectors or syntax to interpolate into code.
_IDENT = re.compile(r'(?:[A-Za-z_]|-[A-Za-z_-])[A-Za-z0-9_-]*')
_SELECTOR = re.compile(r'[.#]' + _IDENT.pattern)
_DATA_ATTR = re.compile(r'data-[a-z][a-z0-9_-]*')


def invocation(fields: tuple[str, ...]) -> tuple[str, ...]:
    """Canonicalize one tokenized +js invocation or raise ValueError.

    Omitted and explicitly empty defaults have the same identity for exceptions.
    """
    if not fields:
        raise ValueError('missing scriptlet name')
    name = fields[0].removesuffix('.js')
    if name in ('remove-class', 'rc'):
        if not 2 <= len(fields) <= 4 or not _IDENT.fullmatch(fields[1]):
            raise ValueError('remove-class requires one ordinary class name')
        selector = fields[2] if len(fields) >= 3 else ''
        if selector and not _SELECTOR.fullmatch(selector):
            raise ValueError('remove-class selector must be a single .class or #id')
        call = ('remove-class', fields[1])
        if len(fields) == 4 and fields[3]:
            flags = fields[3].split(' ')
            if len(flags) > 2 or any(flag not in ('complete', 'stay') for flag in flags) or (
                len(flags) == 2 and flags[0] == flags[1]
            ):
                raise ValueError('remove-class behavior accepts only complete and stay')
            return (*call, selector, 'complete stay' if len(flags) == 2 else flags[0])
        return (*call, selector) if selector else call

    if name == 'set-attr':
        if len(fields) not in (3, 4) or not _SELECTOR.fullmatch(fields[1]):
            raise ValueError('set-attr requires a single .class or #id and a data-* attribute')
        if not _DATA_ATTR.fullmatch(fields[2]):
            raise ValueError('set-attr may only change lowercase data-* attributes')
        call = ('set-attr', fields[1], fields[2])
        if len(fields) == 3 or not fields[3]:
            return call
        value = fields[3]
        if value in ('true', 'false'):
            return (*call, value)
        if value.isascii() and value.isdecimal():
            number = value.lstrip('0') or '0'
            if len(number) < 5 or (len(number) == 5 and number < '32768'):
                return (*call, number)
        raise ValueError('set-attr value must be empty, true, false, or a decimal in 0..32767')

    raise ValueError('unsupported scriptlet')


@cache
def library_source() -> str:
    """Declarations for the private document runner, not a standalone global script."""
    return Path(__file__).with_name('vendor').joinpath('ubo-dom.js').read_text(encoding='utf-8')
