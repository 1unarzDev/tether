"""tether.screen: the pure rows and edits, and the screen drawn and driven on a fake window (no terminal)."""

import curses
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tether import claim, diagram, kinds, pinmap, screen  # noqa: E402
from tether.drivers import virtual  # noqa: E402

BOARD = """title: Test Board
driver: linux
headers:
  H: {layout: dual, count: 10}
pins:
  '1':  {label: P1, pwm: {chip: /nonexistent/pwmchip*, channel: 0, clock: c0}}
  '2':  {label: P2, pwm: {chip: /nonexistent/pwmchip*, channel: 1, clock: c0}}
  '3':  {label: P3, note: overlay x, pwm: {chip: /nonexistent/pwmchip*, channel: 2}}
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
DOWN, ENTER = curses.KEY_DOWN, '\n'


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

def test_the_diagram_draws_pins_as_the_header_has_them(pins):
    lines = diagram.text(pins).split('\n')
    assert lines[2].split() == ['out1', 'esc', 'P1', '1', '●', '○', '2', 'P2']                  # odd left, even right, names outside
    assert ['power', 'switch', 'EN', '9', '●', '▪', '10', 'GND'] in [line.split() for line in lines]
    assert any(line.strip() == '5 · · 6' for line in lines)               # not described: drawn, not pickable
    assert ['●', '4', 'switch', 'gun'] in [line.split() for line in lines]   # an open board: one column
    assert 'drive: out1; power power' in lines and diagram.LEGEND[True] in lines
    assert diagram.text(pins, utf=False).isascii()


def test_a_dip_header_numbers_down_the_left_and_up_the_right(tmp_path):
    (tmp_path / 'boards').mkdir()
    (tmp_path / 'boards' / 'chip.yaml').write_text('driver: virtual\nheaders:\n  e: {layout: dip, count: 6}\n')
    (tmp_path / 'pins.yaml').write_text('boards: {m: {type: chip}}\n')
    board = pinmap.load(tmp_path / 'pins.yaml').boards['m']
    assert board.headers['e'] == [('1', '6'), ('2', '5'), ('3', '4')]


def test_where_a_pin_can_go_fits_capability_freedom_and_shared_clocks(pins):
    servo = screen.eligible(pins, 'pwm', frequency=50.0)
    assert {('main', '2'), ('main', '3'), ('sim', None)} == servo        # main/1 taken; 2 shares out1's clock
    assert ('main', '2') not in screen.eligible(pins, 'pwm', frequency=1000.0)   # a duty pin would change it
    assert ('main', '1') in screen.eligible(pins, 'pwm', moving='out1', frequency=50.0)
    assert screen.eligible(pins, 'gpio') == {('sim', None)}               # EN is power's; GND has nothing
    kinds_listed = dict(screen.kind_choices(pins))
    assert set(kinds_listed) == set(kinds.KINDS) and 'any pin' in kinds_listed['esc']


def test_find_by_number_name_or_label(pins):
    assert screen.find(pins, '3', 'main') == ('main', '3')
    assert screen.find(pins, 'gun') == ('sim', '4')
    assert screen.find(pins, 'en') == ('main', '9')


def test_steps_clamp_to_the_kind():
    esc, duty = kinds.KINDS['esc'], kinds.KINDS['pwm']
    p = esc.params({}, 'x')
    assert screen.step(esc, p, 1895, 10) == 1900 and screen.step(esc, p, 1500, -1) == 1499
    assert screen.step(esc, p, 1500, 0) is None                          # Space does not toggle a pulse
    assert screen.step(duty, duty.params({}, 'x'), 0.5, 10) == 0.55
    assert screen.step(kinds.KINDS['switch'], {}, False, 0) is True


def test_regroup_moves_a_pin_between_groups(pins):
    raw = pinmap.regroup(pins.raw, 'gun', 'guns')
    assert raw['groups']['guns'] == {'pins': ['gun']} and pins.raw['groups'].get('guns') is None
    raw = pinmap.regroup(raw, 'out1', None)
    assert 'drive' not in raw['groups']                                  # left without members: gone


# Drawing

def test_draw_shows_the_diagram_names_and_the_pin_here(pins):
    s = ui(pins)
    s.draw()
    win = s.window
    assert str(pins.file) in win.line(0) and 'Named pins' in win.text()
    assert 'main/1 · P1 · can pwm · out1: esc invert=True · group drive' in win.text()
    assert win.attr_of('GND') == curses.A_DIM                             # power and ground: dim
    assert win.attr_of('gun') & curses.A_UNDERLINE                        # wired names: the accent
    assert '›' in win.text() and 'save' in win.line(win.h - 1)


@pytest.mark.parametrize('h,w', [(3, 10), (8, 40), (12, 50), (30, 200)])
def test_draw_clips_to_any_size(pins, h, w):
    ui(pins, h=h, w=w).draw()                                  # Window asserts every write fits


def test_ascii_has_no_unicode(pins):
    s = screen.Screen(Window(), pins, utf=False, holder=lambda pin: None)
    s.draw()
    assert s.window.text().isascii() and '>' in s.window.text()


# Keys

def test_add_asks_name_and_kind_then_offers_only_pins_that_fit(pins):
    s = ui(pins, ['a', *'aux', ENTER, DOWN, ENTER,            # aux, a servo
                  DOWN, ENTER, 's', 'q'])                     # main/2 offered first; down skips 4 to 3
    assert s.loop() == 0
    assert s.map.pins['aux'].kind.name == 'servo' and s.map.pins['aux'].at == 'main/3'
    saved = pins.file.read_text()
    assert saved.startswith('# kept header') and 'aux:' in saved and 'servo' in saved


def test_enter_moves_a_wired_pin_and_digits_jump(pins):
    s = ui(pins, [ENTER, '3', ENTER, 'e', *' min=1000', ENTER, '9'])
    with pytest.raises(IndexError):                            # keys run out: the loop is still going
        s.loop()
    assert s.map.pins['out1'].at == 'main/3' and s.map.pins['out1'].params['min'] == 1000
    assert s.cursor == ('main', '9') and s.dirty


def test_a_bad_edit_keeps_the_old_state_and_says_why(pins):
    s = ui(pins, ['e', *' max=99999', ENTER])
    with pytest.raises(IndexError):
        s.loop()
    assert 'does not fit one period' in s.status and s.map.pins['out1'].params['max'] == 1900
    assert not s.dirty


def test_remove_asks_and_quit_asks_when_unsaved(pins):
    s = ui(pins, ['d', 'n', 'd', 'y', 'q', 'n'])
    with pytest.raises(IndexError):
        s.loop()
    assert 'out1' not in s.map.pins and 'drive' not in s.map.groups
    assert ui(pins, ['d', 'y', 'q', 'y']).loop() == 0
    assert 'out1:' in pins.file.read_text()                     # quit without saving wrote nothing


def test_group_a_pin_into_a_new_group(pins):
    s = ui(pins, ['/', *'gun', ENTER, 'g', DOWN, ENTER, *'guns', ENTER, ENTER])
    with pytest.raises(IndexError):
        s.loop()
    assert s.map.groups['guns'].pins == ['gun']


def test_test_steps_a_pin_live_and_leaves_it_safe(pins, monkeypatch):
    lines, make = [], virtual.line
    monkeypatch.setattr(virtual, 'line', lambda *a: lines.append(make(*a)) or lines[-1])
    right = curses.KEY_RIGHT
    s = ui(pins, ['/', *'dim', ENTER, 't', right, right, '['])
    with pytest.raises(IndexError):
        s.loop()
    period = lines[0].writes[0][0]
    duties = [duty / period for _, duty in lines[0].writes]
    assert duties == pytest.approx([0, 0.05, 0.1, 0.095, 0])   # safe, right, right, [, safe again
    assert virtual.LINES == {}


def test_space_toggles_a_switch_and_any_other_key_puts_it_safe(pins):
    s = ui(pins, ['/', *'gun', ENTER, 't', ' ', 'x'])
    with pytest.raises(IndexError):
        s.loop()
    assert 'sim/4' not in virtual.LINES and s.status == 'gun: safe and released'


def test_a_held_pin_is_a_status_line_not_a_traceback(pins):
    held = claim.claim(pins, ['gun'])
    try:
        s = ui(pins, ['/', *'gun', ENTER, 't'])
        with pytest.raises(IndexError):
            s.loop()
        assert 'held by' in s.status
    finally:
        held.close()
