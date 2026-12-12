"""One ordered stream of index writes and cancellable searches per library."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event

from qutebrowser.qt.core import QObject, Qt, pyqtSignal, pyqtSlot


class Worker(QObject):
    """Only the Qt thread touches the queue or the palette callbacks."""
    _finished = pyqtSignal(object)

    def __init__(self):
        super().__init__()
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='aurora')
        self._finished.connect(self._deliver, Qt.ConnectionType.QueuedConnection)
        self._waiting = {}
        self._active = None
        self._last_write = None

    def background(self, index):
        # Reclaim a shrunken index only after its last queued reader/writer.
        if (index.background and self._active is None and not self._waiting
                and self._writes_done() and len(index.docs) < 256):
            index.background = False
        return index.background

    def update(self, index, changes, size):
        if size < 256 and len(changes) < 256 and not self.background(index):
            index.apply(changes)
            return
        index.background = True
        self._last_write = self._pool.submit(index.apply, changes)
        self._last_write.add_done_callback(_check_write)

    def barrier(self):
        """Wait for preceding writes when measuring the completed index."""
        if self._last_write is not None:
            self._last_write.result()

    def _writes_done(self):
        return self._last_write is None or self._last_write.done()

    def search(self, lookup, receive, inexpensive):
        # Qt is the only producer of writes. An idle write queue makes
        # inexpensive read-only lookups safe even during another search.
        if self._writes_done() and inexpensive():
            result = lookup(None)
            if receive is None:
                return result
            receive(result)
            return None
        if receive is None:  # Explicit synchronous catalog API, not keystrokes.
            return self._pool.submit(lookup, None).result()
        token = Event()
        self._waiting[token] = lookup, receive
        if self._active is None:
            self._dispatch()
        return token

    def _dispatch(self):
        token = self._active = next(iter(self._waiting))
        lookup, _ = self._waiting[token]
        self._pool.submit(lookup, token).add_done_callback(self._finished.emit)

    def cancel(self, token):
        token.set()
        self._waiting.pop(token, None)

    @pyqtSlot(object)
    def _deliver(self, future):
        request = self._waiting.pop(self._active, None)
        self._active = None
        if request is not None:
            _, receive = request
            receive(future.result())
        if self._waiting and self._active is None:
            self._dispatch()

    def close(self):
        for token in self._waiting:
            token.set()
        self._waiting.clear()
        self._pool.shutdown(wait=False, cancel_futures=True)


def _check_write(future):
    # Surface indexing exceptions through concurrent.futures' callback logger.
    if not future.cancelled():
        future.result()
