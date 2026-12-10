"""tether: the pin map, kinds, the linux and virtual drivers, claims and group safety order."""

from pathlib import Path
import shutil
import subprocess
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tether import claim, kinds, pinmap  # noqa: E402
from tether.drivers import linux, virtual  # noqa: E402


@pytest.fixture(autouse=True)
def locks(tmp_path, monkeypatch):
    monkeypatch.setenv('TETHER_LOCKS', str(tmp_path / 'locks'))
    monkeypatch.delenv('TETHER_MAP', raising=False)
    virtual.LINES.clear()


def fake_chip(root, number, channel=0):
    pwm = root / f'pwmchip{number}' / f'pwm{channel}'
    pwm.mkdir(parents=True)
    for name in ('enable', 'duty_cycle', 'period', 'polarity'):
        (pwm / name).write_text('0', encoding='ascii')
    return root / f'pwmchip{number}'


def write_board(root, chips, gpio=None):
    lines = ['driver: linux', 'header: H', 'pins:']
    for number, chip in enumerate(chips, 1):
        lines.append(f"  '{number}': {{label: P{number}, pwm: {{chip: {chip}, channel: 0}}}}")
    if gpio:
        lines.append(f"  '9': {{label: EN, gpio: {{bank: {gpio}, line: 29}}}}")
    lines.append("  '10': {label: GND}")
    (root / 'boards').mkdir(exist_ok=True)
    (root / 'boards' / 'test-board.yaml').write_text('\n'.join(lines) + '\n')


def write_map(root, members=4, power=False, extra=''):
    pins = '\n'.join(f'  out{n}: {{at: main/{n}, kind: esc}}' for n in range(1, members + 1))
    if power:
        pins += '\n  power: {at: main/9, kind: switch}'
    names = ', '.join(f'out{n}' for n in range(1, members + 1))
    group = (f'groups:\n  drive: {{pins: [{names}]' + (', power: power}' if power else '}')) if members else ''
    (root / 'pins.yaml').write_text(f'boards:\n  main: {{type: test-board}}\npins:\n{pins}\n{extra}{group}\n')
    return pinmap.load(root / 'pins.yaml')


def four(tmp_path, power=False):
    chips = [fake_chip(tmp_path / 'sys', n) for n in range(4)]
    write_board(tmp_path, chips, gpio='/dev/gpiochip5' if power else None)
    return chips, write_map(tmp_path, power=power)


# Kinds

def test_esc_effort_matches_the_old_mixer_pulses():
    esc, p = kinds.KINDS['esc'], kinds.KINDS['esc'].params({}, 'x')
    for effort in (-1.2, -1, -0.37, 0, 0.001, 0.5, 1, 3):
        old = max(1100, min(1900, round(1500 + 400 * effort)))
        assert esc.effort(effort, p) == old
    assert esc.effort(0.5, dict(p, invert=True)) == 1300
    assert esc.primitive(1500, p) == (20_000_000, 1_500_000)


@pytest.mark.parametrize('value', [1099, 1901, float('nan'), True, '1500'])
def test_esc_refuses_out_of_range(value):
    esc = kinds.KINDS['esc']
    with pytest.raises(ValueError):
        esc.primitive(value, esc.params({}, 'x'))


def test_kind_parameters_are_checked():
    with pytest.raises(ValueError, match='unknown esc parameter'):
        kinds.KINDS['esc'].params({'centre': 1}, 'x')
    with pytest.raises(ValueError, match='does not fit one period'):
        kinds.KINDS['servo'].params({'frequency': 500}, 'x')
    with pytest.raises(ValueError, match='active'):
        kinds.KINDS['switch'].params({'active': 'up'}, 'x')
    sw = kinds.KINDS['switch']
    assert sw.primitive(True, sw.params({'active': 'low'}, 'x')) is False
    px = kinds.KINDS['pixel']
    p = px.params({'count': 2, 'order': 'grb'}, 'x')
    assert px.primitive([[1, 2, 3], [4, 5, 6]], p) == [[2, 1, 3], [5, 4, 6]]
    assert px.value(px.primitive([[1, 2, 3], [4, 5, 6]], p), p) == [[1, 2, 3], [4, 5, 6]]


