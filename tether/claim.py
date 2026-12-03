"""Claiming pins: the one way any program (a driver node, tether_node, `tether test`) takes and drives pins.

    pins = claim(pin_map, ['thrusters', 'gun'])     # group and pin names; opened at their safe values
    pins.group('thrusters').effort([0.2, 0.2, 0.2, 0.2])
    pins['gun'].write(True)
    pins.close()                                    # every pin safe, then released

A claimed pin is exclusive on this host: a lock file per board pin (in $TETHER_LOCKS, else
/tmp/tether) records the holder, and the kernel lock goes with the process, so a crash frees it. A second
claim fails at once and names the holder.

A group opens its power pin first (held off, the exclusive resource), then every member at its safe value,
then powers on; it closes power first, then each member safe and released, carrying on past errors so one bad
pin cannot leave another driving.
"""

import fcntl
import os
from pathlib import Path
import sys

from tether import drivers


class Busy(RuntimeError):
    pass


def lock_dir():
    return Path(os.environ.get('TETHER_LOCKS') or '/tmp/tether')


def lock_path(pin):
    safe = ''.join(c if c.isalnum() or c in '-_.' else '_' for c in f'{pin.board.name}.{pin.pin}')
    return lock_dir() / f'{safe}.lock'


def holder(pin):
    """Who holds PIN now ('pid name: command'), or None when it is free."""
    path = lock_path(pin)
    if not path.exists():
        return None
    try:
        with open(path, 'r+') as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return handle.read().strip() or 'another process'
            fcntl.flock(handle, fcntl.LOCK_UN)
    except OSError:
        return None
    return None


class Claimed:
    """One claimed pin: values in its kind's units."""

    def __init__(self, spec):
        self.spec = spec
        self.name = spec.name
        self.kind = spec.kind
        self.params = spec.params
        self.line = None
        self.lock = None
        self.opened = False
        self.value = None
        self.level = None          # the primitive last written (a switch heartbeat flips it)

    @property
    def held(self):
        return self.opened

    def _lock(self):
        path = lock_path(self.spec)
        path.parent.mkdir(parents=True, exist_ok=True)
        handle = open(path, 'a+')
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            handle.seek(0)
            who = handle.read().strip() or 'another process'
            handle.close()
            raise Busy(f'pin {self.name} ({self.spec.at}) is held by {who}; `tether free {self.name}` '
                       'stops that holder') from None
        handle.seek(0)
        handle.truncate()
        handle.write(f'{os.getpid()} {self.name}: {" ".join(sys.argv)[:200]}\n')
        handle.flush()
        self.lock = handle

    def _unlock(self):
        if self.lock is not None:
            try:
                self.lock.seek(0)
                self.lock.truncate()
                fcntl.flock(self.lock, fcntl.LOCK_UN)
            finally:
                self.lock.close()
                self.lock = None

    def open(self):
        self._lock()
        try:
            spec = self.spec
            module = drivers.module(spec.board.driver)
            self.line = module.line(spec.board, spec.pin, self.kind.capability, spec.address, self.name)
            safe = self.kind.safe(self.params)
            primitive = self.kind.primitive(safe, self.params)
            self.line.open(primitive)
        except BaseException:
            self.close(unexport=True)
            raise
        self.value, self.level, self.opened = safe, primitive, True
        return self

    def write(self, value):
        self.put(self.kind.primitive(value, self.params), value)

    def put(self, primitive, value):
        """Write a primitive already checked by kind.primitive (a group checks all before writing any)."""
        self.line.write(primitive)
        self.value, self.level = value, primitive

    def effort(self, effort):
        self.write(self.kind.effort(effort, self.params))

    def safe(self):
        self.write(self.kind.safe(self.params))

    def read(self):
        """The value held now, read back from the line where the driver can."""
        primitive = self.line.read()
        return None if primitive is None else self.kind.value(primitive, self.params)

    def beat(self):
        """A switch heartbeat: while on, flip the physical level (the logical value stays on)."""
        if self.opened and self.value and self.kind.capability == 'gpio':
            self.line.write(not self.level)
            self.level = not self.level

    def close(self, unexport=False):
        """Safe, then released; the lock goes last whatever fails."""
        try:
            if self.line is not None:
                try:
                    if self.opened:
                        self.safe()
                finally:
                    self.line.close(unexport)
        finally:
            self.opened = False
            self.line = None
            self._unlock()


