"""tether: see, assign and test the robot's named pins (the pin map: $TETHER_MAP's pins.yaml layers, else
./pins.yaml).

  tether                         the pin screen on a terminal (else the diagram)
  tether show                    every board drawn as its headers sit, with the names wired to each pin
  tether init [TYPE] [--as NAME] [KEY=VALUE ...]
                                 start a pin map (or add a board to it): TYPE from `tether boards`, else the
                                 board this machine is (or a USB board plugged in); KEY=VALUE go to its driver
  tether boards                  the board types there are files for, and which are here
  tether board [BOARD]           each board's pins: label, what it can do, what is assigned
  tether board scan [--write TYPE]
                                 what this machine's kernel offers (PWM channels, GPIO banks and line names);
                                 --write drafts boards/TYPE.yaml beside the pin map to finish by hand
  tether board blink BANK LINE   toggle one GPIO line until Enter, to find its header pin (bench only)
  tether list                    every pin: where, what kind, who holds it, its settings
  tether list --choices [--groups]
                                 NAME<TAB>kind at BOARD/PIN per pin (and group), for a picker
  tether board --choices [--kind KIND [--moving NAME]]
                                 the boards as NAME<TAB>title; with KIND, BOARD/PIN<TAB>what it is, only the
                                 free pins a KIND can go on (and where pin NAME is now), for a picker
  tether set NAME BOARD/PIN KIND [KEY=VALUE ...]
                                 assign (or move, or re-kind) a pin; KEY=VALUE are kind settings
  tether unset NAME              remove a pin (and from its group)
  tether test NAME [VALUE] [SECONDS]
                                 hold a pin (or a whole group, powered at its safe values) at VALUE for SECONDS
                                 (default: until Enter), then safe; refuses a pin another program holds
  tether check                   whether every pin is reachable on this machine, who holds it, and the fix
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

from tether import claim, diagram, drivers, pinmap

HERE = Path(__file__).resolve().parent


def table(rows):
    widths = [max(len(str(row[i])) for row in rows) for i in range(len(rows[0]))]
    return '\n'.join('  '.join(str(cell).ljust(w) for cell, w in zip(row, widths)).rstrip() for row in rows)


def settings(pin):
    """The kind settings that differ from the kind's defaults, as KEY=VALUE."""
    own = (pin.board.spec(pin.pin) or {}).get('rest', '')
    return ' '.join(f'{k}={v}' for k, v in pin.params.items() if pin.kind.defaults.get(k) != v) + \
        (f' timeout={pin.timeout:g}' if pin.timeout else '') + (f' rest={pin.rest}' if pin.rest != own else '')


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
        print(f'{name}: {board.title} ({board.driver}{", " + board.header if board.header else ""})  {board.file}')
        if board.open:
            print('  any pin id, any capability')
        rows = [('PIN', 'LABEL', 'CAN', 'VOLTS', 'ASSIGNED', 'ALSO / NOTES')]
        for pin_id, spec in board.pins.items():
            pwm = spec.get('pwm') if isinstance(spec.get('pwm'), dict) else {}
            notes = list(spec.get('also') or []) + [f'{k}: {v}' for k, v in (
                ('pwm via', pwm.get('route')), ('reserved', spec.get('reserved')), ('boot', spec.get('boot')),
                ('note', spec.get('note'))) if v]
            volts = board.volts_of(pin_id)
            rows.append((pin_id, spec.get('label', ''), ','.join(board.capabilities(pin_id)) or '-',
                         '' if volts is None or not board.capabilities(pin_id) else f'{volts:g}',
                         assigned.get(f'{name}/{pin_id}', ''),
                         ', '.join(notes)))
        for at, pin_name in assigned.items():
            if at.startswith(name + '/') and at.split('/', 1)[1] not in board.pins:
                rows.append((at.split('/', 1)[1], '', '', '', pin_name, ''))
        if len(rows) > 1:
            print('  ' + table(rows).replace('\n', '\n  '))


def pin_choices(pins, groups=False):
    """[(name, about)] of every pin (GROUPS: and group), for a picker."""
    out = []
    for name, pin in pins.pins.items():
        group = pins.group_of(name)
        out.append((name, f'{pin.kind.name} at {pin.at}' + (f', group {group.name}' if group else '')))
    if groups:
        out += [(name, f'group of {", ".join(group.pins)}' + (f', power {group.power}' if group.power else ''))
                for name, group in pins.groups.items()]
    return out