# The pin map

def test_map_errors_name_the_pin_and_what_the_board_has(tmp_path):
    write_board(tmp_path, ['/x/pwmchip*'] * 2, gpio='gpio3')
    with pytest.raises(pinmap.Error, match=r'main/9 \(EN\) has no pwm for kind esc; it has gpio'):
        write_map(tmp_path, members=0, extra='  bad: {at: main/9, kind: esc}\n')


def test_map_refuses_a_shared_pin_and_a_double_group(tmp_path):
    write_board(tmp_path, ['/x/pwmchip*'] * 2)
    (tmp_path / 'pins.yaml').write_text(
        'boards: {main: {type: test-board}}\npins:\n  a: {at: main/1, kind: esc}\n  b: {at: main/1, kind: servo}\n')
    with pytest.raises(pinmap.Error, match='both at main/1'):
        pinmap.load(tmp_path / 'pins.yaml')
    (tmp_path / 'pins.yaml').write_text(
        'boards: {main: {type: test-board}}\npins:\n  a: {at: main/1, kind: esc}\n'
        'groups:\n  g: {pins: [a]}\n  h: {pins: [a]}\n')
    with pytest.raises(pinmap.Error, match='in groups g and h'):
        pinmap.load(tmp_path / 'pins.yaml')


def test_layers_put_a_sim_onto_the_virtual_board(tmp_path, monkeypatch):
    fleet, boat, sim = (tmp_path / n for n in ('fleet', 'boat', 'sim'))
    for d in (fleet, boat, sim):
        d.mkdir()
    write_board(fleet, ['/x/pwmchip*'])                  # fleet has boards/ but no pins.yaml: still searched
    (boat / 'pins.yaml').write_text('boards: {main: {type: test-board}}\npins:\n  out1: {at: main/1, kind: esc}\n')
    (sim / 'pins.yaml').write_text('boards: {main: {type: virtual}}\n')
    monkeypatch.setenv('TETHER_MAP', ':'.join(str(d / 'pins.yaml') for d in (fleet, boat, sim)))
    pins = pinmap.load()
    assert pins.boards['main'].driver == 'virtual' and pins.pins['out1'].at == 'main/1'
    assert str(pins.file) == str(sim / 'pins.yaml')
    held = claim.claim(pins, ['out1'])
    held['out1'].effort(0.25)
    assert virtual.LINES['main/1'].value == (20_000_000, 1_600_000)
    held.close()
    assert virtual.LINES == {}
    boat_only = pinmap.load(':'.join(str(d / 'pins.yaml') for d in (fleet, boat)))
    assert str(boat_only.boards['main'].file) == str(fleet / 'boards' / 'test-board.yaml')


def test_no_map_is_an_error_naming_the_variable(monkeypatch):
    with pytest.raises(pinmap.Error, match='TETHER_MAP'):
        pinmap.load()


def test_save_writes_only_the_last_layer(tmp_path):
    fleet, boat = tmp_path / 'fleet', tmp_path / 'boat'
    for d in (fleet, boat):
        d.mkdir()
    write_board(fleet, ['/x/pwmchip*'] * 2)
    (fleet / 'pins.yaml').write_text('boards: {main: {type: test-board}}\npins: {}\n')
    (boat / 'pins.yaml').write_text('# the boat\npins:\n  a: {at: main/1, kind: esc}\n')
    chain = f'{fleet / "pins.yaml"}:{boat / "pins.yaml"}'
    pins = pinmap.load(chain)
    raw = {'boards': {'main': {'type': 'test-board'}},
           'pins': {'a': {'at': 'main/2', 'kind': 'esc'}, 'b': {'at': 'main/1', 'kind': 'servo', 'min': 900}}}
    pinmap.save(pins, raw)
    text = (boat / 'pins.yaml').read_text()
    assert text.startswith('# the boat\npins:\n') and 'boards' not in text
    assert "b: {at: main/1, kind: servo, min: 900}" in text
    assert pinmap.load(chain).pins['b'].params['min'] == 900


