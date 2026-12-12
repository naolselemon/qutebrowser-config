"""Live, local sources for Aurora. No second history store or WebEngine requests."""

from collections import namedtuple
from functools import partial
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


def _target(url):
    # Most URLs already have a path. Only build a replacement for a bare origin.
    root = _ROOT.match(url)
    return root[1] + '/' + url[root.end():] if root else url


def _score(rank, kind, doc, store):
    bonus = _SOURCE_BONUS[kind]
    if store is not None:
        key = QUrl(doc.url).toString()
        if entry := store.pages.entries.get(key):
            weight, recent, _, _ = entry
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


def _marks(matches, store):
    for kind, rank, doc in matches:
        page = _Page(kind, doc.title, doc.url, kind.title())
        yield _score(rank, kind, doc, store), page


def _limit(setting, maximum):
    return maximum if setting < 0 else min(setting, maximum)


def _age(seconds):
    for unit, name in ((86400, 'day'), (3600, 'hour'), (60, 'min')):
        if seconds >= unit:
            count = seconds // unit
            return f'{count} {name}{"s" if count != 1 else ""} ago'
    return 'Just now'


def _newest(store):
    for stamp, _, url in islice(store.pages.order, _HISTORY_ROWS):
        doc = store.pages.entries[url][3]
        yield (0, 0, stamp), _Page('history', doc.title, doc.url, _age(store.now + stamp))


def _history(query, index, now):
    # Rank first, then truncate. Native rowid breaks ties within one second.
    for rank, (bonus, stamp, _, doc) in index.ranked(query, _HISTORY_ROWS):
        yield (rank, bonus, stamp), _Page('history', doc.title, doc.url, _age(now + stamp))


def _saved(query, index, order):
    return sorted(index.matches(query), key=lambda pair: order[pair[1].key], reverse=True)


def _lookup(text, marks, index, now, previous, cancel):
    # Only indexes owned by the worker can cross the thread boundary.
    query = Query(text, cancel, previous)
    saved = {kind: _saved(query, source, order) for kind, source, order in marks}
    visits = list(_history(query, index, now)) if index is not None else None
    return query, saved, visits


_OPEN = re.compile(r'^:open\s+(?:(?:--(?:related|bg|tab|window|secure)|-[rbtws]+)\s+)*')


def _commands(window, engine, prefix, engines):
    history = window.status.cmd.history.history
    if not history:
        return
    settings = runtime_config.val
    quickmarks = objreg.get('quickmark-manager').marks
    count = _limit(settings.completion.cmd_history_max_items, 500)
    for line in islice(reversed(history), count):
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


def _search_urls(template, drain):
    # Only infer terms from a field explicitly designated by the configured
    # engine, never an arbitrary site with a parameter named 'q'.
    target = urlsplit(template)
    key = next((k for k, v in parse_qsl(target.query)
                if v in ('{}', '{0}', '{quoted}', '{semiquoted}', '{unquoted}')), None)
    if not key or not target.netloc:
        return
    store = MainWindow._zen_aurora_library.history.ready(drain=drain)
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
        self._refinement = None

    def large(self, scope, use_history):
        library = MainWindow._zen_aurora_library
        if use_history and not self.window.is_private and scope in ('all', 'history'):
            if library.history.pages.index.background:
                return True
        return scope in ('all', 'bookmarks') and any(m.index.background for m in library.marks)

    def pages(self, query, scope, *, use_history=True, receive=None):
        library = MainWindow._zen_aurora_library
        store = None
        if use_history and not self.window.is_private:
            store = library.history.ready(drain=receive is None)
        marks = library.marks if scope in ('bookmarks', 'all') else ()
        for source in marks:
            source.sync()
        history = store if scope in ('history', 'all') else None
        text = query.strip()
        if history is None or not text:
            self._refinement = None
        if not text:
            # The overview uses native ordering, never the worker's postings.
            saved = ((m.kind, 0, m.docs[key]) for m in marks for key in reversed(m.order) if key in m.docs)
            pages = self._combine(scope, store, Query(''), saved, _newest(history) if history else ())
        else:
            sources = [m for m in marks if m.docs]
            worker = library.worker
            remote = [(m.kind, m.index, m.order) for m in sources if worker.background(m.index)]
            index = history.pages.index if history else None

            def complete(result):
                query, found, visits = result
                # Resolve small sources on Qt only for the winning edit. Keep
                # native bookmark/quickmark precedence regardless of ownership.
                saved = []
                for m in sources:
                    rows = found.get(m.kind)
                    if rows is None:
                        rows = _saved(query, m.index, m.order)
                    saved.extend((m.kind, rank, doc) for rank, doc in rows)
                if visits is None and index is not None:
                    visits = _history(query, index, history.now)
                pages = self._combine(scope, store, query, saved, visits or ())
                self._refinement = query.refinement
                return pages

            ranked = index if index is not None and worker.background(index) else None
            if remote or ranked is not None:
                lookup = partial(_lookup, text, remote, ranked, history.now if history else 0, self._refinement)

                def inexpensive():
                    return not remote and ranked.inexpensive(text, _HISTORY_ROWS)

                if receive is not None:
                    return worker.search(lookup, lambda result: receive(complete(result)), inexpensive)
                return complete(worker.search(lookup, None, inexpensive))
            pages = complete((Query(text, previous=self._refinement), {}, None))
        if receive is None:
            return pages
        receive(pages)
        return None

    def _combine(self, scope, store, query, saved, visits):
        if scope == 'history':
            return [page for _, page in visits]
        activity = store if query.text else None
        sources = []
        if scope in ('tabs', 'all'):
            sources.append(_tabs(self.window, query, activity))
        if scope in ('bookmarks', 'all'):
            sources.append(_marks(saved, activity))
        if scope == 'all' and store is not None:
            sources.append(visits)

        if query.text:
            ranked, targets = [], {}
            for score, page in chain.from_iterable(sources):
                if scope == 'all' and page.url:
                    # Keep the live tab action, but let an exact bookmark or
                    # history alias improve the same destination's placement.
                    key = _target(page.url)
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
                    key = _target(page.url)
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

    def recent(self, query, engine, *, drain=True):
        if self.window.is_private:
            return []
        engines = runtime_config.val.url.searchengines
        prefix = query.strip().casefold()
        result, seen = [], {prefix}
        for term in chain(_commands(self.window, engine, prefix, engines), _search_urls(engines[engine], drain)):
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
    for _window in tuple(objreg.window_registry.values()):
        _panel = getattr(_window, '_zen_aurora', None)
        if _panel and _panel is not getattr(_window, '_zen_commands', None):
            _panel.dismiss()
        del _panel
    _previous.dispose()
del _previous
MainWindow._zen_aurora_library = None
MainWindow._zen_aurora_catalog = _Catalog
MainWindow._zen_aurora_install = staticmethod(_install)
for _window in tuple(objreg.window_registry.values()):
    _install(_window)
