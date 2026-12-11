"""One pending decision and one armed retry per originating WebEngine page."""
from hashlib import sha256

from qutebrowser.qt.core import QTimer, Qt, QUrl


_PENDING = '_veto_last_denial'
_ARMED = '_veto_retry'
LIFETIME_MS = 30_000


def _origin(url):
    return (url.scheme(), url.host(QUrl.ComponentFormattingOption.FullyEncoded), url.port())


def _key(url):
    # A retry need not retain a payment token, query string, or replayable URL.
    return sha256(url.toEncoded(QUrl.UrlFormattingOption.RemoveFragment)).digest()


class _Ticket(QTimer):
    def __init__(self, page, attr, origin, target, kind, generation):
        super().__init__(page)
        old = getattr(page, attr, None)
        if old is not None:
            old.clear()
        self.attr = attr
        setattr(page, attr, self)
        self.origin, self.target, self.kind, self.generation = origin, target, kind, generation
        self.setSingleShot(True)
        self.setTimerType(Qt.TimerType.PreciseTimer)
        self.timeout.connect(self.clear)
        page.loadFinished.connect(self.finished)
        self.start(LIFETIME_MS)

    def finished(self, ok):
        if ok:
            self.clear()

    def clear(self):
        self.stop()
        page = self.parent()
        page.loadFinished.disconnect(self.finished)
        delattr(page, self.attr)
        self.deleteLater()


def _live(page, attr, generation):
    ticket = getattr(page, attr, None)
    if ticket is not None and ticket.generation is generation and ticket.remainingTime() > 0:
        return ticket
    return None


def remember(page, source, url, kind, generation):
    _Ticket(page, _PENDING, _origin(source), _key(url), kind, generation)


def arm(page, source, url, kind, generation):
    _Ticket(page, _ARMED, _origin(source), _key(url), kind, generation)


def arm_last(page, source, generation):
    ticket = _live(page, _PENDING, generation)
    if ticket is None or ticket.origin != _origin(source):
        return None
    _Ticket(page, _ARMED, ticket.origin, ticket.target, ticket.kind, generation)
    ticket.clear()
    return ticket.kind


def permits(page, source, url, kind, generation, *, consume):
    ticket = _live(page, _ARMED, generation)
    if (ticket is None or ticket.kind != kind or ticket.origin != _origin(source)
            or ticket.target != _key(url)):
        return False
    if consume:
        ticket.clear()
        # The same denied attempt cannot be re-armed later with a bare command.
        pending = _live(page, _PENDING, generation)
        if (pending is not None and pending.kind == kind and pending.origin == ticket.origin
                and pending.target == ticket.target):
            pending.clear()
    return True