def test_effort_round_trips_and_group_power(tmp_path):
    esc = kinds.KINDS['esc']
    for invert in (False, True):
        p = dict(esc.defaults, invert=invert)
        for effort in (-1.0, -0.3, 0.0, 0.42, 1.0):
            assert esc.effort_of(esc.effort(effort, p), p) == pytest.approx(effort, abs=0.003)
    (tmp_path / 'pins.yaml').write_text('boards: {main: {type: virtual}}\npins:\n  a: {at: main/1, kind: esc}\n'
                                        '  p: {at: main/2, kind: switch}\ngroups:\n  g: {pins: [a], power: p}\n')
    held = claim.claim(pinmap.load(tmp_path / 'pins.yaml'), ['g'])
    group = held.group('g')
    assert group.powered
    group.power.write(False)                         # what an e-stop does; safe() keeps power
    assert not group.powered
    held.close()


# The linux driver (ported from the thruster package's sysfs/gpiod tests)

def test_gpio_bank_resolves_independently_of_device_number(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, 'gpiod', None)
    for number, label in ((3, 'gpio1'), (5, 'gpio3')):
        chip = tmp_path / f'gpiochip{number}'
        chip.mkdir()
        (chip / 'label').write_text(label + '\n')
    assert linux.resolve_gpio_chip('gpio3', tmp_path) == '/dev/gpiochip5'
    with pytest.raises(FileNotFoundError):
        linux.resolve_gpio_chip('gpio4', tmp_path)
    assert linux.resolve_gpio_chip('/dev/gpiochip5', tmp_path) == '/dev/gpiochip5'


def test_gpio_bank_resolves_with_gpiod_when_sysfs_has_no_labels(tmp_path, monkeypatch):
    class Chip:
        def __init__(self, path):
            self.path = path

        def label(self):
            return {'/dev/gpiochip3': 'gpio3'}[self.path]

        def close(self):
            pass

    monkeypatch.setitem(sys.modules, 'gpiod', SimpleNamespace(Chip=Chip))
    monkeypatch.setattr(linux.glob, 'glob', lambda _pattern: ['/dev/gpiochip3'])
    assert linux.resolve_gpio_chip('gpio3', tmp_path) == '/dev/gpiochip3'


@pytest.mark.parametrize('version', [1, 2])
@pytest.mark.parametrize('active', ['high', 'low'])
def test_switch_polarity_and_release(tmp_path, monkeypatch, version, active):
    events = []

    class Request:
        def request(self, **kwargs):
            events.append(kwargs['default_vals'][0])

        def set_value(self, *args):
            if len(args) != version:
                raise TypeError('wrong API signature')
            events.append(args[-1])

        def release(self):
            events.append('release')

    class Chip:
        def __init__(self, path):
            assert path == '/dev/gpiochip5'

        def close(self):
            events.append('close')

        def get_line(self, offset):
            assert offset == 29
            return Request()

    if version == 2:
        def request_lines(self, **kwargs):
            events.append(kwargs['config'][29].output_value)
            return Request()
        Chip.request_lines = request_lines
    module = SimpleNamespace(Chip=Chip, LINE_REQ_DIR_OUT=3)
    if version == 2:
        module.LineSettings = SimpleNamespace
        module.line = SimpleNamespace(Value=SimpleNamespace(ACTIVE=1, INACTIVE=0),
                                      Direction=SimpleNamespace(OUTPUT=3))
    monkeypatch.setitem(sys.modules, 'gpiod', module)
    write_board(tmp_path, [], gpio='/dev/gpiochip5')
    pins = write_map(tmp_path, members=0, extra=f'  en: {{at: main/9, kind: switch, active: {active}}}\n')
    held = claim.claim(pins, ['en'])
    held['en'].write(True)
    held.close()
    held.close()
    high = active == 'high'
    assert events == [int(not high), int(high), int(not high), 'release', 'close']