def board_choices(pins, kind=None, moving=None):
    """[(value, about)] for a picker: the boards; with KIND, the BOARD/PIN a KIND pin can go on (free and able,
    as the pin screen offers them, and where MOVING is now), with label, capabilities and logic level."""
    if kind is None:
        return [(name, f'{board.title} ({board.driver})') for name, board in pins.boards.items()]
    from tether import screen
    from tether.kinds import KINDS
    params = pins.pins[moving].params if moving in pins.pins else None
    fits = screen.eligible(pins, KINDS[kind].capability, moving=moving, frequency=screen.frequency(kind, params))
    out = []
    for c in diagram.cells(pins):
        if c.pin is None or (c.board, c.pin) not in fits:
            continue
        about = [c.label or 'no label', 'can ' + ','.join(c.capabilities),
                 '' if c.volts is None else f'{c.volts:g} V', c.name and f'{c.name} is here now', c.note]
        out.append((c.at, ', '.join(filter(None, about))))
    return out


def show_boards(files):
    here = {kind: port for kind, port in pinmap.detect(files)}
    rows = [('TYPE', 'BOARD', 'DRIVER', 'HERE', 'FILE')]
    for kind, (file, title, _) in pinmap.catalog(files).items():
        driver = pinmap.read(file).get('driver', '')
        rows.append((kind, title, driver, ('yes ' + here[kind]).strip() if kind in here else '', str(file)))
    print(table(rows))


def init(argv, interactive):
    """`tether init [TYPE] [--as NAME] [KEY=VALUE ...]`: a board added to the robot's own layer."""
    name, kind, pairs = None, None, []
    args = list(argv)
    while args:
        word = args.pop(0)
        if word == '--as' and args:
            name = args.pop(0)
        elif '=' in word:
            pairs.append(word)
        elif kind is None:
            kind = word
        else:
            raise pinmap.Error(f'init: unexpected {word!r}')
    pins = pinmap.load(empty=True)
    known = pinmap.catalog(pins.layers)
    found = pinmap.detect(pins.layers)
    port = ''
    if kind is None:
        if len(found) == 1:
            kind, port = found[0]
            print(f'found {known[kind][1]}' + (f' at {port}' if port else ''))
        elif interactive:
            from tether import screen
            options = [(k, p) for k, p in found] + [(k, '') for k in known if (k, '') not in found]
            here = set(found)
            index = screen.choose('Which board is this pin map for?',
                                  [(known[k][1], ('here' + (f', {p}' if p else '')) if (k, p) in here else k)
                                   for k, p in options])
            if index is None:
                return 1
            kind, port = options[index]
        else:
            raise pinmap.Error('init: name a board type (tether boards lists them)' +
                               (f'; several are here: {", ".join(k for k, _ in found)}' if found else ''))
    if kind not in known:
        raise pinmap.Error(f'init: no board file {kind}.yaml (tether boards lists them; '
                           '`tether board scan --write TYPE` drafts one)')
    options = {}
    for pair in pairs:
        key, _, value = pair.partition('=')
        options[key] = pinmap.parse(value)
    if port and 'port' not in options:
        options['port'] = port
    name = name or ('main' if not pins.boards else None)
    if name is None:
        raise pinmap.Error(f'init: the map has boards ({", ".join(pins.boards)}); name this one with --as NAME')
    pins.file.parent.mkdir(parents=True, exist_ok=True)
    if not pins.file.exists():
        pins.file.write_text('# The robot\'s pins: `tether` shows and edits them.\n')
    pins = pinmap.save(pins, pinmap.add_board(pins.raw, name, kind, options))
    print(f'{name}: {known[kind][1]} in {pins.file}\n')
    if interactive:
        from tether import screen
        return screen.run(pins)
    print(diagram.text(pins))
    return 0


def scan(argv):
    from tether.drivers import linux
    found = linux.scan()
    rows = [('PWM CHANNEL', 'CHIP (stable path)')] + [(str(c), chip) for chip, c in found['pwm']]
    print(table(rows) if found['pwm'] else 'no PWM channels (an overlay may need enabling)')
    print()
    for label, count, names in found['gpio']:
        named = ', '.join(f'{i}={n}' for i, n in list(names.items())[:12]) + (' ...' if len(names) > 12 else '')
        print(f'gpio bank {label}: {count} lines' + (f'; named: {named}' if names else ''))
    if not found['gpio']:
        print('no GPIO banks seen (python3-libgpiod, or the container /dev and /sys mounts)')
    if argv[:1] == ['--write'] and len(argv) == 2:
        pins = pinmap.load(empty=True)
        target = pins.file.parent / 'boards' / f'{argv[1]}.yaml'
        if target.exists():
            raise pinmap.Error(f'{target} exists; edit it, or pick another name')
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(draft(found, pinmap.model() or argv[1]))
        print(f'\ndrafted {target}: give each pin its header number and label, delete what the header lacks, '
              f'then `tether init {argv[1]}`')
    return 0


