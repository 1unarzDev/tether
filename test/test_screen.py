"""tether.screen: the pure rows and edits, and the screen drawn and driven on a fake window (no terminal)."""

import curses
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tether import claim, kinds, pinmap, screen  # noqa: E402
from tether.drivers import virtual  # noqa: E402

BOARD = """driver: linux
header: H
pins:
  '1':  {label: P1, pwm: {chip: /nonexistent/pwmchip*, channel: 0}}
  '2':  {label: P2, pwm: {chip: /nonexistent/pwmchip*, channel: 1}}
  '9':  {label: EN, gpio: {bank: gpio0, line: 1}}
  '10': {label: GND}
"""
MAP = """# kept header
boards:
  main: {type: test-board}
  sim:  {type: virtual}
pins:
  out1:  {at: main/1, kind: esc, invert: true}
  power: {at: main/9, kind: switch}
  gun:   {at: sim/4, kind: switch, timeout: 1.0}
  dim:   {at: sim/5, kind: pwm}
groups:
  drive: {pins: [out1], power: power}
"""


@pytest.fixture(autouse=True)
def locks(tmp_path, monkeypatch):
    monkeypatch.setenv('TETHER_LOCKS', str(tmp_path / 'locks'))
    virtual.LINES.clear()


@pytest.fixture
def pins(tmp_path):
    (tmp_path / 'boards').mkdir()
    (tmp_path / 'boards' / 'test-board.yaml').write_text(BOARD)
    (tmp_path / 'pins.yaml').write_text(MAP)
    return pinmap.load(tmp_path / 'pins.yaml')


class Window:
    """Enough of a curses window: what was written where, and keys fed from a list."""

    def __init__(self, keys=(), h=24, w=120):
        self.keys, self.h, self.w, self.cells = list(keys), h, w, {}

    def getmaxyx(self):
        return self.h, self.w

    def erase(self):
        self.cells = {}

    def addstr(self, y, x, text, attr=0):
        assert 0 <= y < self.h and 0 <= x and x + len(text) <= self.w, (y, x, text)
        self.cells[(y, x)] = (text, attr)

    def move(self, y, x):
        pass

    def clearok(self, flag):
        pass

    def get_wch(self):
        return self.keys.pop(0)

    def line(self, y):
        cells = [' '] * self.w
        for (row, x), (t, _a) in sorted(self.cells.items()):
            if row == y:
                cells[x:x + len(t)] = t
        return ''.join(cells).rstrip()

    def text(self):
        return '\n'.join(self.line(y) for y in range(self.h))

    def attr_of(self, word):
        return next(a for (t, a) in self.cells.values() if word in t)


def ui(pins, keys=(), **size):
    return screen.Screen(Window(keys, **size), pins, accent=curses.A_UNDERLINE, holder=lambda pin: None)


# Pure

def test_board_rows_list_physical_pins_in_file_order_and_open_boards_only_assigned(pins):
    rows = screen.board_rows(pins)
    assert [(r[0], r[1]) for r in rows] == [('main', None), ('main', '1'), ('main', '2'), ('main', '9'),
                                            ('main', '10'), ('sim', None), ('sim', '4'), ('sim', '5')]
    assert rows[1] == ('main', '1', 'P1', ['pwm'], 'out1')
    assert rows[4] == ('main', '10', 'GND', [], '')
    assert rows[0][2] == 'test-board (linux, H)'


def test_pin_rows_show_group_role_holder_and_non_default_settings(pins):
    rows = {r[0]: r for r in screen.pin_rows(pins, holder=lambda pin: None)}
    assert rows['out1'] == ('out1', 'main/1', 'esc', 'drive', '-', 'invert=True')
    assert rows['power'][3] == 'drive (power)'
    assert rows['gun'][5] == 'timeout=1'


def test_kinds_and_places_fit_capabilities(pins):
    assert [k for k, _ in screen.kinds_for(['gpio'])] == ['switch']
    assert [k for k, _ in screen.kinds_for(['pwm'])] == ['esc', 'servo', 'pwm']
    assert [at for at, _ in screen.places(pins, 'out1')] == ['main/1', 'main/2', 'sim/?']
    assert [at for at, _ in screen.places(pins, 'power')] == ['main/9', 'sim/?']


def test_edits_of_raw_leave_the_original_alone(pins):
    raw = pins.raw
    moved = screen.assign(raw, 'out1', 'main/2', 'esc')
    assert moved['pins']['out1'] == {'at': 'main/2', 'kind': 'esc', 'invert': True}
    assert raw['pins']['out1']['at'] == 'main/1'
    rekinded = screen.assign(raw, 'gun', 'sim/4', 'esc')
    assert rekinded['pins']['gun'] == {'at': 'sim/4', 'kind': 'esc', 'timeout': 1.0}
    gone = screen.unassign(raw, 'out1')
    assert 'out1' not in gone['pins'] and 'drive' not in gone['groups']
    assert screen.configure(raw, 'out1', 'min=1000 invert=off')['pins']['out1'] == \
        {'at': 'main/1', 'kind': 'esc', 'min': 1000, 'invert': False}
    with pytest.raises(ValueError, match='expected KEY=VALUE'):
        screen.configure(raw, 'out1', 'min')


