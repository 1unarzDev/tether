"""The pin map: every named pin of a robot, from its pins.yaml over board files.

pins.yaml (one file, or layers of it merged root first: a fleet's, then a robot's, then a simulator's):

    boards:
      main: {type: some-board}            # board file boards/some-board.yaml; other keys go to the driver
    pins:
      thruster_fl: {at: main/7, kind: esc}                    # kind parameters override kinds.py defaults
      power:       {at: main/13, kind: switch, active: high}
      gun:         {at: main/16, kind: switch, timeout: 1.0}  # timeout: an owner without commands goes safe
    groups:
      thrusters: {pins: [thruster_fl], power: power}          # power: on last, off first
    rate: 20                                                  # Hz of /pins/state (default 20)

A board file says what each physical pin can do and how its driver reaches it:

    title: Some Board                # shown; match: model strings `tether init` recognises the board by
    match: [Some Board Rev 1]
    driver: linux                    # tether.drivers.<driver>
    headers:                         # how the pins sit, so tools draw them as on the board (optional)
      J2: {layout: dual, count: 40}  # dual: odd left, even right; dip: down the left, up the right;
                                     # single: one column; rows: [[a, b], [c], ...] any arrangement;
                                     # prefix: put before each number (several headers)
    volts: 3.3                       # logic level of every pin (a header's or a pin's own volts win)
    open: false                      # true: any pin id, any capability (the virtual board)
    pins:
      '7':  {label: GPIO0_D0, pwm: {chip: /sys/devices/platform/x.pwm/pwm/pwmchip*, controller: pwm7,
             route: pwm7m0}}         # route: the overlay (pin mux) that puts the controller on this pad
      '8':  {label: GPIO0_B5, also: [uart2_tx], reserved: the debug console}   # reserved: never assignable
      '13': {label: GPIO3_D5, rest: low, gpio: {bank: gpio3, line: 29}}    # rest: the pad at reset (pulled)
      '16': {label: GPIO1_A0, boot: pulled low at power-on selects eMMC boot, gpio: {bank: gpio1, line: 0}}
      '6':  {label: GND}             # no capability: drawn, never assignable

Pin keys besides capabilities: label, note, volts, also (its other functions), reserved (why it is not free),
boot (what driving it at power-on does), rest (low, high or floating: the level before any program claims it).

A capability's address is the driver's business, except ``clock``: pins whose pwm addresses share a clock (a
microcontroller's PWM slice, one PWM expander chip) must run at one frequency; and ``controller`` (with
``channel``): a PWM output an SBC can route to several pads, one at a time, so two pins cannot both use it.
Loading checks both. In pins.yaml a pin's ``rest`` says what its wiring holds it at before a program claims it
(an external pull resistor), over the board's.

Where the map is: an explicit path, else $TETHER_MAP: pins.yaml paths separated by ':', root layer first, the
last one the robot's own (what `save` and `tether init` write), else ./pins.yaml. A layer that does not exist is
empty; its directory still counts for boards. A tool that layers robot configs (astro, from a profile chain) sets
TETHER_MAP; tether knows nothing of how the layers are chosen.

Layers merge mapping by mapping, key by key; lists and scalars replace. YAML is strict: no duplicate keys,
anchors, aliases or merge keys. Board files are found in boards/ beside each layer (nearest first), then in this
package's boards/.
"""

from dataclasses import dataclass, field
import os
from pathlib import Path
import re

import yaml

from tether.kinds import KINDS

HERE = Path(__file__).resolve().parent
NAME = re.compile(r'[a-z][a-z0-9_]*')
CAPABILITIES = ('pwm', 'gpio', 'pixel', 'adc')
PIN_SPEC = ('label', 'note', 'volts', 'also', 'reserved', 'boot', 'rest') + CAPABILITIES
RESTS = ('low', 'high', 'floating')
BOARD_KEYS = ('title', 'match', 'driver', 'headers', 'header', 'open', 'pins', 'volts')
LAYOUTS = ('dual', 'dip', 'single', 'rows')
PIN_KEYS = ('at', 'kind', 'timeout', 'rest')
DEFAULT_RATE = 20.0


class Error(ValueError):
    pass


