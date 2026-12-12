"""Live, local sources for Aurora. No second history store or WebEngine requests."""

from collections import namedtuple
from itertools import chain, islice, zip_longest
import re
from urllib.parse import parse_qsl, urlsplit

from qutebrowser.config import config as runtime_config
from qutebrowser.mainwindow.mainwindow import MainWindow
from qutebrowser.qt import sip
from qutebrowser.qt.core import QUrl
from qutebrowser.utils import objreg, urlutils

from aurora_search.index import Query
from aurora_search.sources import Library


_Page = namedtuple('Page', 'kind title url detail icon tab win_id', defaults=(None, None, None))
_ROOT = re.compile(r'^(https?://[^/?#]+)(?=[?#]|$)')
_HISTORY_ROWS = 256
_SOURCE_BONUS = {'tab': 4, 'bookmark': 2, 'quickmark': 2}


def _score(rank, kind, doc, store):
    bonus = _SOURCE_BONUS[kind]
    if store is not None:
        key = QUrl(doc.url).toString()
        if visit := store.pages.index.docs.get(key):
            weight, recent, _, _ = store.pages.priority[visit]
            return rank, weight - bonus, recent
    return rank, -bonus, 0


def _tabs(window, query, store):
    # Prefer this window on ties. Retain the widget, never the transient index.
    for peer in sorted(objreg.window_registry.values(), key=lambda w: w is not window):
        if sip.isdeleted(peer) or peer.is_private != window.is_private or peer.tabbed_browser.is_shutting_down:
            continue
        tabs = peer.tabbed_browser.widget
        for index, rank, doc in peer._zen_aurora_tabs.matches(query):
            icon = peer._zen_tab_logo(doc.key, tabs.tabIcon(index))
            page = _Page('tab', doc.title, doc.url, 'Switch to tab', icon, doc.key, peer.win_id)
            yield _score(rank, 'tab', doc, store), page


def _marks(query, store):
    for marks in MainWindow._zen_aurora_library.marks:
        for rank, doc in marks.matches(query):
            page = _Page(marks.kind, doc.title, doc.url, marks.kind.title())
            yield _score(rank, marks.kind, doc, store), page


def _limit(setting, maximum):
    return maximum if setting < 0 else min(setting, maximum)


def _age(seconds):
    for unit, name in ((86400, 'day'), (3600, 'hour'), (60, 'min')):
        if seconds >= unit:
            count = seconds // unit
            return f'{count} {name}{"s" if count != 1 else ""} ago'
    return 'Just now'


def _history(query, store):
    pages = store.pages
    if not query.text:
        for stamp, _, url in islice(pages.order, _HISTORY_ROWS):
            doc = pages.index.docs[url]
            yield (0, 0, stamp), _Page('history', doc.title, doc.url, _age(store.now + stamp))
        return

    # Rank first, then truncate. No scoring of weaker tiers once the display
    # limit is filled. Native rowid breaks ties between visits in one second.
    remaining = _HISTORY_ROWS
    for rank, group in pages.index.bands(query):
        for bonus, stamp, _, doc in pages.best(group, remaining):
            yield (rank, bonus, stamp), _Page('history', doc.title, doc.url, _age(store.now + stamp))
        remaining -= min(remaining, len(group))
        if not remaining:
            break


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
    store = MainWindow._zen_aurora_library.history.ready()
    for _, _, raw in islice(store.pages.order, _HISTORY_ROWS):
        if target.netloc not in raw:
            continue
        url = urlsplit(raw)
        if (url.scheme == target.scheme and url.netloc == target.netloc
                and (url.path or '/') == (target.path or '/')):
            for name, term in parse_qsl(url.query):
                if name == key:
                    yield term


class _Catalog:
    def __init__(self, window):
        self.window = window

    def pages(self, query, scope, *, use_history=True):
        query = Query(query)
        store = None
        if use_history and not self.window.is_private:
            store = MainWindow._zen_aurora_library.history.ready()
        activity = store if query.text else None
        sources = []
        if scope in ('tabs', 'all'):
            sources.append(_tabs(self.window, query, activity))
        if scope in ('bookmarks', 'all'):
            sources.append(_marks(query, activity))
        if scope in ('history', 'all') and store is not None:
            sources.append(_history(query, store))

        if query.text:
            ranked, targets = [], {}
            for score, page in chain.from_iterable(sources):
                if scope == 'all' and page.url:
                    # Keep the live tab action, but let an exact bookmark or
                    # history alias improve the same destination's placement.
                    key = _ROOT.sub(r'\1/', page.url)
                    if key in targets:
                        index = targets[key]
                        old, action = ranked[index]
                        if score[0] < old[0]:
                            ranked[index] = ((score[0], *old[1:]), action)
                        continue
                    targets[key] = len(ranked)
                ranked.append((score, page))
            ranked.sort(key=lambda item: item[0])
            return [page for _, page in ranked]

        # With no query, keep the overview in tab, saved and recent order.
        groups, seen = [], set()
        for source in sources:
            group = []
            for _, page in source:
                if scope == 'all' and page.url:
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


def _install(window):
    if MainWindow._zen_aurora_library is None:
        MainWindow._zen_aurora_library = Library()
    MainWindow._zen_aurora_library.install(window)


_previous = getattr(MainWindow, '_zen_aurora_library', None)
if _previous is not None:
    _previous.dispose()
del _previous
MainWindow._zen_aurora_library = None
MainWindow._zen_aurora_catalog = _Catalog
MainWindow._zen_aurora_install = staticmethod(_install)
for _window in tuple(objreg.window_registry.values()):
    _install(_window)
