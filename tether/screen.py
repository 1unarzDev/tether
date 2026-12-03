"""The pin screen (`tether` on a terminal): the robot's boards drawn as their headers sit, each name beside the
pin it is wired to, and the named pins beside them.

Move over the physical pins with the arrows (or type a pin number, or / to find a name or label). Adding a pin
(a, or Enter on a free pin) asks its name and what it drives, then lights only the pins that can do that and are
free; the arrows skip the rest. Moving a pin (Enter on it) is the same. Edits change a copy of the map's raw
pins.yaml and are checked at once; a bad one is refused with the map's own message. Nothing is written until s.

The drawing comes from diagram.py; the pure edits from pinmap.py; tests drive the screen on a fake window.
"""
import curses
import os
import shlex

from tether import claim, diagram, kinds, look, pinmap
from tether.cli import settings
from tether.kinds import KINDS

# Test mode: a step key -> its step in µs (a duty cycle steps by a 200th of it: ±0.05 and ±0.005).
STEPS = {curses.KEY_RIGHT: 10, curses.KEY_LEFT: -10, curses.KEY_SRIGHT: 1, curses.KEY_SLEFT: -1, ']': 1, '[': -1,
         ' ': 0}
HINTS = {'browse': [[('move', 'move'), ('Enter', 'move/add'), ('a', 'add')],
                    [('e', 'settings'), ('k', 'kind'), ('g', 'group'), ('t', 'test'), ('d', 'remove')],
                    [('Tab', 'names'), ('s', 'save'), ('?', 'keys'), ('q', 'quit')]],
         'place': [[('move', 'next that fits'), ('0-9', 'pin number'), ('/', 'find')],
                   [('Enter', 'place here'), ('Esc', 'cancel')]]}
KEYS = """Moving
  arrows        move over the pins (in placing, only to pins that fit)
  0-9           jump to that pin number;  /  find a pin by number, label or name
  Tab           the named pins list (arrows pick a name, the diagram follows)
Changing
  a             add a named pin: its name, what it drives, then where
  Enter         on a wired pin: move it; on a free pin: add one here
  e  k  g       settings, kind, group of the pin here
  d             remove the pin here (the physical pin is freed)
  t             test it live: arrows step it, Space toggles a switch, any other key puts it safe
  s             save the robot's own pins.yaml;  q  quit"""


# ---- pure --------------------------------------------------------------------------------------------------

def kind_choices(pin_map, fits=None):
    """[(kind, about)] for the kind picker: what it drives, what it needs and how many free pins can take it
    (FITS: only kinds a pin with these capabilities can take)."""
    out = []
    for name, kind in KINDS.items():
        if fits is not None and kind.capability not in fits and 'any' not in fits:
            continue
        free = len([e for e in eligible(pin_map, kind.capability, frequency=frequency(name)) if e[1]])
        anywhere = any(b.open for b in pin_map.boards.values())
        count = 'any pin' if anywhere and fits is None else f'{free} free' if fits is None else ''
        out.append((name, f'{kind.about} · {kind.capability}' + (f' · {count}' if count else '')))
    return out


def eligible(pin_map, capability, moving=None, frequency=None):
    """{(board, pin)} where a pin needing CAPABILITY can go: free pins that have it, the pin MOVING is on now,
    and an open board's "another pin id" line. A pwm pin whose clock already runs another pin at a frequency other
    than FREQUENCY (the kind's) is left out: loading would refuse it."""
    clocks = {}
    for name, pin in pin_map.pins.items():
        address = pin.board.spec(pin.pin).get(pin.kind.capability)
        if name != moving and isinstance(address, dict) and 'clock' in address and 'frequency' in pin.params:
            clocks[(pin.board.name, str(address['clock']))] = pin.params['frequency']
    routed = {pinmap.controller_of(pin_map, pin.board.name, pin.pin) for name, pin in pin_map.pins.items()
              if name != moving and pin.kind.capability == 'pwm'} - {None}
    out = set()
    for c in diagram.cells(pin_map):
        if c.pin is None:
            out.add((c.board, None))
        elif (c.state == 'free' or (moving and c.name == moving)) and capability in c.capabilities:
            address = pin_map.boards[c.board].spec(c.pin).get(capability)
            clock = clocks.get((c.board, str(address.get('clock')))) if isinstance(address, dict) else None
            if capability == 'pwm' and pinmap.controller_of(pin_map, c.board, c.pin) in routed:
                continue                              # its controller drives another pad already
            if clock is None or frequency is None or clock == frequency:
                out.add((c.board, c.pin))
    return out