class _Strict(getattr(yaml, 'CSafeLoader', yaml.SafeLoader)):
    """Safe YAML that refuses duplicate keys and merge keys (anchors and aliases are refused before)."""

    def construct_mapping(self, node, deep=False):
        seen = set()
        for key, _ in node.value:
            if key.tag == 'tag:yaml.org,2002:merge':
                raise Error(f'{self.name}:{key.start_mark.line + 1}: merge keys are not allowed')
            name = self.construct_object(key, deep=True)
            if name in seen:
                raise Error(f'{self.name}:{key.start_mark.line + 1}: duplicate key {name!r}')
            seen.add(name)
        return super().construct_mapping(node, deep=True)


_Strict.add_constructor('tag:yaml.org,2002:map', _Strict.construct_mapping)


def read(path):
    """A YAML mapping from PATH ({} for an empty file), strictly; Error names the file and line."""
    text = Path(path).read_text()
    try:
        for event in yaml.parse(text):
            if isinstance(event, yaml.AliasEvent) or getattr(event, 'anchor', None):
                raise Error(f'{path}:{event.start_mark.line + 1}: anchors and aliases are not allowed')
        loader = _Strict(text)
        loader.name = str(path)
        try:
            data = loader.get_single_data()
        finally:
            loader.dispose()
    except yaml.YAMLError as error:
        raise Error(f'{path}: {error}') from None
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise Error(f'{path}: expected a mapping')
    return data


def merge(base, over):
    """OVER on BASE: mappings key by key, everything else replaced."""
    out = dict(base)
    for key, value in over.items():
        out[key] = merge(out[key], value) if isinstance(value, dict) and isinstance(out.get(key), dict) else value
    return out


def layers(path=None):
    """The pins.yaml layers, root first: PATH (a file, a directory holding pins.yaml, or a ':' list), else
    $TETHER_MAP."""
    spec = str(path) if path else os.environ.get('TETHER_MAP', '') or 'pins.yaml'

    out = []
    for part in spec.split(os.pathsep):
        if part:
            part = Path(part).expanduser()
            out.append(part / 'pins.yaml' if part.is_dir() else part)
    return out


def _merged(files):
    raw = {}
    for file in files:
        if file.is_file():
            raw = merge(raw, read(file))
    return raw


@dataclass
class Board:
    name: str
    type: str
    driver: str
    pins: dict                 # pin id -> {label, note, pwm|gpio|pixel|adc: address}
    options: dict              # the pins.yaml board entry minus type
    header: str = ''
    open: bool = False
    file: str = ''
    title: str = ''
    headers: dict = field(default_factory=dict)  # header name -> [(left id, right id or None)], as on the board
    volts: float = None                          # the board's logic level, when its file says
    header_volts: dict = field(default_factory=dict)

    def volts_of(self, pin):
        """The logic level of PIN: its own volts, else its header's, else the board's (None: not recorded)."""
        spec = self.pins.get(pin) or {}
        if 'volts' in spec:
            return spec['volts']
        header = next((h for h, rows in self.headers.items() for row in rows if pin in row), None)
        return self.header_volts.get(header, self.volts)

    def others(self):
        """Pin ids of the board file that no header places, in file order."""
        placed = {i for rows in self.headers.values() for row in rows for i in row}
        return [p for p in self.pins if p not in placed]

    def spec(self, pin):
        if pin in self.pins:
            return self.pins[pin]
        if self.open:
            return {'label': pin, **{capability: {'id': pin} for capability in CAPABILITIES}}
        return None

    def capabilities(self, pin):
        """What PIN can be assigned to do (nothing while reserved)."""
        spec = self.spec(pin) or {}
        return [] if spec.get('reserved') else [c for c in CAPABILITIES if c in spec]


@dataclass
class Pin:
    name: str
    board: Board
    pin: str
    kind: object
    params: dict
    timeout: float = 0.0
    rest: str = ''             # low, high or floating before any program claims it; '' when not recorded

    @property
    def at(self):
        return f'{self.board.name}/{self.pin}'

    @property
    def address(self):
        return self.board.spec(self.pin)[self.kind.capability]

    @property
    def label(self):
        return str(self.board.spec(self.pin).get('label', ''))


@dataclass
class Group:
    name: str
    pins: list
    power: str = None