def test_pwm_line_configures_period_duty_and_enable(tmp_path):
    chips, pins = four(tmp_path)
    held = claim.claim(pins, ['out1'])
    path = chips[0] / 'pwm0'
    assert (path / 'period').read_text() == '20000000'
    assert (path / 'duty_cycle').read_text() == '1500000'
    assert (path / 'polarity').read_text() == 'normal'
    assert (path / 'enable').read_text() == '1'
    held.close()


def test_stable_platform_glob_resolves_dynamic_chip_number(tmp_path):
    chip = fake_chip(tmp_path / 'dev0.pwm' / 'pwm', 17)
    assert linux.resolve_pwm_chip(tmp_path / 'dev0.pwm' / 'pwm' / 'pwmchip*') == chip


def test_group_neutralizes_on_close(tmp_path):
    chips, pins = four(tmp_path)
    held = claim.claim(pins, ['drive'])
    held.group('drive').write([1600, 1400, 1550, 1450])
    assert held.group('drive').read() == [1600, 1400, 1550, 1450]   # read back from duty_cycle
    held.close()
    for chip in chips:
        assert (chip / 'pwm0' / 'duty_cycle').read_text() == '1500000'
        assert (chip / 'pwm0' / 'enable').read_text() == '0'


def test_group_checks_every_value_before_writing_any(tmp_path):
    chips, pins = four(tmp_path)
    held = claim.claim(pins, ['drive'])
    with pytest.raises(ValueError):
        held.group('drive').write([1600, 1600, 1600, 2500])
    assert all((c / 'pwm0' / 'duty_cycle').read_text() == '1500000' for c in chips)
    held.close()


def test_close_disables_every_pin_after_one_neutral_failure(tmp_path, monkeypatch):
    chips, pins = four(tmp_path)
    held = claim.claim(pins, ['drive'])
    line = held['out1'].line

    def fail(_primitive):
        raise OSError('simulated duty-cycle failure')

    monkeypatch.setattr(line, 'write', fail)
    with pytest.raises(OSError, match='simulated duty-cycle failure'):
        held.close()
    for chip in chips:
        assert (chip / 'pwm0' / 'enable').read_text() == '0'


def test_close_unexports_only_channels_exported_here(tmp_path, monkeypatch):
    root = tmp_path / 'sys'
    chips = [fake_chip(root, 0)]          # pwm0 already exported, as by a boot service
    for number in range(1, 4):
        chips.append(root / f'pwmchip{number}')
        chips[-1].mkdir(parents=True)
    for chip in chips:
        (chip / 'unexport').write_text('')
    write = linux.PwmLine._write

    def export_creates_pwm(path, value):
        if path.name == 'export':
            fake_chip(path.parent.parent, int(path.parent.name[-1]))
        else:
            write(path, value)

    monkeypatch.setattr(linux.PwmLine, '_write', staticmethod(export_creates_pwm))
    write_board(tmp_path, chips)
    pins = write_map(tmp_path)
    held = claim.claim(pins, ['drive'])
    held.close(unexport=True)
    assert (chips[0] / 'unexport').read_text() == ''
    assert all((chip / 'unexport').read_text() == '0' for chip in chips[1:])
    (chips[1] / 'unexport').write_text('')
    held.close(unexport=True)            # idempotent: nothing is released twice
    assert (chips[1] / 'unexport').read_text() == ''


