"""Virtual: lines held in memory, for simulators and tests. Every pin id and capability exists.

What a virtual pin holds reaches /pins/state like a real one, so a simulator sees exactly what hardware
would. ``LINES`` lets a test see every open line.
"""

LINES = {}


def line(board, pin, capability, address, name):
    return VirtualLine(f'{board.name}/{pin}')


def check(address, capability):
    return ''


class VirtualLine:
    def __init__(self, key):
        self.key = key
        self.value = None
        self.writes = []

    def open(self, primitive):
        if self.key in LINES:
            raise RuntimeError(f'virtual {self.key} is already open')
        LINES[self.key] = self
        self.write(primitive)
        return self

    def write(self, primitive):
        self.value = primitive
        self.writes.append(primitive)

    def read(self):
        return self.value

    def close(self, unexport=False):
        LINES.pop(self.key, None)