def frequency(kind, params=None):
    return (params or KINDS[kind].defaults).get('frequency')


def why(pin_map, spot):
    """Why the pin at SPOT (board, pin) is not offered: taken, power, undescribed, or what it can do."""
    c = next((c for c in diagram.cells(pin_map) if (c.board, c.pin) == spot), None)
    if c is None or c.state == 'unknown':
        return 'not described in the board file yet'
    if c.reserved:
        return f'reserved: {c.reserved}'
    if c.state == 'fixed':
        return f'it is {c.label or "power or ground"}'
    if c.name:
        return f'{c.name} is wired there'
    key = pinmap.controller_of(pin_map, c.board, c.pin) if 'pwm' in c.capabilities else None
    user = next((n for n, p in pin_map.pins.items() if p.kind.capability == 'pwm' and key and
                 pinmap.controller_of(pin_map, p.board.name, p.pin) == key), None)
    if user:
        return f'its pwm controller {key[1]} is routed to {pin_map.pins[user].at} ({user})'
    return f'it can do {", ".join(c.capabilities) or "nothing"} (or its pwm clock runs another frequency)'


def configure(raw, name, text):
    """RAW with pin NAME's settings replaced by TEXT (KEY=VALUE ..., shell quoting)."""
    try:
        words = shlex.split(text)
    except ValueError as error:
        raise pinmap.Error(str(error)) from None
    return pinmap.configure(raw, name, words, replace=True)


def step(kind, params, value, delta):
    """A test value after a step of DELTA (µs): a pulse moves by it within min..max, a duty cycle by DELTA/200
    within 0..1, a switch toggles; None for a kind without steps (or Space on a kind that does not toggle)."""
    if isinstance(kind, kinds.Switch):
        return not value
    if delta == 0:
        return None
    if isinstance(kind, kinds.Pulse):
        return max(params['min'], min(params['max'], value + delta))
    if isinstance(kind, kinds.Duty):
        return round(max(0.0, min(1.0, value + delta / 200)), 3)
    return None


def find(pin_map, text, board=None):
    """The (board, pin) a typed TEXT names: a pin number (BOARD first), a name, or a label (prefix)."""
    text, every = text.strip(), [c for c in diagram.cells(pin_map) if c.pin is not None]
    ordered = sorted(every, key=lambda c: c.board != board)
    for test in (lambda c: c.pin == text, lambda c: c.name == text, lambda c: c.label.lower() == text.lower(),
                 lambda c: bool(text) and c.label.lower().startswith(text.lower())):
        hit = next((c for c in ordered if test(c)), None)
        if hit:
            return hit.board, hit.pin
    return None


def grid(pin_map):
    """[[left Cell or None, right Cell or None]] per diagram line (a one-column pin sits on the right), and
    None for lines without pins: what the arrows move over."""
    out = []
    for kind, value in diagram.rows(pin_map):
        out.append(list(value) if kind == 'pair' else [None, value] if kind in ('single', 'open') else None)
    return out


# ---- the screen ---------------------------------------------------------------------------------------------