@dataclass
class PinMap:
    boards: dict = field(default_factory=dict)
    pins: dict = field(default_factory=dict)
    groups: dict = field(default_factory=dict)
    rate: float = DEFAULT_RATE
    layers: list = field(default_factory=list)   # the pins.yaml layers, root first
    file: Path = None                            # the robot's own layer, the file save() writes
    raw: dict = field(default_factory=dict)      # the merged pins.yaml as loaded

    def group_of(self, name):
        return next((g for g in self.groups.values() if name in g.pins or name == g.power), None)

    def holders(self):
        """board/pin -> pin name, for every assigned pin."""
        return {pin.at: name for name, pin in self.pins.items()}


def board_places(files):
    """Where board files are looked for: boards/ beside each layer, nearest first, then this package's."""
    return [Path(f).parent / 'boards' for f in reversed(list(files))] + [HERE / 'boards']


def catalog(files=()):
    """{type: (file, title, match strings)} of every board file a map with these layers can use (nearest wins)."""
    out = {}
    for place in board_places(files):
        for file in sorted(place.glob('*.yaml')) if place.is_dir() else ():
            if file.stem not in out:
                try:
                    spec = read(file)
                except Error:
                    continue
                match = spec.get('match') or []
                out[file.stem] = (file, str(spec.get('title') or file.stem), [str(m) for m in match])
    return out


def model():
    """This machine's board model as the kernel reports it (device tree), or ''."""
    for path in ('/proc/device-tree/model', '/sys/firmware/devicetree/base/model'):
        try:
            return Path(path).read_bytes().rstrip(b'\0').decode(errors='replace').strip()
        except OSError:
            pass
    return ''


def detect(files=(), found=None, ports=None):
    """[(board type, port or '')] of the catalog that are here: a match string in this machine's model (FOUND: a
    model to test), or in the name of a USB serial device (/dev/serial/by-id; PORTS: names to test), for a board
    reached over USB such as a microcontroller."""
    found = model() if found is None else found
    if ports is None:
        by_id = Path('/dev/serial/by-id')
        ports = sorted(str(p) for p in by_id.iterdir()) if by_id.is_dir() else []
    out = []
    for kind, (_, _, match) in catalog(files).items():
        if found and any(m in found for m in match):
            out.append((kind, ''))
        out += [(kind, port) for port in ports if any(m in Path(port).name for m in match)]
    return out


def board_file(kind, files):
    """boards/KIND.yaml beside the nearest layer that has it, else this package's."""
    places = board_places(files)
    for place in places:
        if (place / f'{kind}.yaml').is_file():
            return place / f'{kind}.yaml'
    raise Error(f'no board file {kind}.yaml in ' + ', '.join(str(p) for p in places))


def load(path=None, empty=False):
    """The pin map (see layers()), checked; raises Error naming the file and key. EMPTY: no file yet is an empty
    map (what `tether init` starts from)."""
    files = layers(path)
    if not empty and not any(f.is_file() for f in files):
        raise Error('no pin map: none of ' + ', '.join(str(f) for f in files) + ' exists; '
                    '`tether init` starts one (TETHER_MAP names where; else ./pins.yaml)')
    return build(_merged(files), files, files[-1])


def build(raw, files=(), file=None):
    where = str(file or 'pins.yaml')
    unknown = sorted(set(raw) - {'boards', 'pins', 'groups', 'rate'})
    if unknown:
        raise Error(f'{where}: unknown key {unknown[0]!r} (boards, pins, groups, rate)')
    out = PinMap(layers=[Path(f) for f in files], file=Path(file) if file else None, raw=raw)
    out.rate = float(raw.get('rate', DEFAULT_RATE))
    if not out.rate > 0:
        raise Error(f'{where}: rate must be positive')
    for name, entry in (raw.get('boards') or {}).items():
        out.boards[name] = _board(name, entry, out.layers, where)
    used = {}
    for name, entry in (raw.get('pins') or {}).items():
        pin = _pin(name, entry, out.boards, where)
        if pin.at in used:
            raise Error(f'{where}: pins {used[pin.at]} and {name} are both at {pin.at}')
        used[pin.at] = name
        out.pins[name] = pin
    member_of = {}
    for name, entry in (raw.get('groups') or {}).items():
        out.groups[name] = group = _group(name, entry, out.pins, where)
        for pin in group.pins + ([group.power] if group.power else []):
            if pin in member_of:
                raise Error(f'{where}: pin {pin} is in groups {member_of[pin]} and {name}')
            member_of[pin] = name
    _clocks(out, where)
    _controllers(out, where)
    return out