def test_failed_open_unexports_channels_it_exported(tmp_path, monkeypatch):
    chips = []
    for number in range(4):
        chip = tmp_path / 'sys' / f'pwmchip{number}'
        chip.mkdir(parents=True)
        chips.append(chip)

    def fake_write(path, value):
        path = Path(path)
        if path.name == 'export':
            channel = path.parent / f'pwm{value}'
            channel.mkdir()
            for name in ('enable', 'polarity', 'duty_cycle', 'period'):
                (channel / name).write_text('0')
        elif path.name == 'unexport':
            shutil.rmtree(path.parent / f'pwm{value}')
        elif path.name == 'enable' and path.parent.parent == chips[2]:
            raise PermissionError(13, 'Permission denied', str(path))
        else:
            path.write_text(str(value))

    monkeypatch.setattr(linux.PwmLine, '_write', staticmethod(fake_write))
    write_board(tmp_path, chips)
    pins = write_map(tmp_path)
    with pytest.raises(PermissionError):
        claim.claim(pins, ['drive'])
    assert not list((tmp_path / 'sys').glob('pwmchip*/pwm0'))
    assert not any(claim.holder(pins.pins[f'out{n}']) for n in range(1, 5))


def fake_gpiod(events, busy=False):
    """A libgpiod 2.x stand-in that logs the line request and every level set."""
    class Request:
        def set_value(self, offset, value):
            events.append(('power', value))

        def release(self):
            events.append(('release',))

    class Chip:
        def __init__(self, path):
            pass

        def request_lines(self, **kwargs):
            if busy:
                raise OSError(16, 'Device or resource busy')
            events.append(('request',))
            return Request()

        def close(self):
            pass

    return SimpleNamespace(Chip=Chip, LineSettings=SimpleNamespace,
                           line=SimpleNamespace(Value=SimpleNamespace(ACTIVE=1, INACTIVE=0),
                                                Direction=SimpleNamespace(OUTPUT=3)))


def logged(tmp_path, monkeypatch, events, busy=False):
    _, pins = four(tmp_path, power=True)
    write = linux.PwmLine._write

    def logged_write(path, value):
        events.append(('write', Path(path).name, str(value)))
        write(path, value)

    monkeypatch.setattr(linux.PwmLine, '_write', staticmethod(logged_write))
    monkeypatch.setitem(sys.modules, 'gpiod', fake_gpiod(events, busy))
    return pins


def test_busy_power_line_fails_open_before_any_pwm_write(tmp_path, monkeypatch):
    events = []
    pins = logged(tmp_path, monkeypatch, events, busy=True)
    with pytest.raises(OSError, match='busy'):
        claim.claim(pins, ['drive'])
    assert events == []


def test_group_opens_power_then_neutral_then_powers_on(tmp_path, monkeypatch):
    events = []
    pins = logged(tmp_path, monkeypatch, events)
    held = claim.claim(pins, ['drive'])
    assert events[0] == ('request',)
    assert events[-1] == ('power', 1)
    writes = events[1:-1]
    assert all(event[0] == 'write' for event in writes)
    assert [w[2] for w in writes if w[1] == 'duty_cycle'][1::2] == ['1500000'] * 4
    assert [w[2] for w in writes if w[1] == 'enable'][-1] == '1'
    events.clear()
    held.close()
    assert events[:2] == [('power', 0), ('release',)]        # power off first


def test_switch_heartbeat_flips_only_while_on(tmp_path, monkeypatch):
    events = []
    pins = logged(tmp_path, monkeypatch, events)
    held = claim.claim(pins, ['drive'])
    power = held.group('drive').power
    events.clear()
    power.beat()
    power.beat()
    assert events == [('power', 0), ('power', 1)] and power.value is True
    power.write(False)
    events.clear()
    power.beat()
    assert events == []
    held.close()


def test_a_second_claim_names_the_holder(tmp_path):
    _, pins = four(tmp_path)
    first = claim.claim(pins, ['out1'])
    assert 'out1' in claim.holder(pins.pins['out1'])
    with pytest.raises(claim.Busy, match=r'out1 \(main/1\) is held by \d+'):
        claim.claim(pins, ['out1'])
    first.close()
    assert claim.holder(pins.pins['out1']) is None
    claim.claim(pins, ['out1']).close()


# The pins command

