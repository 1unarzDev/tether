"""tether: see, assign and test the robot's named pins (the pin map: $TETHER_MAP's pins.yaml layers).

  tether                         the pin screen (a terminal), else the list
  tether list                    every pin: where, what kind, who holds it, its settings
  tether board [BOARD]           each board's physical pins and what is assigned to them
  tether set NAME BOARD/PIN KIND [KEY=VALUE ...]
                                 assign (or move, or re-kind) a pin; KEY=VALUE are kind settings
  tether unset NAME              remove a pin (and from its group)
  tether test NAME [VALUE] [SECONDS]
                                 hold a pin (or a whole group, powered at its safe values) at VALUE for SECONDS
                                 (default: until Enter), then safe; refuses a pin another program holds
  tether check                   whether every pin is reachable on this machine and who holds it
  tether free [NAME ...]         stop the programs holding these pins (default: all)
  tether access list|install     what the boot-time access service prepares; install it (sudo)

Edits go to the last layer (the robot's own pins.yaml); lower layers are read, never written.
"""

import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time

from tether import claim, drivers, pinmap

HERE = Path(__file__).resolve().parent


def table(rows):
    widths = [max(len(str(row[i])) for row in rows) for i in range(len(rows[0]))]
    return '\n'.join('  '.join(str(cell).ljust(w) for cell, w in zip(row, widths)).rstrip() for row in rows)


def settings(pin):
    """The kind settings that differ from the kind's defaults, as KEY=VALUE."""
    return ' '.join(f'{k}={v}' for k, v in pin.params.items() if pin.kind.defaults.get(k) != v) + \
        (f' timeout={pin.timeout:g}' if pin.timeout else '')


def show_list(pins):
    rows = [('NAME', 'AT', 'LABEL', 'KIND', 'GROUP', 'HOLDER', 'SETTINGS')]
    for name, pin in pins.pins.items():
        group = pins.group_of(name)
        role = '' if group is None else group.name + (' (power)' if group.power == name else '')
        rows.append((name, pin.at, pin.label, pin.kind.name, role, claim.holder(pin) or '-', settings(pin)))
    print(table(rows) if len(rows) > 1 else f'no pins in {pins.file}')


def show_board(pins, only=None):
    assigned = pins.holders()
    for name, board in pins.boards.items():
        if only and name != only:
            continue
        print(f'{name}: {board.type} ({board.driver}{", " + board.header if board.header else ""})  {board.file}')
        if board.open:
            print('  any pin id, any capability')
        rows = [('PIN', 'LABEL', 'CAN', 'ASSIGNED')]
        for pin_id in board.pins:
            rows.append((pin_id, board.pins[pin_id].get('label', ''), ','.join(board.capabilities(pin_id)) or '-',
                         assigned.get(f'{name}/{pin_id}', '')))
        for at, pin_name in assigned.items():
            if at.startswith(name + '/') and at.split('/', 1)[1] not in board.pins:
                rows.append((at.split('/', 1)[1], '', '', pin_name))
        if len(rows) > 1:
            print('  ' + table(rows).replace('\n', '\n  '))


def set_pin(pins, name, at, kind, pairs):
    return pinmap.save(pins, pinmap.configure(pinmap.assign(pins.raw, name, at, kind), name, pairs))


def unset_pin(pins, name):
    return pinmap.save(pins, pinmap.unassign(pins.raw, name))


def test(pins, name, value=None, seconds=None):
    held = claim.claim(pins, [name])
    try:
        if name in pins.groups:
            print(f'{name}: powered, every pin at its safe value')
        else:
            pin = held[name]
            if value is not None:
                pin.write(pinmap.parse(value))
            print(f'{name} ({pin.spec.at}): {pin.value} {pin.kind.units}')
        if seconds is not None:
            time.sleep(float(seconds))
        else:
            input('Enter to release (safe) ')
    except (KeyboardInterrupt, EOFError):
        print()
    finally:
        held.close()
        print(f'{name}: safe and released')


def check(pins):
    bad = 0
    rows = [('NAME', 'AT', 'STATE')]
    for name, pin in pins.pins.items():
        module = drivers.module(pin.board.driver)
        problem = module.check(pin.address, pin.kind.capability) if hasattr(module, 'check') else ''
        who = claim.holder(pin)
        bad += bool(problem)
        rows.append((name, pin.at, problem or (f'held by {who}' if who else 'ok, free')))
    print(table(rows))
    return 1 if bad else 0


