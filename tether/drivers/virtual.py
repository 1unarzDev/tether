"""Virtual: lines with no hardware, for simulators and tests. Every pin id and capability exists.

What a virtual pin holds reaches /pins/state like a real one, so a simulator sees exactly what hardware
would. ``LINES`` lets a test see every open line in this process.

A virtual board is one per host, like a real one: every value written is also kept in the host's store
(``$TETHER_LOCKS/virtual/<board>/<pin>.json``, beside the claim locks), so a simulator reads what any
program on this host put on a pin, e.g. ``tether test thrusters 1600`` with the drive node stopped. Claims
are unchanged: the store only records values, it never lets two programs hold one pin.
"""

import json
import os

LINES = {}


def store_dir():
    from tether.claim import lock_dir
    return lock_dir() / 'virtual'


def line(board, pin, capability, address, name):
    return VirtualLine(f'{board.name}/{pin}', name)


def check(address, capability):
    return ''


def _plain(primitive):
    return list(primitive) if isinstance(primitive, tuple) else primitive


def peek(key):
    """The store's record for BOARD/PIN on this host: {value, held, name, pid}, else None (never written)."""
    path = store_dir() / f'{key}.json'
    try:
        record = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    value = record.get('value')
    record['value'] = tuple(value) if isinstance(value, list) else value
    return record


class VirtualLine:
    def __init__(self, key, name=None):
        self.key = key
        self.name = name
        self.value = None
        self.writes = []

    def open(self, primitive):
        if self.key in LINES:
            raise RuntimeError(f'virtual {self.key} is already open')
        LINES[self.key] = self
        self.held = True
        self.write(primitive)
        return self

    def write(self, primitive):
        self.value = primitive
        self.writes.append(primitive)
        self._store()

    def read(self):
        return self.value

    def close(self, unexport=False):
        LINES.pop(self.key, None)
        self.held = False
        self._store()

    def _store(self):
        """Record the value for other programs on this host; a store that cannot be written is not an error."""
        path = store_dir() / f'{self.key}.json'
        record = {'value': _plain(self.value), 'held': getattr(self, 'held', False), 'name': self.name,
                  'pid': os.getpid()}
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(f'.{path.name}.{os.getpid()}')
            tmp.write_text(json.dumps(record), encoding='utf-8')
            os.replace(tmp, path)
        except OSError:
            pass