def test_cli_set_unset_list_board_and_access(tmp_path, monkeypatch, capsys):
    from tether import cli
    chips, _ = four(tmp_path, power=True)
    monkeypatch.setenv('TETHER_MAP', str(tmp_path / 'pins.yaml'))
    assert cli.main(['set', 'gun', 'main/9', 'esc']) == 1                 # 9 is a gpio pin
    assert 'has no pwm for kind esc; it has gpio' in capsys.readouterr().err
    assert cli.main(['unset', 'power']) == 0
    assert cli.main(['set', 'gun', 'main/9', 'switch', 'active=low', 'timeout=0.5']) == 0
    out = capsys.readouterr().out
    assert 'gun' in out and 'active=low timeout=0.5' in out
    assert 'power' not in (tmp_path / 'pins.yaml').read_text()
    assert cli.main(['board']) == 0
    board = capsys.readouterr().out
    assert ['9', 'EN', 'gpio', 'gun'] in [line.split() for line in board.split('\n')]
    assert ['10', 'GND', '-'] in [line.split() for line in board.split('\n')]
    assert cli.main(['access', 'list']) == 0
    lines = capsys.readouterr().out.split('\n')
    assert f'pwm {chips[0]} 0' in lines and 'gpio /dev/gpiochip5' in lines



@pytest.mark.parametrize('args, lines', [
    (['list', '--choices'], ['out1\tesc at main/1, group drive', 'power\tswitch at main/9, group drive']),
    (['list', '--choices', '--groups'], ['drive\tgroup of out1, out2, out3, out4, power power']),
    (['board', '--choices'], ['main\ttest-board (linux)']),
    (['board', '--choices', '--kind', 'switch'], []),                          # 9 is the only gpio pin, taken
    (['board', '--choices', '--kind', 'switch', '--moving', 'power'], ['main/9\tEN, can gpio, power is here now']),
])
def test_cli_choices_are_one_value_tab_about_per_line(tmp_path, monkeypatch, capsys, args, lines):
    from tether import cli
    four(tmp_path, power=True)
    monkeypatch.setenv('TETHER_MAP', str(tmp_path / 'pins.yaml'))
    assert cli.main(args) == 0
    out = capsys.readouterr().out.splitlines()
    assert set(lines) <= set(out) and all('\t' in line for line in out) and bool(out) == bool(lines)

def test_cli_test_holds_then_releases_safe(tmp_path, monkeypatch, capsys):
    from tether import cli
    chips, _ = four(tmp_path)
    monkeypatch.setenv('TETHER_MAP', str(tmp_path / 'pins.yaml'))
    seen = []
    monkeypatch.setattr(cli.time, 'sleep', lambda s: seen.append((chips[1] / 'pwm0' / 'duty_cycle').read_text()))
    assert cli.main(['test', 'out2', '1700', '1']) == 0
    assert seen == ['1700000']
    assert (chips[1] / 'pwm0' / 'duty_cycle').read_text() == '1500000'
    assert (chips[1] / 'pwm0' / 'enable').read_text() == '0'


# Setting up: the catalog, init, detection, scan

def test_init_starts_a_map_from_the_catalog_and_shows_it(tmp_path, monkeypatch, capsys):
    from tether import cli
    monkeypatch.setenv('TETHER_MAP', str(tmp_path / 'robot' / 'pins.yaml'))
    monkeypatch.setattr(pinmap, 'detect', lambda *a, **k: [])
    assert cli.main(['init', 'odroid-m2']) == 0
    assert cli.main(['init', 'pico', '--as', 'io', 'port=/dev/ttyACM0']) == 0
    out = capsys.readouterr().out
    assert 'io  Raspberry Pi Pico (serial)' in out and ' 1 ▪ ▪ 2 ' in out              # drawn as on the board
    assert "io:   {type: pico, port: /dev/ttyACM0}" in (tmp_path / 'robot' / 'pins.yaml').read_text()
    assert cli.main(['init', 'pico']) == 1                                              # a second board needs --as
    assert '--as NAME' in capsys.readouterr().err