def free(pins, names):
    targets = [pins.pins[n] for n in names] if names else list(pins.pins.values())
    pids = {}
    for pin in targets:
        who = claim.holder(pin)
        if who and who.split()[0].isdigit():
            pids.setdefault(int(who.split()[0]), []).append(pin.name)
    if not pids:
        print('nothing holds ' + (', '.join(names) if names else 'any pin'))
        return 0
    for pid, held in pids.items():
        print(f'stopping {pid} (holds {", ".join(held)})')
        _stop(pid)
    left = [pin.name for pin in targets if claim.holder(pin)]
    print('still held: ' + ', '.join(left) if left else 'free')
    return 1 if left else 0


def _stop(pid):
    """SIGINT (the holder closes its pins safe), then SIGTERM, then SIGKILL."""
    for sig, wait in ((signal.SIGINT, 3.0), (signal.SIGTERM, 2.0), (signal.SIGKILL, 1.0)):
        try:
            os.kill(pid, sig)
        except ProcessLookupError:
            return
        except PermissionError:
            raise SystemExit(f'not allowed to stop {pid}; run as its user')
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return
            time.sleep(0.05)


def access_list(pins):
    """One line per linux pin the boot service prepares: `pwm GLOB CHANNEL` or `gpio BANK`."""
    lines = []
    for pin in pins.pins.values():
        if pin.board.driver != 'linux':
            continue
        address = pin.address
        if pin.kind.capability == 'pwm':
            lines.append(f'pwm {address["chip"]} {address.get("channel", 0)}')
        elif pin.kind.capability == 'gpio':
            lines.append(f'gpio {address["bank"]}')
    return sorted(set(lines))


def access_install(pins):
    lines = access_list(pins)
    if not lines:
        raise SystemExit('no linux pins to prepare')
    with tempfile.NamedTemporaryFile('w', suffix='.list', delete=False) as handle:
        handle.write('\n'.join(lines) + '\n')
    host = HERE.parent / 'host'
    steps = [
        ['sudo', 'install', '-D', '-m', '0755', str(host / 'tether-access'), '/usr/local/libexec/tether-access'],
        ['sudo', 'install', '-D', '-m', '0644', handle.name, '/usr/local/share/tether/access.list'],
        ['sudo', 'install', '-m', '0644', str(host / 'tether-access.service'),
         '/etc/systemd/system/tether-access.service'],
        ['sudo', 'systemctl', 'daemon-reload'],
        ['sudo', 'systemctl', 'enable', 'tether-access.service'],
        ['sudo', 'systemctl', 'restart', 'tether-access.service'],
    ]
    try:
        for step in steps:
            subprocess.run(step, check=True)
    finally:
        os.unlink(handle.name)
    print('tether-access.service prepares:\n  ' + '\n  '.join(lines))


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] in (['-h'], ['--help'], ['help']):
        print(__doc__.strip())
        return 0
    try:
        pins = pinmap.load()
        verb, args = (argv[0], argv[1:]) if argv else ('screen', [])
        if verb == 'screen':
            if sys.stdin.isatty() and sys.stdout.isatty():
                from tether import screen
                return screen.run(pins)
            verb = 'list'
        if verb == 'list':
            show_list(pins)
        elif verb == 'board':
            show_board(pins, args[0] if args else None)
        elif verb == 'set' and len(args) >= 3:
            show_list(set_pin(pins, args[0], args[1], args[2], args[3:]))
        elif verb == 'unset' and len(args) == 1:
            show_list(unset_pin(pins, args[0]))
        elif verb == 'test' and 1 <= len(args) <= 3:
            test(pins, *args)
        elif verb == 'check':
            return check(pins)
        elif verb == 'free':
            return free(pins, args)
        elif verb == 'access' and args == ['list']:
            print('\n'.join(access_list(pins)))
        elif verb == 'access' and args == ['install']:
            access_install(pins)
        else:
            print(__doc__.strip(), file=sys.stderr)
            return 2
    except (pinmap.Error, claim.Busy, KeyError, ValueError) as error:
        print(f'tether: {error}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
