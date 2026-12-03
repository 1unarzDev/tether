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

    driver: linux                    # tether.drivers.<driver>
    header: J2                       # optional, shown by `tether board`
    open: false                      # true: any pin id, any capability (the virtual board)
    pins:
      '7':  {label: GPIO0_D0, pwm: {chip: /sys/devices/platform/x.pwm/pwm/pwmchip*, channel: 0}}
      '13': {label: GPIO3_D5, gpio: {bank: gpio3, line: 29}}
      '6':  {label: GND}             # no capability: drawn, never assignable

Where the map is: an explicit path, else $TETHER_MAP: pins.yaml paths separated by ':', root layer first, the
last one the robot's own (what `save` writes). A layer that does not exist is empty; its directory still counts
for boards. A tool that layers robot configs (astro) sets TETHER_MAP; tether knows nothing of how the layers are chosen.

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
CAPABILITIES = ('pwm', 'gpio', 'pixel')
PIN_KEYS = ('at', 'kind', 'timeout')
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
    spec = str(path) if path else os.environ.get('TETHER_MAP', '')
    if not spec:
        raise Error('no pin map: set TETHER_MAP (pins.yaml paths, root first) '
                    'or name a pins.yaml')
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
    pins: dict                 # pin id -> {label, pwm|gpio|pixel: address}
    options: dict              # the pins.yaml board entry minus type
    header: str = ''
    open: bool = False
    file: str = ''

    def spec(self, pin):
        if pin in self.pins:
            return self.pins[pin]
        if self.open:
            return {'label': pin, **{capability: {'id': pin} for capability in CAPABILITIES}}
        return None

    def capabilities(self, pin):
        return [c for c in CAPABILITIES if c in (self.spec(pin) or {})]


@dataclass
class Pin:
    name: str
    board: Board
    pin: str
    kind: object
    params: dict
    timeout: float = 0.0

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


def board_file(kind, files):
    """boards/KIND.yaml beside the nearest layer that has it, else this package's."""
    places = [Path(f).parent / 'boards' for f in reversed(files)] + [HERE / 'boards']
    for place in places:
        if (place / f'{kind}.yaml').is_file():
            return place / f'{kind}.yaml'
    raise Error(f'no board file {kind}.yaml in ' + ', '.join(str(p) for p in places))


def load(path=None):
    """The pin map (see layers()), checked; raises Error naming the file and key."""
    files = layers(path)
    if not any(f.is_file() for f in files):
        raise Error('no pin map: none of ' + ', '.join(str(f) for f in files) + ' exists')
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
    return out


def _board(name, entry, files, where):
    if not NAME.fullmatch(str(name)):
        raise Error(f'{where}: board name {name!r}: lower case letters, digits, _')
    if not isinstance(entry, dict) or not entry.get('type'):
        raise Error(f'{where}: boards.{name} needs a type (a board file name)')
    file = board_file(str(entry['type']), files)
    spec = read(file)
    if not spec.get('driver'):
        raise Error(f'{file}: needs driver')
    pins = {str(pin): dict(value or {}) for pin, value in (spec.get('pins') or {}).items()}
    return Board(name=name, type=str(entry['type']), driver=str(spec['driver']), pins=pins,
                 options={k: v for k, v in entry.items() if k != 'type'}, header=str(spec.get('header', '')),
                 open=bool(spec.get('open', False)), file=str(file))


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
    return Pin(name=name, board=board, pin=pin_id, kind=kind, params=params, timeout=float(timeout))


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
    timeout (not a kind setting) always stays."""
    if kind not in KINDS:
        raise Error(f'unknown kind {kind!r}: one of {", ".join(KINDS)}')
    raw = plain(raw)
    pins = raw['pins'] = raw.get('pins') or {}
    old = pins.get(name) or {}
    entry = {'at': at, 'kind': kind}
    entry.update({k: v for k, v in old.items()
                  if k not in ('at', 'kind') and (old.get('kind') == kind or k == 'timeout')})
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
    for group_name, group in list((raw.get('groups') or {}).items()):
        group['pins'] = [p for p in group.get('pins', []) if p != name]
        if group.get('power') == name:
            del group['power']
        if not group['pins']:
            del raw['groups'][group_name]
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