def test_detect_by_model_or_usb_serial_name():
    found = pinmap.detect(found='Hardkernel ODROID-M2', ports=['/dev/serial/by-id/usb-Raspberry_Pi_Pico_E6-if00'])
    assert ('odroid-m2', '') in found and ('pico', '/dev/serial/by-id/usb-Raspberry_Pi_Pico_E6-if00') in found
    assert pinmap.detect(found='Some Laptop', ports=[]) == []


def test_pins_on_one_pwm_clock_need_one_frequency(tmp_path):
    (tmp_path / 'pins.yaml').write_text('boards: {io: {type: pico}}\npins:\n  tilt: {at: io/1, kind: servo}\n'
                                        '  fan: {at: io/2, kind: pwm}\n')            # GP0 and GP1: slice 0
    with pytest.raises(pinmap.Error, match='share pwm clock slice0 .* one frequency, not 50 and 1000 Hz'):
        pinmap.load(tmp_path / 'pins.yaml')
    (tmp_path / 'pins.yaml').write_text('boards: {io: {type: pico}}\npins:\n  tilt: {at: io/1, kind: servo}\n'
                                        '  fan: {at: io/4, kind: pwm}\n')            # GP2: slice 1
    assert pinmap.load(tmp_path / 'pins.yaml').pins['fan'].board.title == 'Raspberry Pi Pico'


def test_check_says_how_to_fix(tmp_path, monkeypatch, capsys):
    from tether import cli
    (tmp_path / 'pins.yaml').write_text('boards: {main: {type: odroid-m2}, io: {type: pico}}\npins:\n'
                                        '  fl: {at: main/7, kind: esc}\n  gun: {at: io/4, kind: switch}\n')
    monkeypatch.setenv('TETHER_MAP', str(tmp_path / 'pins.yaml'))
    assert cli.main(['check']) == 1
    out = capsys.readouterr().out
    assert 'enable overlay pwm7m0, then reboot' in out and "no tether driver 'serial' yet" in out


def test_scan_drafts_a_board_file_that_loads(tmp_path):
    from tether import cli
    device = tmp_path / 'devices' / 'platform' / 'x.pwm' / 'pwm' / 'pwmchip3'
    device.mkdir(parents=True)
    (device / 'npwm').write_text('2\n')
    (tmp_path / 'class').mkdir()
    (tmp_path / 'class' / 'pwmchip3').symlink_to(device)
    found = linux.scan(pwm_root=tmp_path / 'class', gpio_root=tmp_path / 'none')
    assert found['pwm'] == [(f'{device.parent}/pwmchip*', 0), (f'{device.parent}/pwmchip*', 1)]
    (tmp_path / 'boards').mkdir()
    (tmp_path / 'boards' / 'new.yaml').write_text(cli.draft(found, 'New Board'))
    (tmp_path / 'pins.yaml').write_text('boards: {main: {type: new}}\npins:\n  a: {at: main/pwm1, kind: esc}\n')
    assert pinmap.load(tmp_path / 'pins.yaml').pins['a'].address['channel'] == 1


# Pin electrics: routing, reserved pads, logic levels, rest and boot

ROUTED = """driver: virtual
volts: 3.3
headers:
  H: {layout: dual, count: 6, volts: 1.8}
pins:
  '1': {label: A, pwm: {controller: pwm7, route: pwm7m0}}
  '2': {label: B, pwm: {controller: pwm7, route: pwm7m1}, gpio: {line: 2}}
  '3': {label: C, also: [uart2_tx], reserved: the debug console, gpio: {line: 3}}
  '4': {label: D, volts: 3.3, boot: high at power-on selects recovery, gpio: {line: 4}}
  '5': {label: E, rest: floating, gpio: {line: 5}}
  '9': {label: F, gpio: {line: 9}}
"""


def routed_map(tmp_path, pins):
    (tmp_path / 'boards').mkdir(exist_ok=True)
    (tmp_path / 'boards' / 'routed.yaml').write_text(ROUTED)
    (tmp_path / 'pins.yaml').write_text('boards: {m: {type: routed}}\npins:\n' + pins)
    return pinmap.load(tmp_path / 'pins.yaml')