def draft(found, title):
    lines = [f'# Drafted by `tether board scan` on {title}. Rename each pin to its header number, add its label',
             '# (and note, e.g. the overlay that enables it), add power and ground pins as {label: GND}, delete',
             '# what the header lacks. `tether board blink BANK LINE` finds a line\'s header pin with an LED.',
             f'title: {title}', f'match: [{title}]', 'driver: linux', 'headers:',
             '  J1: {layout: dual, count: 40}        # dual, dip, single, or rows: [[a, b], ...]', 'pins:']
    for i, (chip, channel) in enumerate(found['pwm']):
        lines.append(f"  pwm{i}: {{pwm: {{chip: '{chip}', channel: {channel}}}}}")
    for label, _, names in found['gpio']:
        for line, name in names.items():
            lines.append(f"  {label}-{line}: {{label: {name}, gpio: {{bank: {label}, line: {line}}}}}")
    if not any(names for _, _, names in found['gpio']):
        lines += [f'  # gpio bank {label}: {count} lines, e.g. {{label: NAME, gpio: {{bank: {label}, line: N}}}}'
                  for label, count, _ in found['gpio']]
    return '\n'.join(lines) + '\n'


def blink(bank, line):
    from tether.drivers import linux
    import threading
    print(f'blinking {bank} line {line}: watch for the LED or meter; only on a bench, whatever is wired to it '
          'switches. Enter stops.')
    done = threading.Event()
    worker = threading.Thread(target=linux.blink, args=(bank, line), kwargs={'stop': done.is_set})
    worker.start()
    try:
        input()
    except (KeyboardInterrupt, EOFError):
        print()
    finally:
        done.set()
        worker.join()
    return 0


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
    """Every pin: reachable, who holds it, and for a problem the fix; then what deserves a look (warnings)."""
    bad = 0
    rows = [('NAME', 'AT', 'STATE', 'FIX')]
    for name, pin in pins.pins.items():
        try:
            module = drivers.module(pin.board.driver)
            problem, fix = module.check(pin.address, pin.kind.capability) if hasattr(module, 'check') else ('', '')
        except ValueError as error:
            problem, fix = str(error), f'a driver for {pin.board.type} boards'
        route = pin.address.get('route') if isinstance(pin.address, dict) else None
        if problem and route and 'overlay' in fix:
            fix = f'enable overlay {route}, then reboot'
        who = claim.holder(pin)
        bad += bool(problem)
        rows.append((name, pin.at, problem or (f'held by {who}' if who else 'ok, free'), fix))
    print(table(rows))
    notes = pinmap.warnings(pins)
    if notes:
        print('\n' + table([('LOOK AT', 'WHY', 'FIX')] + notes))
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
    interactive = sys.stdin.isatty() and sys.stdout.isatty()
    verb, args = (argv[0], argv[1:]) if argv else ('screen', [])
    try:
        if verb == 'init':
            return init(args, interactive)
        if verb == 'boards':
            show_boards(pinmap.layers())
            return 0
        if verb == 'board' and args[:1] == ['scan']:
            return scan(args[1:])
        if verb == 'board' and args[:1] == ['blink'] and len(args) == 3:
            return blink(args[1], args[2])
        pins = pinmap.load()
        if verb == 'screen':
            if interactive:
                from tether import screen
                return screen.run(pins)
            verb = 'show'
        if verb == 'show' and not args:
            print(diagram.text(pins, utf=_utf()))
        elif verb in ('list', 'board') and args[:1] == ['--choices']:
            options = dict(zip(args[1::2], args[2::2]))
            rows = pin_choices(pins, '--groups' in args) if verb == 'list' else \
                board_choices(pins, options.get('--kind'), options.get('--moving'))
            for value, about in rows:
                print(f'{value}\t{about}')
        elif verb == 'list':
            show_list(pins)
        elif verb == 'board' and len(args) <= 1:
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
    except (pinmap.Error, claim.Busy, KeyError, ValueError, OSError) as error:
        print(f'tether: {error}', file=sys.stderr)
        return 1
    return 0


def _utf():
    from tether import look
    return look.utf8()


if __name__ == '__main__':
    sys.exit(main())
