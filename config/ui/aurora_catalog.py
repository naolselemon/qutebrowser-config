"""Live, local sources for Aurora. No second history store or WebEngine requests."""

from collections import namedtuple
from itertools import chain, islice, zip_longest
import re
import time
from urllib.parse import parse_qsl, unquote, urlsplit

from qutebrowser.browser import history
from qutebrowser.config import config as runtime_config
from qutebrowser.mainwindow.mainwindow import MainWindow
from qutebrowser.misc import sql
from qutebrowser.qt import sip
from qutebrowser.qt.core import QUrl
from qutebrowser.utils import message, objreg, urlutils


_Page = namedtuple('Page', 'kind title url detail icon tab win_id', defaults=(None, None, None))
_ENCODED = QUrl.UrlFormattingOption.RemovePassword | QUrl.ComponentFormattingOption.FullyEncoded
_ROOT = re.compile(r'^(https?://[^/?#]+)(?=[?#]|$)')
_HISTORY_ROWS = 256


def _rank(title, address, query, words):
    if not words:
        return 0
    title = title.casefold()
    url = address.casefold()
    if title == query or url == query:
        return 0
    if title.startswith(query) or url.partition('://')[-1].removeprefix('www.').startswith(query):
        return 1
    if '%' in url:
        url += ' ' + unquote(address).casefold()
    if query in title or query in url:
        return 2
    if len(words) > 1 and all(word in title or word in url for word in words):
        return 3
    return None


def _tabs(window, query, words):
    # Prefer this window on ties. Retain the widget, never the transient index.
    for peer in sorted(objreg.window_registry.values(), key=lambda w: w is not window):
        if sip.isdeleted(peer) or peer.is_private != window.is_private or peer.tabbed_browser.is_shutting_down:
            continue
        tabs = peer.tabbed_browser.widget
        for index in range(tabs.count()):
            tab = tabs.widget(index)
            if tab.pending_removal:
                continue
            url = peer._zen_tab_restore_url(tab)
            if url is None:
                url = tab.url()
            address = url.toString(_ENCODED)
            title = tabs.page_title(index) or url.fileName() or url.host() or 'Untitled tab'
            rank = _rank(title, address, query, words)
            if rank is not None:
                icon = peer._zen_tab_logo(tab, tabs.tabIcon(index))
                yield rank, _Page('tab', title, address, 'Switch to tab', icon, tab, peer.win_id)


def _marks(query, words):
    for kind in ('bookmark', 'quickmark'):
        marks = objreg.get(kind + '-manager').marks
        for key, value in reversed(marks.items()):
            address, title = (key, value) if kind == 'bookmark' else (value, key)
            rank = _rank(title, address, query, words)
            if rank is None:
                continue
            url = QUrl.fromUserInput(address)
            if url.isValid():
                yield rank, _Page(kind, title or url.host() or address, url.toString(_ENCODED), kind.title())


def _limit(setting, maximum):
    return maximum if setting < 0 else min(setting, maximum)


def _entries(maximum, needle=''):
    size = _limit(runtime_config.val.completion.web_history.max_items, maximum)
    if not size:
        return
    # Use qute's indexed, exclusion-aware, non-redirect table. Bound the window
    # *before* filtering: even a miss must not walk a whole profile on each key.
    store = history.web_history
    try:
        if needle:
            yield from store.database.query('''
                SELECT url, title, last_atime FROM (
                    SELECT url, title, last_atime FROM CompletionHistory
                    ORDER BY last_atime DESC LIMIT :size
                ) WHERE instr(lower(url), :term) OR instr(lower(title), :term)
            ''').run(size=size, term=needle)
        else:
            yield from store.completion.select('last_atime', 'desc', limit=size)
    except sql.KnownError as error:
        # An unavailable history database must not prevent switching tabs.
        message.error('Could not read history: ' + error.text())


def _age(seconds):
    for unit, name in ((86400, 'day'), (3600, 'hour'), (60, 'min')):
        if seconds >= unit:
            count = seconds // unit
            return f'{count} {name}{"s" if count != 1 else ""} ago'
    return 'Just now'