def test_a_routable_pwm_controller_drives_one_pad(tmp_path):
    from tether import screen
    with pytest.raises(pinmap.Error, match='both need pwm7 channel 0 .*pwm7m0 and pwm7m1.* one pad at a time'):
        routed_map(tmp_path, '  a: {at: m/1, kind: esc}\n  b: {at: m/2, kind: esc}\n')
    pins = routed_map(tmp_path, '  a: {at: m/1, kind: esc}\n')
    assert ('m', '2') not in screen.eligible(pins, 'pwm', frequency=50.0)
    assert ('m', '2') in screen.eligible(pins, 'pwm', moving='a', frequency=50.0)      # a may move there
    assert screen.why(pins, ('m', '2')) == 'its pwm controller pwm7 is routed to m/1 (a)'


def test_a_reserved_pad_is_drawn_but_never_assigned(tmp_path):
    from tether import screen
    with pytest.raises(pinmap.Error, match='m/3 is reserved: the debug console'):
        routed_map(tmp_path, '  x: {at: m/3, kind: switch}\n')
    pins = routed_map(tmp_path, '')
    assert ('m', '3') not in screen.eligible(pins, 'gpio') and 'reserved' in screen.why(pins, ('m', '3'))


def test_logic_level_comes_from_the_pin_then_its_header_then_the_board(tmp_path):
    board = routed_map(tmp_path, '').boards['m']
    assert (board.volts_of('4'), board.volts_of('5'), board.volts_of('99')) == (3.3, 1.8, 3.3)


def test_warnings_ask_for_a_safe_rest_level_and_flag_boot_pins_and_low_logic(tmp_path):
    pins = routed_map(tmp_path, '  gun: {at: m/5, kind: switch}\n  lamp: {at: m/9, kind: switch}\n'
                                '  pump: {at: m/4, kind: switch, rest: high}\n'
                                '  valve: {at: m/2, kind: switch, active: low, rest: high}\n'
                                'groups:\n  g: {pins: [lamp], power: gun}\n')
    found = {(name, why) for name, why, _ in pinmap.warnings(pins)}
    assert ('gun', 'floats until a program claims it (powers g); it may switch on at boot') in found
    assert ('lamp', 'nothing records what holds it before a program claims it') in found
    assert ('pump', 'rests high = on until a program claims it') in found
    assert ('pump', 'boot pin: high at power-on selects recovery') in found
    assert ('gun', '1.8 V logic') in found and ('lamp', '1.8 V logic') not in found   # 9 is off the header
    assert not any(n == 'valve' and 'rests' in w for n, w in found)


def test_a_virtual_board_is_shared_by_every_program_on_the_host(tmp_path, monkeypatch):
    """What one program puts on a virtual pin another reads (a sim's relay); claims stay exclusive."""
    (tmp_path / 'pins.yaml').write_text('boards: {main: {type: virtual}}\npins:\n  out1: {at: main/1, kind: esc}\n')
    monkeypatch.setenv('TETHER_MAP', str(tmp_path / 'pins.yaml'))
    pins = pinmap.load()
    assert virtual.peek('main/1') is None
    held = claim.claim(pins, ['out1'])
    held['out1'].write(1600)
    other = subprocess.run([sys.executable, '-c', 'from tether.drivers import virtual; r = virtual.peek("main/1");'
                            'print(r["value"], r["held"], r["name"])'],
                           capture_output=True, text=True, check=True,
                           cwd=Path(__file__).resolve().parents[1])
    assert other.stdout.split() == ['(20000000,', '1600000)', 'True', 'out1']
    second = subprocess.run([sys.executable, '-c', 'from tether import claim, pinmap; claim.claim(pinmap.load(), ["out1"])'],
                            capture_output=True, text=True, cwd=Path(__file__).resolve().parents[1])
    assert second.returncode and 'held by' in second.stderr
    held.close()
    record = virtual.peek('main/1')
    assert record['value'] == (20_000_000, 1_500_000) and record['held'] is False    # safe, then released
