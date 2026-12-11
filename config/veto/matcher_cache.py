"""Optional, bounded cache. Only the SQLite source store decides what policy exists."""
from hashlib import sha256
import os
from pathlib import Path
from stat import S_ISREG
from struct import Struct
from tempfile import NamedTemporaryFile

from . import matcher_codec


# The codec's data-only payload follows the identity and checksum.
_IDENTITY = Struct('>8sIIQ32s')  # magic, storage schema, compiler format, generation, source digest
_SCHEMA = 1
_CHECKSUM_BYTES = sha256().digest_size


def _identity(version, digest):
    return _IDENTITY.pack(b'VETOIDX\0', _SCHEMA, matcher_codec.FORMAT, version, digest)


def _checksum(identity, payload):
    checksum = sha256(identity)
    checksum.update(payload)
    return checksum.digest()


def _open_cache(path, flags):
    # Don't follow a replacement symlink or block opening a FIFO in a damaged profile.
    return os.open(path, flags | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0))


class MatcherCache:
    def __init__(self, directory: Path):
        self.directory = directory

    def path(self, version):
        return self.directory / f'matchers-{version % 2}.cache'

    def read(self, version, digest, labels):
        identity = _identity(version, digest)
        try:
            with open(self.path(version), 'rb', opener=_open_cache) as stream:
                stat = os.fstat(stream.fileno())
                size = stat.st_size - _IDENTITY.size - _CHECKSUM_BYTES
                if (not S_ISREG(stat.st_mode) or not 0 < size <= matcher_codec.MAX_BYTES
                        or stream.read(_IDENTITY.size) != identity):
                    return None
                checksum = stream.read(_CHECKSUM_BYTES)
                payload = stream.read(size)
                if len(payload) != size or stream.read(1) or _checksum(identity, payload) != checksum:
                    return None
            return matcher_codec.decode(payload, labels)
        except (OSError, ValueError):  # Missing, unreadable or incompatible; compile the verified text.
            return None

    def write(self, version, digest, rules):
        # Writers never touch the canonical database. An out-of-order repair can at worst
        # evict a newer cache entry: readers require the complete identity, not just its slot.
        temporary = None
        try:
            with NamedTemporaryFile(dir=self.directory, prefix='.matchers-', delete=False) as stream:
                temporary = Path(stream.name)
                payload = matcher_codec.encode(rules)
                if not 0 < len(payload) <= matcher_codec.MAX_BYTES:
                    return
                identity = _identity(version, digest)
                stream.write(identity)
                stream.write(_checksum(identity, payload))
                stream.write(payload)
            os.replace(temporary, self.path(version))
            temporary = None
        except (OSError, ValueError):  # Read-only, full or too large to cache; policy is already valid.
            pass
        finally:
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass
