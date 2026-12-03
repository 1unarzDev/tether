"""The pin diagram: every board drawn the way its headers sit, each name written beside the pin it is wired to,
like the pinout card that comes with a board. Pure (lines of styled text), so `tether show` prints it and the
pin screen draws it with a cursor.

A header with a layout in its board file is drawn row by row as on the board (two columns, or one); pins no
header places, and boards without layouts, are listed one per line. An open board (the virtual one) shows the
pins assigned on it and takes any other id.
"""

from dataclasses import dataclass

from tether import pinmap

GLYPHS = {True: {'assigned': '●', 'free': '○', 'fixed': '▪', 'unknown': '·', 'left': '›', 'right': '‹'},
          False: {'assigned': '@', 'free': 'o', 'fixed': '#', 'unknown': '.', 'left': '>', 'right': '<'}}
LEGEND = {True: '● wired  ○ free  ▪ power/ground  · not described',
          False: '@ wired  o free  # power/ground  . not described'}


@dataclass(frozen=True)
class Cell:
    board: str
    pin: str          # None for an open board's "another pin id" line
    label: str
    state: str        # assigned, free (can take a kind), fixed (power, ground), unknown (not in the board file)
    name: str = ''    # the named pin wired here
    kind: str = ''
    note: str = ''
    capabilities: tuple = ()
    volts: float = None
    route: str = ''       # the overlay that puts a routable pwm controller on this pad
    also: tuple = ()      # the pad's other functions
    reserved: str = ''
    boot: str = ''
    rest: str = ''

    @property
    def at(self):
        return f'{self.board}/{self.pin}'


def cell(pin_map, board, pin_id, holders=None):
    holders = pin_map.holders() if holders is None else holders
    name = holders.get(f'{board.name}/{pin_id}', '')
    spec = board.spec(pin_id) if (pin_id in board.pins or board.open) else None
    caps = tuple(board.capabilities(pin_id)) if spec else ()
    state = 'assigned' if name else 'unknown' if spec is None else 'free' if caps else 'fixed'
    label = str((spec or {}).get('label', '')) if not (board.open and pin_id not in board.pins) else ''
    spec = spec or {}
    pwm = spec.get('pwm') if isinstance(spec.get('pwm'), dict) else {}
    rest = pin_map.pins[name].rest if name else str(spec.get('rest', ''))
    return Cell(board.name, pin_id, label, state, name, pin_map.pins[name].kind.name if name else '',
                str(spec.get('note', '')), caps, board.volts_of(pin_id), str(pwm.get('route', '')),
                tuple(spec.get('also') or ()), str(spec.get('reserved', '')), str(spec.get('boot', '')), rest)


def rows(pin_map):
    """[(type, value)]: ('title', board), ('header', name), ('pair', (left Cell, right Cell or None)),
    ('single', Cell), ('open', Cell with pin None), board by board."""
    holders, out = pin_map.holders(), []
    for board in pin_map.boards.values():
        out.append(('title', board))
        for header, layout in board.headers.items():
            out.append(('header', header))
            for left, right in layout:
                out.append(('pair', (cell(pin_map, board, left, holders) if left else None,
                                     cell(pin_map, board, right, holders) if right else None)))
        extra = board.others()
        if board.open:
            extra += [at.split('/', 1)[1] for at in holders if at.split('/', 1)[0] == board.name
                      and at.split('/', 1)[1] not in board.pins]
        if extra and board.headers:
            out.append(('header', 'other pins'))
        out += [('single', cell(pin_map, board, pin_id, holders)) for pin_id in extra]
        if board.open:
            out.append(('open', Cell(board.name, None, 'any other pin id', 'free', capabilities=('any',))))
    return out


def cells(pin_map):
    """Every Cell in drawing order (what a cursor steps through)."""
    out = []
    for kind, value in rows(pin_map):
        if kind == 'pair':
            out += [c for c in value if c is not None]
        elif kind in ('single', 'open'):
            out.append(value)
    return out