class Screen:
    """Draws on WINDOW (curses, or anything with getmaxyx/erase/addstr/get_wch/move) and runs the keys."""

    def __init__(self, window, pin_map, accent=0, utf=True, holder=claim.holder):
        self.window, self.loaded, self.map, self.accent, self.utf = window, pin_map, pin_map, accent, utf
        self.holder, self.raw, self.dirty = holder, pinmap.plain(pin_map.raw), False
        self.g = look.GLYPHS[bool(utf)]
        self.status, self.focus, self.top, self.typed = '', 'diagram', 0, ''
        self.placing = None                     # (title, eligible set) while picking where a pin goes
        cells = diagram.cells(pin_map)
        first = next((c for c in cells if c.state == 'assigned'), next(iter(cells), None))
        self.cursor = (first.board, first.pin) if first else None

    # What is under the cursor.
    def cell(self):
        return next((c for c in diagram.cells(self.map) if (c.board, c.pin) == self.cursor), None)

    def named(self):
        c = self.cell()
        return c.name if c and c.name else None

    def apply(self, raw, done):
        """Take RAW when it builds; else keep the old state and show why."""
        try:
            self.map = pinmap.build(raw, self.loaded.layers, self.loaded.file)
        except ValueError as error:                   # pinmap.Error, and kind parameter errors
            self.status = str(error)
            return False
        self.raw, self.dirty, self.status = raw, True, done
        return True

    # ---- drawing --------------------------------------------------------------------------------------------
    def put(self, y, x, text, attr=0, width=None):
        h, w = self.window.getmaxyx()
        width = w - x if width is None else min(width, w - x)
        if 0 <= y < h and x >= 0 and width > 0:
            try:
                self.window.addstr(y, x, text[:width], attr)
            except curses.error:                      # the bottom-right cell
                pass

    def attr(self, style):
        base, chosen = style.split('+')[0], style.endswith('+sel')
        attr = {'title': curses.A_BOLD, 'header': curses.A_DIM, 'name': self.accent, 'kind': curses.A_DIM,
                'id': curses.A_DIM, 'assigned': self.accent | curses.A_BOLD, 'fixed': curses.A_DIM,
                'unknown': curses.A_DIM, 'mark': curses.A_BOLD, 'dim': curses.A_DIM}.get(base, 0)
        if self.placing and base == 'free':
            attr = self.accent | curses.A_BOLD        # where the pin can go
        if chosen:
            attr = (attr & ~curses.A_DIM) | curses.A_BOLD | (self.accent if base in ('name', 'label', 'id') else 0)
        return attr

    def draw(self):
        h, w = self.window.getmaxyx()
        self.window.erase()
        if h < 8 or w < 40:
            self.put(0, 0, 'Enlarge the terminal (40x8), or press q.')
            return
        sep = self.g['sep']
        title = self.placing[0] if self.placing else f'tether{sep}{self.loaded.file}'
        self.put(0, 1, title + (f'{sep}unsaved' if self.dirty and not self.placing else ''), curses.A_BOLD)
        lines = diagram.render(self.map, self.cursor, self.placing[1] if self.placing else None, self.utf)
        width = max([sum(len(t) for t, _, _ in line) for line in lines] + [0]) + 2
        side = w - width - 3 >= 30 and not self.placing
        body = h - 5
        if self.focus == 'names' and not side and not self.placing:
            self.names(1, 0, w, body + 1)
        else:
            self.diagram(lines, 1, body)
            if side:
                for y in range(1, h - 4):
                    self.put(y, width, self.g['v'], curses.A_DIM)
                self.names(1, width + 2, w - width - 3, body + 1)
        self.put(h - 4, 1, self.about(), curses.A_DIM, w - 2)
        self.put(h - 3, 1, '' if self.placing else '  '.join(diagram.group_line(g) for g in
                                                               self.map.groups.values()), curses.A_DIM, w - 2)
        self.put(h - 2, 1, self.status, curses.A_BOLD, w - 2)
        x = 1
        for group in HINTS['place' if self.placing else 'browse']:
            for key, label in group:
                key = self.g.get(key, key)
                self.put(h - 1, x, key, curses.A_BOLD)
                self.put(h - 1, x + len(key) + 1, label, curses.A_DIM)
                x += len(key) + len(label) + 3
            x += 2

    def diagram(self, lines, y, room):
        at = next((i for i, line in enumerate(lines)
                   if any(c is not None and (c.board, c.pin) == self.cursor for _, _, c in line)), 0)
        self.top = max(min(self.top, at), at - room + 1, 0)
        for i, line in enumerate(lines[self.top:self.top + room], y):
            x = 1
            for text, style, _ in line:
                self.put(i, x, text, self.attr(style))
                x += len(text)

    def names(self, y, x, width, room):
        focused = self.focus == 'names'
        self.put(y, x, 'Named pins', curses.A_BOLD | (self.accent if focused else 0), width)
        here = self.named()
        names = list(self.map.pins)
        wide = max([len(n) for n in names] + [4])
        for i, name in enumerate(names[:max(room - 2, 0)], y + 1):
            pin = self.map.pins[name]
            chosen = name == here
            self.put(i, x, look.mark(chosen, self.utf), curses.A_BOLD)
            self.put(i, x + 2, name.ljust(wide), (curses.A_BOLD | self.accent) if chosen else 0, width - 2)
            self.put(i, x + 3 + wide, f'{pin.kind.name:<7}{pin.at}', curses.A_DIM, width - 3 - wide)
        if not names:
            self.put(y + 1, x, 'none yet: a adds one', curses.A_DIM, width)

    def about(self):
        """One line on the pin under the cursor."""
        c = self.cell()
        if c is None:
            return ''
        if c.pin is None:
            return f'{c.board}: any other pin id, any capability (a virtual board)'
        parts = [f'{c.at}', c.label or 'no label'] + ([f'can {", ".join(c.capabilities)}'] if c.capabilities else
                                                       [f'reserved: {c.reserved}' if c.reserved else
                                                        'power or ground' if c.state == 'fixed' else
                                                        'not described in the board file'])
        if c.capabilities and c.volts is not None:
            parts.append(f'{c.volts:g} V')
        parts += [f'pwm via overlay {c.route}'] * bool(c.route) + [f'also {"/".join(c.also)}'] * bool(c.also)
        parts += [f'rests {c.rest}'] * bool(c.rest and c.capabilities) + [f'boot: {c.boot}'] * bool(c.boot)
        if c.note:
            parts.append(c.note)
        if c.name:
            pin = self.map.pins[c.name]
            group = self.map.group_of(c.name)
            parts.append(f'{c.name}: {c.kind} {settings(pin).strip()}'.rstrip())
            if group:
                parts.append(f'group {group.name}' + (' (power)' if group.power == c.name else ''))
            who = self.holder(pin)
            parts.append(f'held by {who}' if who else 'free to test')
            for _, problem, fix in sorted(pinmap.warnings(self.map, c.name), key=lambda w: w[0] != c.name)[:1]:
                parts.append(f'look: {problem}; {fix}')
        return self.g['sep'].join(parts)

    # ---- moving ---------------------------------------------------------------------------------------------
    def position(self, table):
        for r, row in enumerate(table):
            for col, c in enumerate(row or ()):
                if c is not None and (c.board, c.pin) == self.cursor:
                    return r, col
        return None

    def move(self, key, allowed=None):
        """The cursor one step: up/down to the next row with a pin (in this column if it has one), left/right
        across. ALLOWED: only those (board, pin)."""
        table = grid(self.map)
        ok = (lambda c: c is not None and (allowed is None or (c.board, c.pin) in allowed))
        here = self.position(table)
        if here is None:
            spots = [c for row in table if row for c in row if ok(c)]
            if spots:
                self.cursor = (spots[0].board, spots[0].pin)
            return
        r, col = here
        if key in (curses.KEY_LEFT, curses.KEY_RIGHT):
            other = table[r][1 - col]
            if ok(other):
                self.cursor = (other.board, other.pin)
            return
        step_ = -1 if key == curses.KEY_UP else 1
        r += step_
        while 0 <= r < len(table):
            row = table[r]
            if row:
                pick = row[col] if ok(row[col]) else row[1 - col] if ok(row[1 - col]) else None
                if pick:
                    self.cursor = (pick.board, pick.pin)
                    return
            r += step_

    def jump(self, key, allowed=None):
        """A typed digit: the pin whose number the digits typed so far spell (on the cursor's board first)."""
        board = self.cursor[0] if self.cursor else None
        for typed in (self.typed + key, key):
            hit = find(self.map, typed, board)
            if hit and hit[1] == typed:
                self.typed = typed
                if allowed is None or hit in allowed:
                    self.cursor = hit
                else:
                    self.status = f'pin {typed} cannot take this: ' + why(self.map, hit)
                return
        self.typed = ''

    def search(self, allowed=None):
        text = self.ask('Find (pin number, label or name): ')
        if text:
            hit = find(self.map, text, self.cursor[0] if self.cursor else None)
            if hit is None or (allowed is not None and hit not in allowed):
                self.status = f'nothing {"that fits " if allowed is not None else ""}matches {text}'
            else:
                self.cursor = hit

    # ---- questions ------------------------------------------------------------------------------------------
    def key(self):
        while True:
            key = self.window.get_wch()
            if key != curses.KEY_RESIZE:
                return key
            self.draw()

    def ask(self, prompt, initial=''):
        """One line typed on the status row; None on Esc."""
        text = list(initial)
        _cursor(1)
        try:
            while True:
                self.status = prompt + ''.join(text)
                self.draw()
                h, w = self.window.getmaxyx()
                self.window.move(max(h - 2, 0), max(min(1 + len(self.status), w - 2), 0))
                key = self.key()
                if key in ('\n', '\r', curses.KEY_ENTER):
                    return ''.join(text).strip()
                if key == '\x1b':
                    return None
                if key in (curses.KEY_BACKSPACE, '\x7f', '\b'):
                    text = text[:-1]
                elif isinstance(key, str) and key.isprintable():
                    text.append(key)
        finally:
            _cursor(0)
            self.status = ''

    def confirm(self, prompt):
        self.status = prompt + ' (y/n)'
        self.draw()
        yes = self.key() in ('y', 'Y')
        self.status = ''
        return yes

    def pick(self, title, choices, current=None):
        """A value of [(value, about)] from the picker over the screen; None when cancelled."""
        if not choices:
            self.status = 'nothing fits'
            return None
        h, w = self.window.getmaxyx()
        values = [v for v, _ in choices]
        now = values.index(current) if current in values else None
        self.window.erase()
        index = look.menu(self.window, 0, 0, min(h, len(choices) + 2), w, title, choices, now or 0,
                          self.accent, current=now, utf=self.utf)
        return None if index is None else values[index]

    def place(self, title, allowed):
        """Pick where a pin goes among ALLOWED (the rest dim): the (board, pin) chosen, with an open board's
        line asking the id; None when cancelled."""
        if not allowed:
            return None
        before, self.placing, self.typed = self.cursor, (title, allowed), ''
        if self.cursor not in allowed:
            self.cursor = None
            self.move(curses.KEY_DOWN, allowed)
        try:
            while True:
                self.draw()
                key = self.key()
                self.status = ''
                if key in ('\x1b', 'q'):
                    self.cursor = before
                    return None
                if key in (curses.KEY_UP, curses.KEY_DOWN, curses.KEY_LEFT, curses.KEY_RIGHT):
                    self.move(key, allowed)
                elif isinstance(key, str) and key.isdigit():
                    self.jump(key, allowed)
                    continue
                elif key == '/':
                    self.search(allowed)
                elif key in ('\n', '\r', curses.KEY_ENTER) and self.cursor in allowed:
                    board, pin = self.cursor
                    if pin is None:
                        pin = self.ask(f'Pin id on {board}: ')
                        if not pin:
                            continue
                    return board, pin
                self.typed = ''
        finally:
            self.placing = None

    # ---- actions --------------------------------------------------------------------------------------------
    def add(self, at=None, fits=None):
        """A new named pin: its name, what it drives, then where (AT: here; FITS: its capabilities)."""
        name = self.ask('Name of the new pin (it becomes /pins/NAME): ')
        if not name:
            return
        if not pinmap.NAME.fullmatch(name) or name in self.map.pins or name in self.map.groups:
            self.status = f'{name}: taken, or not lower case letters, digits and _'
            return
        kind = self.pick(f'What does {name} drive?', kind_choices(self.map, fits))
        if not kind:
            return
        capability = KINDS[kind].capability
        if at is None:
            allowed = eligible(self.map, capability, frequency=frequency(kind))
            if not allowed:
                self.status = f'no free pin can do {capability} for a {kind}; free one, or add a board'
                return
            spot = self.place(f'Where is {name} ({kind}, needs {capability}) wired?', allowed)
            if spot is None:
                return
            at = spot
        if self.apply(pinmap.assign(self.raw, name, f'{at[0]}/{at[1]}', kind),
                      f'{name} wired to {at[0]}/{at[1]}; e settings, g group, t test'):
            self.cursor = at

    def relocate(self, name):
        pin = self.map.pins[name]
        spot = self.place(f'Move {name} ({pin.kind.name}, needs {pin.kind.capability}) to',
                          eligible(self.map, pin.kind.capability, moving=name,
                                   frequency=frequency(pin.kind.name, pin.params)))
        if spot and f'{spot[0]}/{spot[1]}' != pin.at:
            if self.apply(pinmap.assign(self.raw, name, f'{spot[0]}/{spot[1]}', pin.kind.name),
                          f'{name} moved to {spot[0]}/{spot[1]}'):
                self.cursor = spot

    def enter(self):
        c = self.cell()
        if c is None:
            return
        if c.name:
            self.relocate(c.name)
        elif c.pin is None:
            self.add(fits=('any',))
        elif c.state == 'free':
            self.add(at=(c.board, c.pin), fits=c.capabilities)
        else:
            self.status = f'{c.at} ({c.label or "?"}) ' + ('is power or ground' if c.state == 'fixed' else
                                                          'is not in the board file yet')

    def rekind(self, name):
        pin = self.map.pins[name]
        caps = pin.board.capabilities(pin.pin)
        kind = self.pick(f'What does {name} drive?', kind_choices(self.map, caps), pin.kind.name)
        if kind and kind != pin.kind.name:
            self.apply(pinmap.assign(self.raw, name, pin.at, kind), f'{name} is a {kind}')

    def edit(self, name):
        pin = self.map.pins[name]
        defaults = ' '.join(f'{k}={v}' for k, v in pin.kind.defaults.items())
        text = self.ask(f'{name} settings ({defaults}): ', settings(pin).strip())
        if text is not None:
            try:
                self.apply(configure(self.raw, name, text), f'{name} settings changed')
            except ValueError as error:
                self.status = str(error)

    def regroup(self, name):
        group = self.map.group_of(name)
        choices = [(g, ' '.join(self.map.groups[g].pins)) for g in self.map.groups]
        choices += [('+ new group', 'pins driven together, safe together'), ('- no group', '')]
        chosen = self.pick(f'Group of {name}', choices, group.name if group else None)
        if chosen is None:
            return
        if chosen == '- no group':
            self.apply(pinmap.regroup(self.raw, name, None), f'{name} in no group')
            return
        if chosen == '+ new group':
            chosen = self.ask('Name of the new group: ')
            if not chosen:
                return
        role = 'pin'
        if self.map.pins[name].kind.name == 'switch':
            role = self.pick(f'{name} in {chosen} as', [('pin', 'a member'),
                                                         ('power', 'powers the members: on last, off first')])
            if role is None:
                return
        self.apply(pinmap.regroup(self.raw, name, chosen, role), f'{name} in {chosen}' +
                   (' (power)' if role == 'power' else ''))

    def test(self, name):
        """Hold NAME, step it with the arrows (Space toggles a switch) until any other key, then safe."""
        try:
            held = claim.claim(self.map, [name])
        except Exception as error:                    # claim.Busy, or a driver that cannot reach the pin
            self.status = str(error)
            return
        pin, note = held[name], ''
        keys = 'Space toggles' if pin.kind.name == 'switch' else \
            ('←→ 10, [ ] 1' if self.utf else 'left/right 10, [ ] 1')
        try:
            while True:
                self.status = (f'test {name} ({pin.spec.at}): {pin.value} {pin.kind.units}{note}  {keys}, '
                               'any other key: safe')
                self.draw()
                key = self.key()
                value = step(pin.kind, pin.params, pin.value, STEPS[key]) if key in STEPS else None
                if value is None:
                    break
                try:
                    pin.write(value)
                    note = ''
                except (ValueError, OSError) as error:
                    note = f' ({error})'
        finally:
            try:
                held.close()
                self.status = f'{name}: safe and released'
            except Exception as error:
                self.status = f'{name}: closing failed: {error}'

    def save(self):
        try:
            self.loaded = self.map = pinmap.save(self.loaded, self.raw)
        except (ValueError, OSError) as error:
            self.status = str(error)
            return
        self.dirty, self.status = False, f'saved {self.loaded.file}'

    def keys_help(self):
        self.window.erase()
        for y, line in enumerate(KEYS.split('\n')):
            self.put(y, 1, line, curses.A_BOLD if not line.startswith(' ') else 0)
        self.key()

    def names_step(self, key):
        names = list(self.map.pins)
        if not names:
            return
        here = self.named()
        i = names.index(here) if here in names else -1
        i = max(0, min(len(names) - 1, i + (-1 if key == curses.KEY_UP else 1)))
        pin = self.map.pins[names[i]]
        self.cursor = (pin.board.name, pin.pin)

    def loop(self):
        while True:
            self.draw()
            key = self.key()
            self.status = ''
            name = self.named()
            if isinstance(key, str) and key.isdigit():
                self.jump(key)
                continue
            self.typed = ''
            if key == 'q' and (not self.dirty or self.confirm('Quit without saving?')):
                return 0
            if key in ('\t', curses.KEY_BTAB):
                self.focus = 'names' if self.focus == 'diagram' else 'diagram'
            elif key in (curses.KEY_UP, curses.KEY_DOWN) and self.focus == 'names':
                self.names_step(key)
            elif key in (curses.KEY_UP, curses.KEY_DOWN, curses.KEY_LEFT, curses.KEY_RIGHT):
                self.move(key)
            elif key == '/':
                self.search()
            elif key in ('\n', '\r', curses.KEY_ENTER):
                self.enter()
            elif key == 'a':
                self.add()
            elif key == 's':
                self.save()
            elif key == '?':
                self.keys_help()
            elif key in ('k', 'e', 'd', 't', 'g') and not name:
                self.status = 'no named pin here (a adds one, Enter on a free pin adds it there)'
            elif key == 'k':
                self.rekind(name)
            elif key == 'e':
                self.edit(name)
            elif key == 'g':
                self.regroup(name)
            elif key == 'd' and self.confirm(f'Remove {name}?'):
                self.apply(pinmap.unassign(self.raw, name), f'{name} removed')
            elif key == 't':
                self.test(name)


def _cursor(visible):
    try:
        curses.curs_set(visible)
    except curses.error:                              # a terminal without cursor control, or none
        pass


def _wrap(main):
    os.environ.setdefault('ESCDELAY', '25')           # Esc cancels at once, not after curses' 1 s wait
    try:
        return curses.wrapper(main)
    except KeyboardInterrupt:
        return 130


def run(pin_map):
    """The pin screen on this terminal until q; the exit code."""
    def main(window):
        _cursor(0)
        return Screen(window, pin_map, look.accent(), look.utf8()).loop()
    return _wrap(main)


def choose(title, choices):
    """The index of one of [(text, about)] picked on this terminal (`tether init`); None when cancelled."""
    def main(window):
        _cursor(0)
        h, w = window.getmaxyx()
        index = look.menu(window, 0, 0, min(h, len(choices) + 2), w, title, choices, 0, look.accent(),
                          utf=look.utf8())
        return index
    result = _wrap(main)
    return None if result == 130 else result
