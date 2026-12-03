"""The pin screen (`tether` on a terminal): every physical pin and every named pin side by side, to see what each
is and assign it.

Left, the boards: each physical pin with its label, what it can do and the name assigned to it (assigned in the
accent, free ones plain, ones that can do nothing dim). Right, the named pins: where, kind, group, holder and
the settings that differ from the kind's defaults.

Edits change a copy of the map's raw pins.yaml and are rebuilt (checked) at once; a bad edit is refused with the
map's own message and the old state kept. Nothing is written until `s`. The pure part (rows, what fits, edits of
raw, test steps) is apart from the drawing, so tests need no terminal.
"""
import curses
import os
from pathlib import Path
import shlex


from tether import claim, kinds, pinmap
from tether import look
from tether.cli import settings, table
from tether.pinmap import assign, unassign
from tether.kinds import KINDS


# Test mode: a step key -> its step in µs (a duty cycle steps by a 200th of it: ±0.05 and ±0.005).
STEPS = {curses.KEY_RIGHT: 10, curses.KEY_LEFT: -10, curses.KEY_SRIGHT: 1, curses.KEY_SLEFT: -1, ']': 1, '[': -1}
HINTS = [[('move', 'move'), ('Tab', 'pane'), ('Enter', 'assign/move')],
         [('k', 'kind'), ('e', 'settings'), ('d', 'unassign'), ('t', 'test')], [('s', 'save'), ('q', 'quit')]]


# ---- pure: rows, what fits, edits ---------------------------------------------------------------------------

def board_rows(pin_map):
    """[(board, pin id, label, capabilities, assigned name)]: a board's own row (pin id None, label its type and
    driver), then its physical pins in board-file order; an open board lists only the ids assigned on it."""
    assigned, rows = pin_map.holders(), []
    for name, board in pin_map.boards.items():
        rows.append((name, None, f'{board.type} ({board.driver}{", " + board.header if board.header else ""})',
                     [], ''))
        ids = [at.split('/', 1)[1] for at in assigned if at.split('/', 1)[0] == name] if board.open else board.pins
        for pin_id in ids:
            rows.append((name, pin_id, str(board.pins.get(pin_id, {}).get('label', '')),
                         board.capabilities(pin_id), assigned.get(f'{name}/{pin_id}', '')))
    return rows


def pin_rows(pin_map, holder=claim.holder):
    """[(name, at, kind, group role, holder or '-', settings)] in pin map order."""
    rows = []
    for name, pin in pin_map.pins.items():
        group = pin_map.group_of(name)
        role = '' if group is None else group.name + (' (power)' if group.power == name else '')
        rows.append((name, pin.at, pin.kind.name, role, holder(pin) or '-', settings(pin).strip()))
    return rows


def kinds_for(capabilities):
    """[(kind name, about)] of the kinds a pin with CAPABILITIES can take."""
    return [(name, f'{kind.capability}, {kind.units}') for name, kind in KINDS.items()
            if kind.capability in capabilities]


def places(pin_map, name):
    """[(at, about)] where pin NAME can go: free board pins with its kind's capability, and where it is now. An
    open board takes any id, so it offers BOARD/? (type one)."""
    pin, out = pin_map.pins[name], []
    for board, pin_id, label, caps, owner in board_rows(pin_map):
        if pin_id is not None and pin.kind.capability in caps and owner in ('', name):
            out.append((f'{board}/{pin_id}', label))
    return out + [(f'{b}/?', 'another pin id') for b, board in pin_map.boards.items() if board.open]


def configure(raw, name, text):
    """RAW with pin NAME's settings replaced by TEXT (KEY=VALUE ..., shell quoting)."""
    try:
        words = shlex.split(text)
    except ValueError as error:
        raise pinmap.Error(str(error)) from None
    return pinmap.configure(raw, name, words, replace=True)


def step(kind, params, value, delta):
    """A test value after a step of DELTA (µs): a pulse moves by it within min..max, a duty cycle by DELTA/200
    within 0..1, a switch toggles; None for a kind without steps."""
    if isinstance(kind, kinds.Pulse):
        return max(params['min'], min(params['max'], value + delta))
    if isinstance(kind, kinds.Duty):
        return round(max(0.0, min(1.0, value + delta / 200)), 3)
    if isinstance(kind, kinds.Switch):
        return not value
    return None


# ---- the screen ---------------------------------------------------------------------------------------------