def controller_of(pin_map, board, pin_id, capability='pwm'):
    """(board, controller, channel) of a pad's pwm address when its file names a controller, else None."""
    address = pin_map.boards[board].spec(pin_id).get(capability) if pin_map.boards[board].spec(pin_id) else None
    if isinstance(address, dict) and 'controller' in address:
        return board, str(address['controller']), str(address.get('channel', 0))
    return None


def _controllers(pin_map, where):
    """A routable PWM output drives one pad at a time."""
    seen = {}
    for name, pin in pin_map.pins.items():
        key = controller_of(pin_map, pin.board.name, pin.pin, pin.kind.capability) \
            if pin.kind.capability == 'pwm' else None
        if key in seen:
            other = pin_map.pins[seen[key]]
            routes = [str(p.board.spec(p.pin)['pwm'].get('route', '?')) for p in (other, pin)]
            raise Error(f'{where}: {other.name} ({other.at}) and {name} ({pin.at}) both need {key[1]} channel '
                        f'{key[2]} (routes {routes[0]} and {routes[1]}); it drives one pad at a time, so move one '
                        'to a pad of another controller')
        if key:
            seen[key] = name


def _clocks(pin_map, where):
    """Pins on one pwm clock of a board run at one frequency."""
    seen = {}
    for name, pin in pin_map.pins.items():
        address = pin.board.spec(pin.pin).get(pin.kind.capability)
        if not isinstance(address, dict) or 'clock' not in address or 'frequency' not in pin.params:
            continue
        key = (pin.board.name, str(address['clock']))
        if key in seen and pin_map.pins[seen[key]].params['frequency'] != pin.params['frequency']:
            other = pin_map.pins[seen[key]]
            raise Error(f'{where}: {other.name} ({other.at}) and {name} ({pin.at}) share pwm clock {key[1]} of '
                        f'{pin.board.type}, so they need one frequency, not {other.params["frequency"]:g} and '
                        f'{pin.params["frequency"]:g} Hz; move one to a pin on another clock')
        seen.setdefault(key, name)


def _board(name, entry, files, where):
    if not NAME.fullmatch(str(name)):
        raise Error(f'{where}: board name {name!r}: lower case letters, digits, _')
    if not isinstance(entry, dict) or not entry.get('type'):
        raise Error(f'{where}: boards.{name} needs a type (a board file name)')
    file = board_file(str(entry['type']), files)
    spec = read(file)
    unknown = sorted(set(spec) - set(BOARD_KEYS))
    if unknown:
        raise Error(f'{file}: unknown key {unknown[0]!r} ({", ".join(BOARD_KEYS)})')
    if not spec.get('driver'):
        raise Error(f'{file}: needs driver')
    pins = {str(pin): dict(value or {}) for pin, value in (spec.get('pins') or {}).items()}
    for pin, value in pins.items():
        bad = sorted(set(value) - set(PIN_SPEC))
        if bad:
            raise Error(f'{file}: pin {pin}: unknown key {bad[0]!r} ({", ".join(PIN_SPEC)})')
        _electrics(f'{file}: pin {pin}', value)
    _volts(f'{file}: volts', spec.get('volts'))
    headers = {str(h): _layout(file, str(h), value) for h, value in (spec.get('headers') or {}).items()}
    header_volts = {str(h): _volts(f'{file}: headers.{h}.volts', (v or {}).get('volts'))
                    for h, v in (spec.get('headers') or {}).items() if (v or {}).get('volts') is not None}
    return Board(name=name, type=str(entry['type']), driver=str(spec['driver']), pins=pins,
                 options={k: v for k, v in entry.items() if k != 'type'},
                 header=str(spec.get('header', '')) or ', '.join(headers), open=bool(spec.get('open', False)),
                 file=str(file), title=str(spec.get('title') or entry['type']), headers=headers,
                 volts=spec.get('volts'), header_volts=header_volts)


def _volts(where, value):
    if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 < value < 50):
        raise Error(f'{where}: volts is the logic level, e.g. 3.3 or 1.8')
    return value


