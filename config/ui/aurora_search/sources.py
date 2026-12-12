"""Shared saved pages and window-owned tab indexes for the Aurora catalog."""
from qutebrowser.browser import history
from qutebrowser.misc import objects
from qutebrowser.qt.core import QObject, QTimer, QUrl
from qutebrowser.utils import objreg

from .history import ENCODED, History
from .index import Document, Index
from .worker import Worker


class _Marks:
    def __init__(self, kind, worker):
        self.worker = worker
        self.kind = kind
        self.manager = objreg.get(kind + '-manager')
        self.index = Index()
        self.docs = {}
        self.values = {}
        self.dirty = True
        self.connection = self.manager.changed.connect(self._changed)

    def _changed(self):
        self.dirty = True

    def sync(self):
        if not self.dirty:
            return
        # Native signals don't name the mark. Coalesce changes, diff the keys
        # once, and update postings only for changed names or destinations.
        marks = self.manager.marks
        changes = {}
        for key in self.values.keys() - marks.keys():
            if self.docs.pop(key, None) is not None:
                changes[key] = None
        for key, value in marks.items():
            if self.values.get(key) == value:
                continue
            address, title = (key, value) if self.kind == 'bookmark' else (value, key)
            url = QUrl.fromUserInput(address)
            if url.isValid():
                changes[key] = self.docs[key] = Document(key, title or url.host() or address, url.toString(ENCODED))
            elif self.docs.pop(key, None) is not None:
                changes[key] = None
        if changes:
            self.worker.update(self.index, changes, len(self.docs))
        self.values = dict(marks)
        self.order = {key: i for i, key in enumerate(marks)}
        self.dirty = False


class Library:
    def __init__(self):
        self.worker = Worker()
        self.shutdown = objects.qapp.aboutToQuit.connect(self.worker.close)
        self.marks = [_Marks('bookmark', self.worker), _Marks('quickmark', self.worker)]
        self.history = None
        self.timer = QTimer()
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self._prime)
        self.timer.start(0)

    def _prime(self):
        for marks in self.marks:
            marks.sync()

    def install(self, window):
        if not window.is_private and self.history is None:
            self.history = History(history.web_history, self.worker)
        old = getattr(window, '_zen_aurora_tabs', None)
        if old is not None:
            old.dispose()
        window._zen_aurora_tabs = _Tabs(window)

    def dispose(self):
        self.timer.stop()
        QObject.disconnect(self.shutdown)
        self.worker.close()
        for marks in self.marks:
            QObject.disconnect(marks.connection)
        if self.history is not None:
            self.history.dispose()


class _Tabs(QObject):
    """A tab never enters shared history. Private indexes die with the window."""
    def __init__(self, window):
        super().__init__(window)
        self.window = window
        browser = window.tabbed_browser
        self.tabs = browser.widget
        self.index = Index()
        self.connections = (browser.new_tab.connect(self._watch), browser.shutting_down.connect(self.dispose))
        self.watched = {}
        for tab in browser.widgets():
            self._watch(tab)

    def _watch(self, tab, _index=None):
        if tab.pending_removal:
            return
        self.watched[tab] = (tab.url_changed.connect(self._changed),
                             tab.title_changed.connect(self._changed),
                             tab.load_finished.connect(self._changed),
                             tab.shutting_down.connect(self._closing))
        self._update(tab)

    def _changed(self):
        self._update(self.sender())

    def _update(self, tab):
        pos = self.tabs.indexOf(tab)
        if pos < 0 or tab.pending_removal:
            return
        url = self.window._zen_tab_restore_url(tab) or tab.url()
        title = self.tabs.page_title(pos) or url.fileName() or url.host() or 'Untitled tab'
        self.index.put(tab, title, url.toString(ENCODED))

    def _closing(self):
        tab = self.sender()
        for connection in self.watched.pop(tab):
            QObject.disconnect(connection)
        if tab in self.index.docs:
            self.index.remove(tab)

    def matches(self, query):
        # Resolve order and icon at selection time, never cache a tab index.
        rows = ((self.tabs.indexOf(doc.key), rank, doc) for rank, doc in self.index.matches(query)
                if not doc.key.pending_removal)
        return sorted(row for row in rows if row[0] >= 0)

    def dispose(self):
        for connection in self.connections:
            QObject.disconnect(connection)
        for connections in self.watched.values():
            for connection in connections:
                QObject.disconnect(connection)
        self.watched.clear()
        self.window._zen_aurora_tabs = None
        self.deleteLater()