def test_steps_clamp_to_the_kind():
    esc = kinds.KINDS['esc']
    p = esc.params({}, 'x')
    assert screen.step(esc, p, 1500, 10) == 1510
    assert screen.step(esc, p, 1895, 10) == 1900
    duty = kinds.KINDS['pwm']
    assert screen.step(duty, duty.params({}, 'x'), 0.0, -10) == 0.0
    assert screen.step(duty, duty.params({}, 'x'), 0.5, 10) == 0.55
    assert screen.step(kinds.KINDS['switch'], {}, False, 1) is True
    assert screen.step(kinds.KINDS['pixel'], {}, [], 1) is None


# Drawing

def test_draw_shows_both_panes_with_assigned_free_and_dead_pins_styled(pins):
    s = ui(pins)
    s.draw()
    win = s.window
    text = win.text()
    assert str(pins.file) in win.line(0)
    for word in ('Boards', 'Named pins', 'test-board (linux, H)', 'GND', 'drive (power)', 'invert=True'):
        assert word in text
    assert win.attr_of('P2') == 0                              # free and capable: plain
    assert win.attr_of('GND') == curses.A_DIM                  # can do nothing: dim
    assert win.attr_of('EN') == curses.A_UNDERLINE             # assigned: the accent
    assert win.attr_of('P1') & curses.A_BOLD                   # the cursor row: bold, behind the marker
    assert '›' in win.line(3) and 'save' in win.line(win.h - 1)
    assert win.line(2).index('SETTINGS') == win.line(3).index('invert=True')   # settings line up


@pytest.mark.parametrize('h,w', [(3, 10), (8, 40), (12, 50), (30, 200)])
def test_draw_clips_to_any_size(pins, h, w):
    ui(pins, h=h, w=w).draw()                                  # Window asserts every write fits


def test_ascii_has_no_unicode(pins):
    s = screen.Screen(Window(), pins, utf=False, holder=lambda pin: None)
    s.draw()
    assert s.window.text().isascii() and '>' in s.window.text()


# Keys

def test_assign_a_free_pin_then_save(pins):
    down = curses.KEY_DOWN
    s = ui(pins, [down, '\n', *'aux', '\n', down, '\n', 's', 'q'])   # P2: name aux, kind servo
    assert s.loop() == 0
    assert s.map.pins['aux'].kind.name == 'servo' and s.map.pins['aux'].at == 'main/2'
    saved = pins.file.read_text()
    assert saved.startswith('# kept header') and 'aux:' in saved and 'servo' in saved


def test_move_kind_and_settings_from_the_pin_pane(pins):
    down = curses.KEY_DOWN
    s = ui(pins, ['\t', '\n', down, '\n',                      # out1 -> main/2
                  'e', *' min=1000', '\n',                     # settings
                  down, down, down, 'k', down, '\n'])         # dim (pwm, current) -> the next kind, pixel
    with pytest.raises(IndexError):                            # keys run out: the loop is still going
        s.loop()
    assert s.map.pins['out1'].at == 'main/2'
    assert s.map.pins['out1'].params['min'] == 1000
    assert s.map.pins['dim'].kind.name == 'pixel' and s.dirty


def test_a_bad_edit_keeps_the_old_state_and_says_why(pins):
    s = ui(pins, ['\t', 'e', *' max=99999', '\n'])
    with pytest.raises(IndexError):
        s.loop()
    assert 'does not fit one period' in s.status and s.map.pins['out1'].params['max'] == 1900
    assert not s.dirty


def test_unassign_asks_and_quit_asks_when_unsaved(pins):
    s = ui(pins, ['\t', 'd', 'n', 'd', 'y', 'q', 'n'])
    with pytest.raises(IndexError):
        s.loop()
    assert 'out1' not in s.map.pins and 'drive' not in s.map.groups
    assert ui(pins, ['\t', 'd', 'y', 'q', 'y']).loop() == 0
    assert 'out1:' in pins.file.read_text()                     # quit without saving wrote nothing


def test_test_steps_a_pin_live_and_leaves_it_safe(pins, monkeypatch):
    lines, make = [], virtual.line
    monkeypatch.setattr(virtual, 'line', lambda *a: lines.append(make(*a)) or lines[-1])
    right = curses.KEY_RIGHT
    s = ui(pins, ['\t', curses.KEY_DOWN, curses.KEY_DOWN, curses.KEY_DOWN, 't', right, right, '['])
    with pytest.raises(IndexError):
        s.loop()
    period = lines[0].writes[0][0]
    duties = [duty / period for _, duty in lines[0].writes]
    assert duties == pytest.approx([0, 0.05, 0.1, 0.095, 0])   # safe, right, right, [, safe again
    assert virtual.LINES == {}


def test_test_closes_safe_on_any_other_key(pins):
    s = ui(pins, ['\t', curses.KEY_DOWN, curses.KEY_DOWN, 't', curses.KEY_RIGHT, 'x'])   # gun: toggle on
    with pytest.raises(IndexError):
        s.loop()
    assert 'sim/4' not in virtual.LINES and s.status == 'gun: safe and released'


def test_a_held_pin_is_a_status_line_not_a_traceback(pins):
    held = claim.claim(pins, ['gun'])
    try:
        s = ui(pins, ['\t', curses.KEY_DOWN, curses.KEY_DOWN, 't'])
        with pytest.raises(IndexError):
            s.loop()
        assert 'held by' in s.status
    finally:
        held.close()
