"""Profile-local, bounded projections of qutebrowser's two history tables."""
from bisect import bisect_left, bisect_right, insort
import time

from qutebrowser.config import config
from qutebrowser.misc import sql
from qutebrowser.qt.core import QObject, QTimer, QUrl, pyqtSignal
from qutebrowser.utils import message

from .index import Document, RankedIndex


_WINDOW = 8192
_BATCH = 48
_VISIT_BANDS = (2, 4, 8, 16)
_AGE_BANDS = (3600, 86400, 7 * 86400, 30 * 86400)
ENCODED = QUrl.UrlFormattingOption.RemovePassword | QUrl.ComponentFormattingOption.FullyEncoded


class _Recent:
    """Newest rows first. Native inserts and REPLACE get new SQLite rowids.

    The changed signal carries no URL. Read only rows beyond the previous
    high-water mark. A deletion can free the highest rowid, so lower the
    watermark before the next insert and refill the vacated tail from SQL.
    """
    def __init__(self, db, table, stamp, extra, limit):
        self.db, self.table, self.stamp = db, table, stamp
        self.select = f'SELECT {stamp}, {extra}, rowid, url FROM {table}'
        self.seek = None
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

    def _page(self, size):
        order = 'ORDER BY 1 DESC, rowid DESC LIMIT :size'
        if not self.order:
            return self.db.query(f'{self.select} {order}').run(size=size)
        if self.seek is None:
            # HistoryAtimeIndex and CompletionHistoryAtimeIndex both end
            # in SQLite's implicit rowid. A tuple comparison seeks only by
            # time; split the ranges to seek within even very large ties.
            self.seek = self.db.query(
                f'{self.select} WHERE {self.stamp} = :stamp AND rowid < :seq '
                f'UNION ALL {self.select} WHERE {self.stamp} < :stamp {order}')
        stamp, seq, _ = self.order[-1]
        return self.seek.run(stamp=-stamp, seq=-seq, size=size)

    @staticmethod
    def _rows(query):
        rows = query.query
        value = rows.value
        while rows.next():
            # Timestamp and rowid descending, including multiple visits in a second.
            yield (-value(0), -value(2), value(3)), value(1)
        rows.finish()

    def advance(self):
        if self.high is None:
            self.high = self._maximum()
            self.dirty = False
        budget = _BATCH
        if self.dirty:
            delta = self.db.query(f'{self.select} WHERE rowid > :seq ORDER BY rowid LIMIT :size')
            for row, extra in self._rows(delta.run(seq=self.high, size=budget)):
                self.high = -row[1]
                self.update(row, extra)
                budget -= 1
            self.dirty = not budget
            if self.dirty:
                return
        if self.loading:
            size = min(budget, self.limit - len(self.order))
            end = len(self.order) + size
            if size:
                for row, extra in self._rows(self._page(size)):
                    self.order.append(row)
                    self.add(row, extra)
            self.loading = len(self.order) == end and end < self.limit
            if not self.loading:
                self.seek = None

    def update(self, row, extra):
        # The next seek starts at the current tail, including any deletes
        # or replacements. Leave older inserts in SQLite for that scan.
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
        super().__init__(db, 'CompletionHistory', 'last_atime', 'title', limit)
        # Qt owns the chronological view and keyed scores for live tabs.
        # The worker indexes the same immutable documents, not another copy.
        self.entries = {}
        self.index = RankedIndex()
        self.changed = set()

    def update(self, row, title):
        if row[2] in self.entries:
            if len(self.order) == self.limit:
                self.loading = True
            self.remove_url(row[2])
        super().update(row, title)

    def add(self, row, title):
        key = row[2]
        url = QUrl(key)
        encoded = url.toString(ENCODED)
        doc = Document(key, title or url.host() or key, key if encoded == key else encoded)
        self.entries[key] = (0, row[0], row[1], doc)
        self.changed.add(key)

    def drop(self, row):
        del self.entries[row[2]]
        self.changed.add(row[2])

    def remove_url(self, key):
        old = self.entries.get(key)
        if old is not None:
            self.drop(self.order.pop(bisect_left(self.order, (old[1], old[2], key))))


class _Visits(_Recent):
    def __init__(self, db, limit):
        super().__init__(db, 'History', 'atime', 'redirect', limit)
        self.counts = {}
        self.redirects = set()
        self.changed = set()

    def add(self, row, redirect):
        if redirect:
            self.redirects.add(row[1])
        else:
            count = self.counts[row[2]] = self.counts.get(row[2], 0) + 1
            if count in _VISIT_BANDS:
                self.changed.add(row[2])

    def drop(self, row):
        if row[1] in self.redirects:
            self.redirects.remove(row[1])
        else:
            count = self.counts[row[2]]
            if count in _VISIT_BANDS:
                self.changed.add(row[2])
            if count == 1:
                del self.counts[row[2]]
            else:
                self.counts[row[2]] = count - 1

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
    invalidated = pyqtSignal()

    def __init__(self, store, worker):
        super().__init__()
        self.worker = worker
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
        self.invalidated.emit()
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
            self._flush()
            self.timer.start(0)
            self.invalidated.emit()

    def _step(self):
        # Keep the Qt SQL connection on its owning thread. Release each cursor
        # before returning to the event loop so writes and clears can interleave.
        try:
            for source in (self.pages, self.visits):
                if source.dirty or source.loading:
                    source.advance()
            for url in self.visits.changed:
                # History is fully encoded; CompletionHistory need not be.
                key = url if url in self.pages.entries else QUrl(url).toString()
                if key in self.pages.entries:
                    self.pages.changed.add(key)
            self.visits.changed.clear()
            self._flush()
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
            self.invalidated.emit()
            self.loaded.emit()
            message.error('Could not read history: ' + error.text())

    def prepare(self):
        # Catch up with a just-recorded visit without draining a bulk import
        # on a keypress. Larger deltas finish via the normal loaded signal.
        if self.timer.isActive() and not self.warming:
            self._step()
            self.warming = self.timer.isActive()
        return not self.warming

    def ready(self, *, drain=True):
        # A search racing startup must not silently miss an older exact match.
        while drain and self.timer.isActive():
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
                    self.pages.changed.add(order[i][2])
            self._flush()
        return self

    def _flush(self):
        pages = self.pages
        if not pages.changed:
            return
        updates = {}
        for key in pages.changed:
            entry = pages.entries.get(key)
            if entry is not None:
                _, stamp, seq, doc = entry
                freshness = len(_AGE_BANDS) - bisect_right(_AGE_BANDS, self.now + stamp)
                repeats = bisect_right(_VISIT_BANDS, self.visits.counts.get(doc.url, 0))
                entry = pages.entries[key] = (-freshness - 2 * repeats, stamp, seq, doc)
            updates[key] = entry
        pages.changed.clear()
        self.worker.update(pages.index, updates, len(pages.entries))
