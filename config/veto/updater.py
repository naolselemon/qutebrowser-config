"""One user-initiated operation: optional Qt download, worker build/commit, UI publication."""
from functools import partial

from qutebrowser.qt.core import QObject, QThreadPool, Qt, pyqtSignal, pyqtSlot

from .download import fetch


class Update(QObject):
    ready = pyqtSignal(object, object)

    def __init__(self, action, repository, finish):
        super().__init__()
        self.action = action
        self.repository = repository
        self.finish = finish
        self.transfer = None
        self.ready.connect(self.completed, Qt.ConnectionType.QueuedConnection)

    def start(self):
        expected = self.repository.store.head()
        if self.action == 'update':
            configured = self.repository.configured()
            if not configured and expected is None:
                raise ValueError('No subscription sources configured.')

            def downloaded(payload, error):
                self.transfer = None
                if error is not None:
                    self.completed(None, error)
                else:
                    self.submit(partial(self.repository.update, configured, payload, expected))

            self.transfer = fetch(configured, downloaded)
        else:
            if expected is None:
                raise ValueError('No installed subscription snapshot.')
            operation = self.repository.reload if self.action == 'reload' else self.repository.rollback
            self.submit(partial(operation, expected))

    def submit(self, build):
        def work():
            try:
                installation = build()
            except (OSError, ValueError) as exc:
                self.ready.emit(None, str(exc))
            else:
                self.ready.emit(installation, None)

        QThreadPool.globalInstance().start(work)

    @pyqtSlot(object, object)
    def completed(self, installation, error):
        self.finish(self.action, installation, error)
        self.deleteLater()