class GroupHandle:
    """Members in their pin map order, and an optional power switch."""

    def __init__(self, group, members, power):
        self.name = group.name
        self.members = members
        self.power = power
        self.opened = False

    @property
    def powered(self):
        """True while the power pin is held and on (False without one)."""
        return bool(self.power is not None and self.power.held and self.power.value)

    def open(self):
        opened = []
        try:
            if self.power is not None:
                self.power.open()                   # held off: a second owner fails before any member moves
            for member in self.members:
                opened.append(member)
                member.open()
            if self.power is not None:
                self.power.write(True)
        except BaseException:
            if self.power is not None:
                try:
                    self.power.close()
                except Exception:
                    pass
            for member in opened:
                try:
                    member.close(unexport=True)
                except Exception:
                    pass
            raise
        self.opened = True
        return self

    def write(self, values):
        """One value per member (kind units); every value is checked before any is written."""
        values = list(values)
        if len(values) != len(self.members):
            raise ValueError(f'group {self.name} has {len(self.members)} pins, got {len(values)} values')
        primitives = [m.kind.primitive(v, m.params) for m, v in zip(self.members, values)]
        for member, primitive, value in zip(self.members, primitives, values):
            member.put(primitive, value)

    def effort(self, efforts):
        efforts = list(efforts)
        if len(efforts) != len(self.members):
            raise ValueError(f'group {self.name} has {len(self.members)} pins, got {len(efforts)} efforts')
        self.write([m.kind.effort(e, m.params) for m, e in zip(self.members, efforts)])

    def safe(self):
        self.write([m.kind.safe(m.params) for m in self.members])

    def read(self):
        return [m.read() for m in self.members]

    def close(self, unexport=False):
        if not self.opened:
            return
        self.opened = False
        first = None
        if self.power is not None:
            try:
                self.power.close()
            except Exception as error:
                first = error
        for member in self.members:
            try:
                member.close(unexport)
            except Exception as error:
                first = first or error
        if first is not None:
            raise first


class Pins:
    """Pins and groups claimed together."""

    def __init__(self, pin_map, names):
        self.map = pin_map
        self.items, self.groups, self.lone = {}, {}, []
        for name in names:
            if name in pin_map.groups:
                group = pin_map.groups[name]
                members = [self._claimed(p) for p in group.pins]
                power = self._claimed(group.power) if group.power else None
                self.groups[name] = GroupHandle(group, members, power)
            elif name in pin_map.pins:       # a group member on its own (`tether test`) is allowed too
                self.lone.append(self._claimed(name))
            else:
                raise KeyError(f'no pin or group {name!r} in {pin_map.file}')

    def _claimed(self, name):
        if name in self.items:
            raise ValueError(f'pin {name} claimed twice')
        self.items[name] = Claimed(self.map.pins[name])
        return self.items[name]

    def __getitem__(self, name):
        return self.items[name]

    def group(self, name):
        return self.groups[name]

    def open(self):
        done = []
        try:
            for part in [*self.groups.values(), *self.lone]:
                part.open()
                done.append(part)
        except BaseException:
            for part in reversed(done):
                try:
                    part.close()
                except Exception:
                    pass
            raise
        return self

    def safe(self):
        for group in self.groups.values():
            group.safe()
        for pin in self.lone:
            pin.safe()

    def values(self):
        """name -> the value last written, for every claimed pin."""
        return {name: pin.value for name, pin in self.items.items() if pin.held}

    def close(self, unexport=False):
        first = None
        for part in [*self.groups.values(), *self.lone]:
            try:
                part.close(unexport)
            except Exception as error:
                first = first or error
        if first is not None:
            raise first


def claim(pin_map, names):
    """Claim and open NAMES (pins and groups) of PIN_MAP; see Pins."""
    return Pins(pin_map, list(names)).open()