def _history(query, words):
    # SQLite's lower() is ASCII-only. Prefilter on one literal, then match
    # the remaining words and encoded/decoded forms with Python casefold.
    needle = max((w for w in words if w.isascii() and '%' not in w), key=len, default='')
    now = int(time.time())
    for entry in _entries(8192 if words else _HISTORY_ROWS, needle):
        url = QUrl(entry.url)
        address = url.toString(_ENCODED)
        rank = _rank(entry.title, address, query, words)
        if rank is not None:
            title = entry.title or url.host() or entry.url
            yield rank, _Page('history', title, address, _age(now - entry.last_atime))


_OPEN = re.compile(r'^:open\s+(?:(?:--(?:related|bg|tab|window|secure)|-[rbtws]+)\s+)*')


def _commands(window, engine, prefix):
    settings = runtime_config.val
    engines = settings.url.searchengines
    quickmarks = objreg.get('quickmark-manager').marks
    count = _limit(settings.completion.cmd_history_max_items, 500)
    for line in islice(reversed(window.status.cmd.history.history), count):
        # Read only explicit public :open forms, never expand or run a line.
        if match := _OPEN.match(line):
            text = line[match.end():].strip()
            if text.startswith('-- '):
                text = text[3:].lstrip()
            elif text.startswith('-'):  # Unknown or private destination.
                continue
            if not text or text in quickmarks or text in engines:
                continue
            parts = text.split(maxsplit=1)
            if parts[0] in engines:
                if parts[0] == engine:
                    yield parts[1]
            elif (engine == 'DEFAULT' and text.casefold().startswith(prefix)
                  and not text.startswith(('@', '/', '~/', './', '../'))):
                # Never invoke qute's optional DNS URL classification here.
                if settings.url.auto_search == 'dns':
                    if QUrl.fromUserInput(text).isValid():
                        continue
                elif urlutils.is_url(text):
                    continue
                yield text
        elif line.startswith(':' + engine + ' ') and settings.aliases.get(engine) == 'open ' + engine:
            yield line[len(engine) + 2:]


def _search_urls(template):
    # Only infer terms from a field explicitly designated by the configured
    # engine, never an arbitrary site with a parameter named 'q'.
    target = urlsplit(template)
    key = next((k for k, v in parse_qsl(target.query)
                if v in ('{}', '{0}', '{quoted}', '{semiquoted}', '{unquoted}')), None)
    if not key or not target.netloc:
        return
    for entry in _entries(256, target.netloc.lower()):
        url = urlsplit(entry.url)
        if (url.scheme == target.scheme and url.netloc == target.netloc
                and (url.path or '/') == (target.path or '/')):
            for name, term in parse_qsl(url.query):
                if name == key:
                    yield term


class _Catalog:
    def __init__(self, window):
        self.window = window

    def pages(self, query, scope):
        query = query.strip().casefold()
        words = query.split()
        sources = []
        if scope in ('tabs', 'all'):
            sources.append(_tabs(self.window, query, words))
        if scope in ('bookmarks', 'all'):
            sources.append(_marks(query, words))
        if scope in ('history', 'all') and not self.window.is_private:
            sources.append(islice(_history(query, words), _HISTORY_ROWS))

        groups, seen = [], set()
        for source in sources:
            group = []
            ranked = sorted(source, key=lambda item: item[0]) if words else source
            for _, page in ranked:
                if scope == 'all' and page.url:
                    # A typed host and its navigated root have the same target.
                    key = _ROOT.sub(r'\1/', page.url)
                    if key in seen:
                        continue
                    seen.add(key)
                group.append(page)
            if scope != 'all':
                return group
            groups.append(group)
        # Resolve collisions by source priority *before* interleaving, so an
        # open tab wins even if the bookmark would otherwise appear first.
        return [page for row in zip_longest(*groups) for page in row if page is not None]

    def recent(self, query, engine):
        if self.window.is_private:
            return []
        template = runtime_config.val.url.searchengines[engine]
        prefix = query.strip().casefold()
        result, seen = [], {prefix}
        for term in chain(_commands(self.window, engine, prefix), _search_urls(template)):
            term = term.strip()
            folded = term.casefold()
            if (not folded.startswith(prefix) or folded in seen or not term.isprintable()
                    or ';;' in term or '{' in term or '}' in term):
                continue
            seen.add(folded)
            result.append(term)
            if len(result) == 2:
                break
        return result


MainWindow._zen_aurora_catalog = _Catalog