def render(pin_map, cursor=None, eligible=None, utf=True):
    """[[(text, style, Cell or None)]], one list per line. CURSOR: the (board, pin) selected; ELIGIBLE: a set of
    (board, pin) that may be picked now (the rest drawn dim), or None. Styles: title, header, name, kind, label,
    id, assigned, free, fixed, unknown, mark, dim; a selected cell's parts end in '+sel'."""
    g, table = GLYPHS[bool(utf)], rows(pin_map)
    every = [c for c in cells(pin_map) if c.pin is not None]       # the open line sizes nothing
    width = {key: max([len(getattr(c, key) or '') for c in every] + [0]) for key in ('name', 'kind', 'label')}
    width['pin'] = max([len(c.pin or '') for c in every] + [0])
    lines = []

    def parts(c, side):
        if c is None:
            blank = width['name'] + width['kind'] + width['label'] + width['pin'] + 6
            return [(' ' * blank, '', None)]
        chosen = cursor == (c.board, c.pin)
        faded = eligible is not None and (c.board, c.pin) not in eligible
        def style(s):                                           # noqa: E306
            return 'dim' if faded else s + ('+sel' if chosen else '')
        glyph = (g[c.state], style(c.state), c)
        name = (c.name.rjust(width['name']) if side == 'left' else c.name.ljust(width['name']), style('name'), c)
        kind = (c.kind.ljust(width['kind']), style('kind'), c)
        label = (c.label.rjust(width['label']) if side == 'left' else c.label.ljust(width['label']),
                 style('label' if c.state != 'fixed' else 'fixed'), c)
        pin = ((c.pin or '').rjust(width['pin']) if side == 'left' else (c.pin or '').ljust(width['pin']),
               style('id'), c)
        mark = (g[side] if chosen else ' ', 'mark', c)
        space = (' ', '', c)
        if side == 'left':
            return [mark, space, name, space, kind, space, label, space, pin, space, glyph]
        return [glyph, space, pin, space, label, space, kind, space, name, space, mark]

    indent = width['name'] + width['kind'] + width['label'] + width['pin'] + 6
    header_volts, board = {}, None
    for kind, value in table:
        if kind == 'title':
            board = value
        elif kind == 'header' and board is not None:
            rows_ = board.headers.get(value) or [(None, None)]
            first = next((p for row in rows_ for p in row if p), None)
            header_volts[value] = board.volts_of(first) if first else board.volts
    for kind, value in table:
        if kind == 'title':
            board = value
            about = board.title + (f' ({board.driver})' if board.driver != 'virtual' else '')
            lines.append([(f'{board.name}', 'title', None), (f'  {about}', 'header', None)])
        elif kind == 'header':
            lines.append([(' ' * (indent - len(value) - 1) + value, 'header', None)])
            volts = header_volts.get(value)
            if volts is not None:
                lines[-1].append((f'   {volts:g} V logic', 'header', None))
        elif kind == 'pair':
            left, right = value
            lines.append(parts(left, 'left') + [(' ', '', None)] +
                         (parts(right, 'right') if right else []))
        elif kind == 'single':
            lines.append([(' ' * indent, '', None)] + parts(value, 'right'))
        else:                                                   # open: any other id
            chosen = cursor == (value.board, None)
            faded = eligible is not None and (value.board, None) not in eligible
            lines.append([(' ' * indent, '', None),
                          ('+ ' + value.label, 'dim' if faded else 'kind' + ('+sel' if chosen else ''), value),
                          (' ' + GLYPHS[bool(utf)]['right'] if chosen else '', 'mark', value)])
    return lines


def text(pin_map, utf=True):
    """The diagram as plain text, with the groups and a legend (what `tether show` prints)."""
    out = [''.join(t for t, _, _ in line).rstrip() for line in render(pin_map, utf=utf)]
    out += [''] + [group_line(group) for group in pin_map.groups.values()]
    out.append(LEGEND[bool(utf)])
    look = pinmap.warnings(pin_map)
    if look:
        out.append(f'{len(look)} to look at (rest levels, boot pins, logic levels): tether check')
    return '\n'.join(out)


def group_line(group):
    return f'{group.name}: {" ".join(group.pins)}' + (f'; power {group.power}' if group.power else '')
