"""How tether's terminal screens look: the same conventions as astro's and crane's, kept here so tether needs
neither. The selected row is a marker plus bold (the accent on its name), never a reversed line; descriptions
are dim; one accent colour, the terminal's own cyan; without colours (NO_COLOR, a plain terminal) the marker and
bold carry the meaning; ASCII glyphs when the terminal is not UTF-8."""

import curses
import os

MARK, MARK_ASCII = '›', '>'
CURRENT = '(current)'
GLYPHS = {True: dict(v='│', sep=' · ', move='↑↓', enter='Enter'),
          False: dict(v='|', sep=' - ', move='up/down', enter='Enter')}
MENU_KEYS = {True: '↑↓ move · Enter choose · Esc/q cancel', False: 'up/down move - Enter choose - Esc/q cancel'}


def mark(selected, utf=True):
    return f'{MARK if utf else MARK_ASCII} ' if selected else '  '


def utf8():
    """True when the terminal takes UTF-8 (asked of the locale variables)."""
    lang = next((os.environ[v] for v in ('LC_ALL', 'LC_CTYPE', 'LANG') if os.environ.get(v)), '')
    return 'utf' in lang.lower().replace('-', '') and os.environ.get('TERM') != 'linux'


def accent():
    """The accent attribute once curses colours are set up (the terminal's background kept); 0 without."""
    if not curses.has_colors():
        return 0
    try:
        curses.start_color()
        curses.use_default_colors()
        if 'NO_COLOR' in os.environ:
            return 0
        curses.init_pair(1, curses.COLOR_CYAN, -1)
    except curses.error:
        return 0
    return curses.color_pair(1)


def menu(screen, y, x, h, w, title, choices, row=0, attr=0, current=None, utf=True):
    """An arrow-key list of [(value, about)] in the box (y, x, h, w); the chosen index, or None (Esc, q)."""
    heads = [f'{v} {CURRENT}' if i == current else str(v) for i, (v, _) in enumerate(choices)]
    width = max(len(h_) for h_ in heads)
    while True:
        room = max(h - 2, 1)
        top = max(0, min(row - room // 2, len(choices) - room))
        for i in range(h):
            _put(screen, y + i, x, ' ' * (w - 1))
        _put(screen, y, x, f' {title}'[:w - 1], curses.A_BOLD)
        for i, (head, (_, about)) in enumerate(list(zip(heads, choices))[top:top + room], 1):
            chosen = top + i - 1 == row
            _put(screen, y + i, x, f' {mark(chosen, utf)}'[:w - 1], curses.A_BOLD if chosen else 0)
            _put(screen, y + i, x + 3, f'{head:<{width}}'[:max(w - 4, 0)], (curses.A_BOLD | attr) if chosen else 0)
            if about and 5 + width < w - 1:
                _put(screen, y + i, x + 5 + width, about[:w - 6 - width], curses.A_DIM)
        more = f'  ({row + 1}/{len(choices)})' if len(choices) > room else ''
        _put(screen, y + h - 1, x, f' {MENU_KEYS[utf]}{more}'[:w - 1], curses.A_DIM)
        key = screen.get_wch()
        if key in (curses.KEY_UP, 'k'):
            row = max(0, row - 1)
        elif key in (curses.KEY_DOWN, 'j'):
            row = min(len(choices) - 1, row + 1)
        elif key in ('\n', '\r', curses.KEY_ENTER, ' '):
            return row
        elif key in ('q', '\x1b', curses.KEY_LEFT):
            return None


def _put(screen, y, x, text, attr=0):
    try:
        screen.addstr(y, x, text, attr)
    except curses.error:
        pass
