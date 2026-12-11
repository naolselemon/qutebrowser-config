"""Store only the two most recent complete rule sets in the active profile."""
from contextlib import closing, contextmanager
from hashlib import sha256
from pathlib import Path
import sqlite3


_APPLICATION_ID = 0x5645544F  # VETO
_VERSION = 1
_MAX_SOURCES = 9  # veto.txt and up to eight subscriptions
_MAX_BYTES = 64 * 1024 * 1024  # Combined UTF-8 source texts
_MAX_LABEL = 128
_MAX_ID = (1 << 63) - 1


def _schema(db, create):
    app, = db.execute('PRAGMA application_id').fetchone()
    version, = db.execute('PRAGMA user_version').fetchone()
    if (app, version) == (_APPLICATION_ID, _VERSION):
        if not db.execute('SELECT 1 FROM snapshots LIMIT 1').fetchone():
            raise ValueError('Veto snapshot database lost its generations')
        return True
    if app or version or db.execute('SELECT 1 FROM sqlite_schema LIMIT 1').fetchone():
        raise ValueError('Incompatible Veto snapshot database')
    if not create:  # Includes a crash before the first transaction committed.
        return False
    db.execute('CREATE TABLE snapshots (slot INTEGER PRIMARY KEY CHECK(slot IN (0,1)), '
               'generation INTEGER NOT NULL UNIQUE, digest BLOB NOT NULL)')
    db.execute('CREATE TABLE sources (slot INTEGER NOT NULL, position INTEGER NOT NULL, '
               'label BLOB NOT NULL, body BLOB NOT NULL, PRIMARY KEY(slot, position)) WITHOUT ROWID')
    db.execute(f'PRAGMA application_id={_APPLICATION_ID}')
    db.execute(f'PRAGMA user_version={_VERSION}')
    return True


def _slots(db):
    """Return (generation, slot) pairs, newest first. Never read rule bodies here."""
    if db is None:
        return []
    slots = db.execute('SELECT generation, slot FROM snapshots LIMIT 3').fetchall()
    if (len(slots) > 2 or any(type(g) is not int or g <= 0 or s not in (0, 1) for g, s in slots)
            or (len(slots) == 2 and (slots[0][0] == slots[1][0] or slots[0][1] == slots[1][1]))):
        raise ValueError('Invalid Veto snapshot generations')
    return sorted(slots, reverse=True)


def _check_expected(slots, expected):
    if (slots[0][0] if slots else None) != expected:
        raise ValueError('Active Veto snapshot changed; retry with the current generation')


def _next_id(slots):
    if not slots:
        return 1
    if slots[0][0] == _MAX_ID:
        raise ValueError('Veto snapshot generation limit reached')
    return slots[0][0] + 1


def _check_label(label, seen):
    if (not label or len(label) > _MAX_LABEL or (not seen and label != b'veto.txt')
            or label.lower() in seen):
        raise ValueError('Invalid or duplicate Veto snapshot source label')
    seen.add(label.lower())


def _hash_source(h, label, body):
    # Length prefixes cover both source boundaries and ordering, including empty sources.
    for part in (label, body):
        h.update(len(part).to_bytes(8, 'big'))
        h.update(part)


def _encode(payload):
    if not 1 <= len(payload) <= _MAX_SOURCES:
        raise ValueError('Invalid Veto snapshot source count')
    rows, seen, digest, size = [], set(), sha256(), 0
    for label, text in payload:
        if not isinstance(label, str) or not isinstance(text, str):
            raise ValueError('Veto snapshot sources must be text')
        if len(label) > _MAX_LABEL or size + len(text) > _MAX_BYTES:
            raise ValueError('Veto snapshot exceeds size limit')
        label = label.encode('utf-8')
        _check_label(label, seen)
        body = text.encode('utf-8')
        size += len(body)
        if size > _MAX_BYTES:
            raise ValueError('Veto snapshot exceeds size limit')
        _hash_source(digest, label, body)
        rows.append((label, body))
    return rows, digest.digest()