def _electrics(where, spec):
    """The keys of a board pin besides its capabilities, checked."""
    _volts(where, spec.get('volts'))
    if 'also' in spec and not (isinstance(spec['also'], list) and all(isinstance(a, str) for a in spec['also'])):
        raise Error(f'{where}: also is a list of the pin\'s other functions, e.g. [uart2_tx, i2c1_sda]')
    for key in ('reserved', 'boot', 'note', 'label'):
        if key in spec and not isinstance(spec[key], (str, int, float)):
            raise Error(f'{where}: {key} is text')
    if 'rest' in spec and spec['rest'] not in RESTS:
        raise Error(f'{where}: rest is one of {", ".join(RESTS)}')


def _layout(file, header, spec):
    """[(left id, right id or None)] of a header, row by row as the board has them."""
    here = f'{file}: headers.{header}'
    layout = (spec or {}).get('layout', 'dual')
    if layout not in LAYOUTS:
        raise Error(f'{here}: layout {layout!r} is not one of {", ".join(LAYOUTS)}')
    if layout == 'rows':
        rows = spec.get('rows')
        if not isinstance(rows, list) or not all(isinstance(r, list) and 1 <= len(r) <= 2 for r in rows):
            raise Error(f'{here}: rows is a list of [left] or [left, right] pin ids')
        return [(None if r[0] is None else str(r[0]), None if len(r) < 2 or r[1] is None else str(r[1]))
                for r in rows]
    count, prefix = spec.get('count'), str(spec.get('prefix', ''))
    if isinstance(count, bool) or not isinstance(count, int) or count < 1 or (layout != 'single' and count % 2):
        raise Error(f'{here}: count is the number of pins (even for {layout})')
    pid = lambda i: f'{prefix}{i}'                                    # noqa: E731
    if layout == 'dual':
        return [(pid(i), pid(i + 1)) for i in range(1, count, 2)]
    if layout == 'dip':
        return [(pid(i), pid(count + 1 - i)) for i in range(1, count // 2 + 1)]
    return [(pid(i), None) for i in range(1, count + 1)]


def _pin(name, entry, boards, where):
    here = f'{where}: pins.{name}'
    if not NAME.fullmatch(str(name)):
        raise Error(f'{here}: a pin name is lower case letters, digits and _ (it becomes /pins/{name})')
    if not isinstance(entry, dict) or 'at' not in entry or 'kind' not in entry:
        raise Error(f'{here}: needs at (BOARD/PIN) and kind ({", ".join(KINDS)})')
    board_name, _, pin_id = str(entry['at']).partition('/')
    if board_name not in boards:
        raise Error(f'{here}: no board {board_name!r} (boards: {", ".join(boards) or "none"})')
    board = boards[board_name]
    if board.spec(pin_id) is None:
        raise Error(f'{here}: {board.type} has no pin {pin_id!r}')
    kind = KINDS.get(entry['kind'])
    if kind is None:
        raise Error(f'{here}: unknown kind {entry["kind"]!r} ({", ".join(KINDS)})')
    if board.spec(pin_id).get('reserved'):
        raise Error(f'{here}: {board.name}/{pin_id} is reserved: {board.spec(pin_id)["reserved"]}')
    rest = entry.get('rest', '')
    if rest and rest not in RESTS:
        raise Error(f'{here}: rest is one of {", ".join(RESTS)} (what the wiring holds it at before a program '
                    'claims it)')
    if kind.capability not in board.capabilities(pin_id):
        has = ', '.join(board.capabilities(pin_id)) or 'nothing'
        raise Error(f'{here}: {board.name}/{pin_id} ({board.spec(pin_id).get("label", "")}) has no '
                    f'{kind.capability} for kind {kind.name}; it has {has}')
    timeout = entry.get('timeout', 0.0) or 0.0
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout < 0:
        raise Error(f'{here}: timeout must be seconds >= 0')
    try:
        params = kind.params({k: v for k, v in entry.items() if k not in PIN_KEYS}, here)
    except ValueError as error:
        raise Error(str(error)) from None
    return Pin(name=name, board=board, pin=pin_id, kind=kind, params=params, timeout=float(timeout),
               rest=str(rest or board.spec(pin_id).get('rest', '')))


def _group(name, entry, pins, where):
    here = f'{where}: groups.{name}'
    if not NAME.fullmatch(str(name)) or name in pins:
        raise Error(f'{here}: a group name is lower case letters, digits and _, and not a pin name')
    if not isinstance(entry, dict) or not isinstance(entry.get('pins'), list) or not entry['pins']:
        raise Error(f'{here}: needs pins: [NAME, ...]')
    unknown = sorted(set(entry) - {'pins', 'power'})
    if unknown:
        raise Error(f'{here}: unknown key {unknown[0]!r} (pins, power)')
    members = [str(p) for p in entry['pins']]
    for pin in members + ([entry['power']] if entry.get('power') else []):
        if pin not in pins:
            raise Error(f'{here}: no pin {pin!r}')
    if len(set(members)) != len(members):
        raise Error(f'{here}: a pin is listed twice')
    power = entry.get('power')
    if power and (pins[power].kind.name != 'switch' or power in members):
        raise Error(f'{here}: power {power} must be a switch pin outside pins')
    return Group(name=name, pins=members, power=power)


# Warnings: what loads fine but deserves a look before wiring or powering up.

def safe_level(pin):
    """The physical level a switch's safe value is ('high' or 'low')."""
    on = bool(pin.params['safe'])
    return 'high' if on == (pin.params['active'] == 'high') else 'low'


def warnings(pin_map, name=None):
    """[(pin or board name, problem, fix)] for every pin (or NAME's): a switch that rests away from its safe level
    before a program claims it (or nobody recorded where it rests), a boot-strap pad, a logic level not recorded or
    below 3.3 V."""
    out, boards = [], set()
    for pin_name, pin in pin_map.pins.items():
        if name and pin_name != name:
            continue
        spec = pin.board.spec(pin.pin) or {}
        group = pin_map.group_of(pin_name)
        role = f' (powers {group.name})' if group and group.power == pin_name else ''
        if pin.kind.name == 'switch':
            safe = safe_level(pin)
            if not pin.rest:
                out.append((pin_name, f'nothing records what holds it before a program claims it{role}',
                            f'check the wiring, then rest=low|high|floating (safe is {safe})'))
            elif pin.rest == 'floating':
                out.append((pin_name, f'floats until a program claims it{role}; it may switch on at boot',
                            f'a pull-{"down" if safe == "low" else "up"} resistor to {safe}, then rest={safe}'))
            elif pin.rest != safe:
                out.append((pin_name, f'rests {pin.rest} = on until a program claims it{role}',
                            f'a pull-{"down" if safe == "low" else "up"} resistor stronger than the pad, or '
                            f'active={"low" if pin.params["active"] == "high" else "high"} wiring'))
        if spec.get('boot'):
            out.append((pin_name, f'boot pin: {spec["boot"]}', 'keep what it drives from pulling it at power-on'))
        volts = pin.board.volts_of(pin.pin)
        if volts is None and not pin.board.open and pin.board.name not in boards:
            boards.add(pin.board.name)
            out.append((pin.board.name, f'{pin.board.type}: logic level not recorded',
                        f'add volts to {Path(pin.board.file).name} from the board\'s pinout'))
        elif volts is not None and volts < 3.3:
            out.append((pin_name, f'{volts:g} V logic', 'check what it drives switches at that level, else a '
                        'level shifter'))
    return out


# Editing: pure changes of a raw pins.yaml mapping (the CLI and the screen share them; build() checks the result).

def plain(value):
    """VALUE as plain dicts and lists (the loader's line-tracking mappings do not dump)."""
    if isinstance(value, dict):
        return {k: plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [plain(v) for v in value]
    return value


def parse(text):
    """A setting typed as text: YAML scalars, and on/off for a switch."""
    value = yaml.safe_load(text)
    return {'on': True, 'off': False}.get(value, value) if isinstance(value, str) else value


def assign(raw, name, at, kind):
    """RAW with pin NAME at AT as KIND (added, moved or re-kinded). Its settings stay while the kind does; its
    timeout and rest (not kind settings) always stay."""
    if kind not in KINDS:
        raise Error(f'unknown kind {kind!r}: one of {", ".join(KINDS)}')
    raw = plain(raw)
    pins = raw['pins'] = raw.get('pins') or {}
    old = pins.get(name) or {}
    entry = {'at': at, 'kind': kind}
    entry.update({k: v for k, v in old.items()
                  if k not in ('at', 'kind') and (old.get('kind') == kind or k in ('timeout', 'rest'))})
    pins[name] = entry
    return raw


def configure(raw, name, pairs, replace=False):
    """RAW with KEY=VALUE PAIRS set on pin NAME (REPLACE: instead of its other settings)."""
    raw = plain(raw)
    entry = raw['pins'][name]
    if replace:
        entry = raw['pins'][name] = {k: entry[k] for k in ('at', 'kind')}
    for pair in pairs:
        key, eq, value = pair.partition('=')
        if not eq or not key:
            raise Error(f'{pair!r}: expected KEY=VALUE')
        try:
            entry[key] = parse(value)
        except yaml.YAMLError:
            raise Error(f'{pair!r}: not a value') from None
    return raw


def unassign(raw, name):
    """RAW without pin NAME, removed from its group too (a group left empty goes)."""
    raw = plain(raw)
    if name not in (raw.get('pins') or {}):
        raise Error(f'no pin {name}')
    del raw['pins'][name]
    return unassign_group(raw, name)


def regroup(raw, name, group, role='pin'):
    """RAW with pin NAME moved into GROUP as a member (ROLE pin, appended) or its power (ROLE power); GROUP None
    takes it out of any group. A group left without members goes."""
    raw = unassign_group(plain(raw), name)
    if group:
        groups = raw['groups'] = raw.get('groups') or {}
        entry = groups.setdefault(group, {'pins': []})
        if role == 'power':
            entry['power'] = name
        else:
            entry['pins'] = list(entry.get('pins') or []) + [name]
    return raw


def unassign_group(raw, name):
    for group_name, group in list((raw.get('groups') or {}).items()):
        group['pins'] = [p for p in group.get('pins', []) if p != name]
        if group.get('power') == name:
            del group['power']
        if not group['pins']:
            del raw['groups'][group_name]
    return raw


def add_board(raw, name, kind, options=None):
    """RAW with board NAME of type KIND (a board file); refuses a name in use."""
    raw = plain(raw)
    boards = raw['boards'] = raw.get('boards') or {}
    if name in boards:
        raise Error(f'board {name} exists ({boards[name].get("type")}); name the new one with --as NAME')
    boards[name] = {'type': kind, **(options or {})}
    return raw


# Saving: the vessel's own layer is what differs from its parents; one flow mapping per pin keeps it readable.

def own_layer(merged, parents):
    """The keys of MERGED that PARENTS (the parent layers merged) do not already give."""
    out = {}
    for key, value in merged.items():
        if key not in parents:
            out[key] = value
        elif isinstance(value, dict) and isinstance(parents[key], dict):
            inner = own_layer(value, parents[key])
            if inner:
                out[key] = inner
        elif value != parents[key]:
            out[key] = value
    for key in parents:
        if key not in merged:
            raise Error(f'{key} comes from a lower layer of the pin map and cannot be removed here')
    return out


def _flow(value):
    return yaml.safe_dump(value, default_flow_style=True, sort_keys=False, width=1_000_000).strip()


def dump(layer, header=''):
    lines = [header.rstrip('\n')] if header.strip() else []
    for section in ('boards', 'pins', 'groups'):
        entries = layer.get(section)
        if entries is None:
            continue
        lines.append(f'{section}:' + (' {}' if not entries else ''))
        width = max((len(str(n)) for n in entries), default=0) + 1
        for name, entry in entries.items():
            lines.append(f'  {(str(name) + ":").ljust(width)} {_flow(entry)}')
    if 'rate' in layer:
        lines.append(f'rate: {_flow(layer["rate"])}')
    return '\n'.join(lines) + '\n'


def save(pin_map, raw):
    """Write RAW (the whole merged pins.yaml wanted) as the vessel's own layer, after checking it builds."""
    raw = plain(raw)
    built = build(raw, pin_map.layers, pin_map.file)
    parents = _merged(pin_map.layers[:-1])
    layer = own_layer(raw, parents)
    file = pin_map.file
    header = ''
    if file.is_file():
        for line in file.read_text().splitlines(keepends=True):
            if not line.startswith('#'):
                break
            header += line
    text = dump(layer, header)
    file.write_text(text)
    built.raw = raw
    return built
