"""Profile-local, bounded projections of qutebrowser's two history tables."""
from bisect import bisect_left, bisect_right, insort
from collections import Counter
from heapq import nsmallest
from itertools import islice
import time

from qutebrowser.config import config
from qutebrowser.misc import sql
from qutebrowser.qt.core import QObject, QTimer, QUrl, pyqtSignal
from qutebrowser.utils import message

from .index import Index


_WINDOW = 8192
_BATCH = 64
_AGE_BANDS = (3600, 86400, 7 * 86400, 30 * 86400)
ENCODED = QUrl.UrlFormattingOption.RemovePassword | QUrl.ComponentFormattingOption.FullyEncoded


class _Recent:
    """Newest rows first. Native inserts and REPLACE get new SQLite rowids.

    The changed signal carries no URL. Read only rows beyond the previous
    high-water mark. A deletion can free the highest rowid, so lower the
    watermark before the next insert and refill the vacated tail from SQL.
    """
    def __init__(self, db, table, columns, limit):
        self.db, self.table, self.columns = db, table, columns
        self.limit = limit
        self.order = []
        self.high = None
        self.dirty = False
        self.loading = bool(limit)

    def _maximum(self):
        return self.db.query(f'SELECT COALESCE(max(rowid), 0) FROM {self.table}').run().value()

    def deleted(self):
        if self.high is not None:
            self.high = min(self.high, self._maximum())
        if len(self.order) < self.limit:
            self.loading = True

    def _rows(self, clause, **values):
        query = self.db.query(f'SELECT {self.columns}, rowid, url FROM {self.table} {clause}').run(**values)
        rows = query.query
        value = rows.value
        while rows.next():
            # Timestamp and rowid descending, including multiple visits in a second.
            yield (-value(0), -value(2), value(3)), value(1)

    def advance(self):
        if self.high is None:
            self.high = self._maximum()
            self.dirty = False
        if self.dirty:
            count = 0
            for row, extra in self._rows('WHERE rowid > :seq ORDER BY rowid LIMIT :size',
                                         seq=self.high, size=_BATCH):
                self.high = -row[1]
                self.update(row, extra)
                count += 1
            self.dirty = count == _BATCH
            if self.dirty:
                return
        if self.loading:
            size = min(_BATCH, self.limit - len(self.order))
            end = len(self.order) + size
            for row, extra in self._rows('ORDER BY 1 DESC, rowid DESC LIMIT :size OFFSET :offset',
                                         size=size, offset=len(self.order)):
                self.order.append(row)
                self.add(row, extra)
            self.loading = len(self.order) == end and end < self.limit

    def update(self, row, extra):
        # While warming, the unread suffix is still in SQLite. Don't insert
        # an older row into the middle of that suffix or skip it via OFFSET.
        bounded = self.loading or len(self.order) == self.limit
        tail = self.order[-1] if self.order else None
        if bounded and (tail is None or row > tail):
            self.loading = len(self.order) < self.limit
            return
        insort(self.order, row)
        self.add(row, extra)
        if len(self.order) > self.limit:
            self.drop(self.order.pop())


class _Completions(_Recent):
    def __init__(self, db, limit):
        super().__init__(db, 'CompletionHistory', 'last_atime, title', limit)
        self.positions = {}
        self.index = Index()
        self.priority = {}
        self.by_score = []
        self.changed = set()

    def update(self, row, title):
        if row[2] in self.positions:
            if len(self.order) == self.limit:
                self.loading = True
            self.remove_url(row[2])
        super().update(row, title)

    def add(self, row, title):
        key = row[2]
        self.positions[key] = row
        url = QUrl(key)
        self.index.put(key, title or url.host() or key, url.toString(ENCODED))
        self.changed.add(key)

    def drop(self, row):
        del self.positions[row[2]]
        self._unrank(self.index.docs[row[2]])
        self.index.remove(row[2])

    def remove_url(self, key):
        old = self.positions.get(key)
        if old is not None:
            self.drop(self.order.pop(bisect_left(self.order, old)))

    def _unrank(self, doc):
        old = self.priority.pop(doc, None)
        if old is not None:
            self.by_score.pop(bisect_left(self.by_score, old))

    def rank(self, doc, weight, stamp, seq):
        self._unrank(doc)
        # The native rowid is unique: comparison never reaches the document.
        entry = self.priority[doc] = (weight, stamp, seq, doc)
        insort(self.by_score, entry)

    def best(self, group, count):
        if len(group) > count and len(group) * 4 >= len(self.by_score):
            # For broad matches read the leaders instead of scoring thousands.
            return islice((row for row in self.by_score if row[3] in group), count)
        return nsmallest(count, map(self.priority.__getitem__, group))