def _load(db, slot, *, collect):
    expected, = db.execute("SELECT CASE WHEN typeof(digest)='blob' AND length(digest)=32 "
                           'THEN digest END FROM snapshots WHERE slot=?', (slot,)).fetchone()
    cursor = db.execute('SELECT position, label, body FROM sources WHERE slot=? ORDER BY position '
                        'LIMIT ?', (slot, _MAX_SOURCES + 1))
    payload, seen, digest, size = [], set(), sha256(), 0
    for i, (pos, label, body) in enumerate(cursor):
        if (i >= _MAX_SOURCES or pos != i or not isinstance(label, bytes)
                or not isinstance(body, bytes)):
            raise ValueError('Invalid Veto snapshot source record')
        _check_label(label, seen)
        size += len(body)
        if size > _MAX_BYTES:
            raise ValueError('Veto snapshot exceeds size limit')
        _hash_source(digest, label, body)
        if collect:
            payload.append((label.decode('utf-8'), body.decode('utf-8')))
    if not seen or expected != digest.digest():
        raise ValueError('Veto snapshot integrity check failed')
    return tuple(payload), expected


class SnapshotStore:
    def __init__(self, path: Path):
        self.path = path

    @contextmanager
    def _transaction(self, *, write=False, create=False):
        if create:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        else:
            try:
                self.path.stat()
            except FileNotFoundError:
                yield None
                return
        # mode=rw can't create a missing file, but permits SQLite hot-journal recovery.
        uri = self.path.absolute().as_uri() + ('?mode=rwc' if create else '?mode=rw')
        try:
            with closing(sqlite3.connect(uri, uri=True, isolation_level=None)) as db, db:
                # Enforce the bound inside SQLite, before it hands even one corrupt row to Python.
                db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, _MAX_BYTES + _MAX_LABEL + 256)
                db.execute('PRAGMA trusted_schema=OFF')
                if write:
                    db.execute('PRAGMA synchronous=FULL')
                    db.execute('PRAGMA secure_delete=ON')
                db.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
                yield db if _schema(db, create) else None
        except sqlite3.Error as error:
            raise OSError(f'Veto snapshot database: {error}') from error

    def head(self) -> int | None:
        with self._transaction() as db:
            slots = _slots(db)
            return slots[0][0] if slots else None

    def read(self, previous=False) -> tuple[int, tuple[tuple[str, str], ...]] | None:
        record = self.read_with_digest(previous=previous)
        return record[:2] if record is not None else None

    def read_with_digest(self, previous=False):
        """Read and verify every source before returning its generation and digest together."""
        with self._transaction() as db:
            slots = _slots(db)
            index = 1 if previous else 0
            if len(slots) <= index:
                return None
            generation, slot = slots[index]
            payload, digest = _load(db, slot, collect=True)
            return generation, payload, digest

    def save(self, payload: tuple[tuple[str, str], ...], expected: int | None) -> int:
        generation, _ = self.save_with_digest(payload, expected)
        return generation

    def save_with_digest(self, payload, expected):
        """Return the identity of the exact source set this transaction committed."""
        rows, digest = _encode(payload)
        with self._transaction(write=True, create=expected is None) as db:
            slots = _slots(db)
            _check_expected(slots, expected)
            if slots:
                current, active = slots[0]
                # A corrupted active payload must not silently replace a good rollback slot.
                _, active_digest = _load(db, active, collect=False)
                if digest == active_digest:
                    return current, digest
                slot = 1 - active
            else:
                slot = 0
            generation = _next_id(slots)
            db.execute('DELETE FROM sources WHERE slot=?', (slot,))
            db.execute('INSERT OR REPLACE INTO snapshots VALUES (?,?,?)', (slot, generation, digest))
            db.executemany('INSERT INTO sources VALUES (?,?,?,?)',
                           ((slot, i, label, body) for i, (label, body) in enumerate(rows)))
            return generation, digest

    def rollback(self, expected: int) -> int:
        with self._transaction(write=True) as db:
            slots = _slots(db)
            _check_expected(slots, expected)
            if len(slots) < 2:
                raise ValueError('No previous Veto snapshot to restore')
            generation, slot = _next_id(slots), slots[1][1]
            # The caller compiled the previous payload. The CAS above pins both slots.
            db.execute('UPDATE snapshots SET generation=? WHERE slot=?', (generation, slot))
            return generation