class Screen:
    """Draws on WINDOW (curses, or anything with getmaxyx/erase/addstr/get_wch/move) and runs the keys."""

    def __init__(self, window, pin_map, accent=0, utf=True, holder=claim.holder):
        self.window, self.loaded, self.map, self.accent, self.utf = window, pin_map, pin_map, accent, utf
        self.holder, self.raw, self.dirty = holder, pinmap.plain(pin_map.raw), False
        self.g = look.GLYPHS[bool(utf)]
        self.focus, self.status = 'boards', ''
        self.row, self.top = {'boards': 0, 'pins': 0}, {'boards': 0, 'pins': 0}

    # What is selected: the board pane's pin rows and the pin pane's names.
    def items(self, which):
        if which == 'pins':
            return list(self.map.pins)
        return [row for row in board_rows(self.map) if row[1] is not None]

    def selected(self):
        items = self.items(self.focus)
        self.row[self.focus] = max(0, min(self.row[self.focus], len(items) - 1))
        return items[self.row[self.focus]] if items else None

    def named(self):
        """The named pin under the cursor (a board pin's assigned name), or None."""
        item = self.selected()
        return item if self.focus == 'pins' else (item[4] or None) if item else None

    def apply(self, raw, done):
        """Take RAW when it builds; else keep the old state and show why."""
        try:
            self.map = pinmap.build(raw, self.loaded.layers, self.loaded.file)
        except ValueError as error:                   # pinmap.Error, and kind parameter errors
            self.status = str(error)
            return
        self.raw, self.dirty, self.status = raw, True, done

    # ---- drawing --------------------------------------------------------------------------------------------
    def put(self, y, x, text, attr=0, width=None):
        h, w = self.window.getmaxyx()
        width = w - x if width is None else min(width, w - x)
        if 0 <= y < h and x >= 0 and width > 0:
            try:
                self.window.addstr(y, x, text[:width], attr)
            except curses.error:                      # the bottom-right cell
                pass

    def lines(self, which):
        """[(text, attr, dim tail, selectable index or None)]: the column header first."""
        if which == 'pins':
            rows = pin_rows(self.map, self.holder)
            cells = table([('NAME', 'AT', 'KIND', 'GROUP', 'HOLDER')] +       # holder: 'PID NAME', no command
                          [(n, at, k, g, who.split(':')[0]) for n, at, k, g, who, _ in rows]).split('\n')
            return [(cells[0], 0, 'SETTINGS', None)] + [(c.ljust(len(cells[0])), 0, r[5], i) for i, (c, r) in
                                                        enumerate(zip(cells[1:], rows))]
        rows = board_rows(self.map)
        pins = [r for r in rows if r[1] is not None]
        cells = iter(table([('PIN', 'LABEL', 'CAN', 'ASSIGNED')] +
                           [(p, label, ','.join(caps) or '-', n) for _, p, label, caps, n in pins]).split('\n'))
        out, index = [(next(cells), 0, '', None)], 0
        for board, pin_id, label, caps, name in rows:
            if pin_id is None:
                out.append((f'{board}: {label}', curses.A_BOLD, '', None))
                continue
            attr = self.accent if name else 0 if caps else curses.A_DIM
            out.append((next(cells), attr, '', index))
            index += 1
        return out

    def pane(self, which, y, x, width, height):
        focused = self.focus == which
        self.put(y, x + 1, 'Boards' if which == 'boards' else 'Named pins',
                 curses.A_BOLD | (self.accent if focused else 0), width - 1)
        header, *body = self.lines(which)
        self.put(y + 1, x + 3, header[0], curses.A_DIM, width - 3)
        self.put(y + 1, x + 5 + len(header[0]), header[2], curses.A_DIM, width - 5 - len(header[0]))
        room, row = max(height - 2, 1), self.row[which]
        at = next((i for i, line in enumerate(body) if line[3] == row), 0)
        top = min(self.top[which], at)                  # scroll only as far as keeps the cursor in view
        self.top[which] = top = max(top, at - room + 1)
        for i, (text, attr, tail, index) in enumerate(body[top:top + room], y + 2):
            chosen = index is not None and index == row
            if chosen:
                self.put(i, x + 1, look.mark(True, self.utf), curses.A_BOLD)
                attr |= curses.A_BOLD | (self.accent if focused else 0)
            self.put(i, x + (1 if index is None else 3), text, attr, width - 3)
            self.put(i, x + 5 + len(text), tail, curses.A_DIM, width - 5 - len(text))

    def draw(self):
        h, w = self.window.getmaxyx()
        self.window.erase()
        if h < 8 or w < 40:
            self.put(0, 0, 'Enlarge the terminal (40x8), or press q.')
            return
        self.selected()                                 # clamp the cursor to the rows there are now
        sep = self.g['sep']
        self.put(0, 1, f'tether{sep}{self.loaded.file}' + (f'{sep}unsaved' if self.dirty else ''), curses.A_BOLD)
        left = max(w * 9 // 20, 30)
        for y in range(1, h - 2):
            self.put(y, left, self.g['v'], curses.A_DIM)
        self.pane('boards', 1, 0, left - 1, h - 3)
        self.pane('pins', 1, left + 1, w - left - 2, h - 3)
        self.put(h - 2, 1, self.status, curses.A_BOLD, w - 2)
        x = 1
        for group in HINTS:
            for key, label in group:
                key = self.g.get(key, key)
                self.put(h - 1, x, key, curses.A_BOLD)
                self.put(h - 1, x + len(key) + 1, label, curses.A_DIM)
                x += len(key) + len(label) + 3
            x += 2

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

    # ---- actions --------------------------------------------------------------------------------------------
    def enter(self):
        name, item = self.named(), self.selected()
        if name:
            at = self.pick(f'Move {name} ({self.map.pins[name].kind.name}) to', places(self.map, name),
                           self.map.pins[name].at)
            if at and at.endswith('/?'):
                pin_id = self.ask(f'{at[:-1]}')
                at = pin_id and at[:-1] + pin_id
            if at and at != self.map.pins[name].at:
                self.apply(assign(self.raw, name, at, self.map.pins[name].kind.name), f'{name} moved to {at}')
        elif item and self.focus == 'boards':
            board, pin_id, label, caps, _ = item
            if not caps:
                self.status = f'{board}/{pin_id} ({label}) can take no kind'
                return
            new = self.ask(f'Name for {board}/{pin_id}: ')
            if new in self.map.pins:
                self.status = f'{new} exists; Enter on it moves it'
            elif new:
                at = f'{board}/{pin_id}'
                kind = self.pick(f'Kind of {new} at {at}', kinds_for(caps))
                if kind:
                    self.apply(assign(self.raw, new, at, kind), f'{new} assigned to {at}')

    def rekind(self, name):
        pin = self.map.pins[name]
        kind = self.pick(f'Kind of {name}', kinds_for(pin.board.capabilities(pin.pin)), pin.kind.name)
        if kind and kind != pin.kind.name:
            self.apply(assign(self.raw, name, pin.at, kind), f'{name} is a {kind}')

    def edit(self, name):
        text = self.ask(f'{name} settings, KEY=VALUE: ', settings(self.map.pins[name]).strip())
        if text is not None:
            try:
                self.apply(configure(self.raw, name, text), f'{name} settings changed')
            except ValueError as error:
                self.status = str(error)

    def test(self, name):
        """Hold NAME, step it with the arrows until any other key, then safe and release."""
        try:
            held = claim.claim(self.map, [name])
        except Exception as error:                    # claim.Busy, or a driver that cannot reach the pin
            self.status = str(error)
            return
        pin, note = held[name], ''
        arrows = '←→' if self.utf else 'left/right'
        try:
            while True:
                self.status = (f'test {name} ({pin.spec.at}): {pin.value} {pin.kind.units}{note}'
                               f'  {arrows} 10, [ ] 1, any other key: safe')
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

    def loop(self):
        while True:
            self.draw()
            key = self.key()
            self.status = ''
            name = self.named()
            if key == 'q' and (not self.dirty or self.confirm('Quit without saving?')):
                return 0
            if key in ('\t', curses.KEY_BTAB):
                self.focus = 'pins' if self.focus == 'boards' else 'boards'
            elif key in (curses.KEY_UP, curses.KEY_DOWN, 'j'):
                self.row[self.focus] += -1 if key == curses.KEY_UP else 1
            elif key in ('\n', '\r', curses.KEY_ENTER):
                self.enter()
            elif key == 's':
                self.save()
            elif key in ('k', 'e', 'd', 't') and not name:
                self.status = 'no named pin here'
            elif key == 'k':
                self.rekind(name)
            elif key == 'e':
                self.edit(name)
            elif key == 'd' and self.confirm(f'Unassign {name}?'):
                self.apply(unassign(self.raw, name), f'{name} unassigned')
            elif key == 't':
                self.test(name)


def _cursor(visible):
    try:
        curses.curs_set(visible)
    except curses.error:                              # a terminal without cursor control, or none
        pass


def run(pin_map):
    """The pin screen on this terminal until q; the exit code."""
    os.environ.setdefault('ESCDELAY', '25')           # Esc cancels at once, not after curses' 1 s wait

    def main(window):
        _cursor(0)
        return Screen(window, pin_map, look.accent(), look.utf8()).loop()
    try:
        return curses.wrapper(main)
    except KeyboardInterrupt:
        return 130