class _Visits(_Recent):
    def __init__(self, db, limit):
        super().__init__(db, 'History', 'atime, redirect', limit)
        self.counts = Counter()
        self.redirects = set()
        self.changed = set()

    def add(self, row, redirect):
        if redirect:
            self.redirects.add(row[1])
        else:
            self.counts[row[2]] += 1
            if self.counts[row[2]] > 1:
                self.changed.add(row[2])

    def drop(self, row):
        if row[1] in self.redirects:
            self.redirects.remove(row[1])
        else:
            self.counts[row[2]] -= 1
            if not self.counts[row[2]]:
                del self.counts[row[2]]
            else:
                self.changed.add(row[2])

    def remove_url(self, url):
        kept = []
        for row in self.order:
            if row[2] == url:
                self.drop(row)
            else:
                kept.append(row)
        self.order = kept


class History(QObject):
    """One per regular profile, not per window or palette. No private inputs."""
    loaded = pyqtSignal()

    def __init__(self, store):
        super().__init__()
        self.db = store.database
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._step)
        self.connections = [store.changed.connect(self._visited),
                            store.completion.changed.connect(self._completed),
                            store.url_cleared.connect(self._removed),
                            store.history_cleared.connect(self._reset),
                            config.instance.changed.connect(self._setting)]
        self._reset()

    def dispose(self):
        self.timer.stop()
        for connection in self.connections:
            QObject.disconnect(connection)
        self.deleteLater()

    def _setting(self, name):
        if name == 'completion.web_history.max_items':
            self._reset()

    def _reset(self):
        self.timer.stop()
        size = config.val.completion.web_history.max_items
        self.limit = _WINDOW if size < 0 else min(size, _WINDOW)
        self.pages = _Completions(self.db, self.limit)
        self.visits = _Visits(self.db, self.limit)
        self.now = int(time.time())
        self.warming = bool(self.limit)
        if self.limit:
            self.timer.start(0)
        else:
            self.loaded.emit()

    def _visited(self):
        if self.limit:
            self.visits.dirty = True
            self.timer.start(0)

    def _completed(self):
        if self.limit:
            self.pages.dirty = True
            self.timer.start(0)

    def _removed(self, url):
        if self.limit:
            self.pages.remove_url(url.toString(QUrl.UrlFormattingOption.RemovePassword))
            self.visits.remove_url(url.toString(ENCODED))
            self.pages.deleted()
            self.visits.deleted()

    def _step(self):
        # Keep the Qt SQL connection on its owning thread. Release each cursor
        # before returning to the event loop so writes and clears can interleave.
        try:
            for source in (self.pages, self.visits):
                if source.dirty or source.loading:
                    source.advance()
            for url in self.visits.changed:
                self.pages.changed.add(QUrl(url).toString())
            self.visits.changed.clear()
            for key in self.pages.changed:
                self._rank(key)
            self.pages.changed.clear()
            if not (self.pages.loading or self.visits.loading or self.pages.dirty or self.visits.dirty):
                self.timer.stop()
                if self.warming:
                    self.warming = False
                    self.loaded.emit()
        except sql.KnownError as error:
            self.timer.stop()
            self.pages = _Completions(self.db, self.limit)
            self.visits = _Visits(self.db, self.limit)
            self.warming = False
            self.loaded.emit()
            message.error('Could not read history: ' + error.text())

    def ready(self):
        # A search racing startup must not silently miss an older exact match.
        while self.timer.isActive():
            self._step()
        now = int(time.time())
        if self.now != now:
            # The list is newest-first. Only URLs crossing one of the four
            # freshness thresholds can change score as the clock advances.
            before, after = sorted((self.now, now))
            self.now = now
            order = self.pages.order
            for age in _AGE_BANDS:
                start = bisect_left(order, (age - after,))
                stop = bisect_left(order, (age - before,))
                for i in range(start, stop):
                    self._rank(order[i][2])
        return self

    def _rank(self, key):
        # Only CompletionHistory makes a URL visible, never a raw visit.
        doc = self.pages.index.docs.get(key)
        if doc is None:
            return
        stamp, seq, _ = self.pages.positions[key]
        freshness = len(_AGE_BANDS) - bisect_right(_AGE_BANDS, self.now + stamp)
        repeats = max(1, self.visits.counts[doc.url]).bit_length() - 1
        self.pages.rank(doc, -freshness - 2 * min(4, repeats), stamp, seq)
