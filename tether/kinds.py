"""What a value on a pin means: one small class per kind.

A kind turns a value in its own units into a driver primitive and back, knows its safe value, and checks its
parameters. Defaults live here once; a pin map entry sets only what differs.

  esc     µs pulse, neutral is stop          capability pwm    value: µs, or effort -1..1 via effort()
  servo   µs pulse, safe is centre           capability pwm    value: µs, or position -1..1 via effort()
  switch  on/off line (MOSFET, relay, gun)   capability gpio   value: bool
  pwm     raw duty cycle                     capability pwm    value: 0..1
  pixel   addressable LEDs                   capability pixel  value: [[r, g, b], ...]

Primitives: pwm is (period ns, duty ns); gpio is the physical level (bool); pixel is a list of byte triples.
"""

import math


class Kind:
    name = ''
    about = ''
    capability = ''
    defaults = {}
    units = ''

    def params(self, raw, where):
        """RAW (a pin entry's kind parameters) over the defaults, checked; raises ValueError naming WHERE."""
        unknown = sorted(set(raw) - set(self.defaults))
        if unknown:
            raise ValueError(f'{where}: unknown {self.name} parameter {unknown[0]!r} '
                             f'(allowed: {", ".join(sorted(self.defaults))})')
        out = dict(self.defaults, **raw)
        self.check(out, where)
        return out

    def check(self, p, where):
        pass

    def safe(self, p):
        """The value the pin holds when nothing commands it."""
        raise NotImplementedError

    def primitive(self, value, p):
        """VALUE in this kind's units as the driver primitive; raises ValueError when out of range."""
        raise NotImplementedError

    def value(self, primitive, p):
        """A driver primitive read back, in this kind's units."""
        raise NotImplementedError


def _number(p, key, where, low=None, high=None):
    value = p[key]
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f'{where}: {key} must be a number, not {value!r}')
    if (low is not None and value < low) or (high is not None and value > high):
        raise ValueError(f'{where}: {key} {value} is outside {low}..{high}')


def period_ns(frequency):
    return round(1_000_000_000 / float(frequency))


class Pulse(Kind):
    """A pulse width in µs at a fixed frequency (ESCs and servos)."""
    capability = 'pwm'
    units = 'µs'

    def check(self, p, where):
        _number(p, 'frequency', where, 1, 100_000)
        for key in ('min', 'max', self.centre_key):
            _number(p, key, where, 0)
        if not p['min'] <= p[self.centre_key] <= p['max'] or p['min'] == p['max']:
            raise ValueError(f'{where}: needs min <= {self.centre_key} <= max and min < max')
        if p['max'] * 1000 > period_ns(p['frequency']):
            raise ValueError(f'{where}: max {p["max"]} µs does not fit one period at {p["frequency"]} Hz')
        if not isinstance(p['invert'], bool):
            raise ValueError(f'{where}: invert must be true or false')

    def safe(self, p):
        return p[self.centre_key]

    def primitive(self, value, p):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise ValueError(f'pulse {value!r} is not a number')
        if not p['min'] <= value <= p['max']:
            raise ValueError(f'pulse {value} µs is outside {p["min"]}-{p["max"]} µs')
        return period_ns(p['frequency']), round(value * 1000)

    def value(self, primitive, p):
        return round(primitive[1] / 1000)

    def effort(self, effort, p):
        """-1..1 to a pulse, linear on each side of the centre and clamped; invert flips it."""
        effort = max(-1.0, min(1.0, float(effort)))
        if p['invert']:
            effort = -effort
        centre = p[self.centre_key]
        span = (p['max'] - centre) if effort >= 0 else (centre - p['min'])
        return max(p['min'], min(p['max'], round(centre + span * effort)))

    def effort_of(self, value, p):
        """The inverse of effort: a pulse back to -1..1 (what effort would give it)."""
        centre = p[self.centre_key]
        span = (p['max'] - centre) if value >= centre else (centre - p['min'])
        effort = 0.0 if span == 0 else (value - centre) / span
        return -effort if p['invert'] else effort


class Esc(Pulse):
    name = 'esc'
    about = 'throttle of a motor ESC'
    centre_key = 'neutral'
    defaults = {'frequency': 50.0, 'min': 1100, 'neutral': 1500, 'max': 1900, 'invert': False}


class Servo(Pulse):
    name = 'servo'
    about = 'angle of a hobby servo'
    centre_key = 'safe'
    defaults = {'frequency': 50.0, 'min': 500, 'safe': 1500, 'max': 2500, 'invert': False}


class Switch(Kind):
    """An on/off line. ``active`` is the level that means on; ``heartbeat`` (Hz, 0 = steady) asks the owner to
    flip the line while on, for a circuit that drops when the flipping stops."""
    name = 'switch'
    about = 'on/off: a MOSFET, relay, solenoid or LED'
    capability = 'gpio'
    units = 'on/off'
    defaults = {'active': 'high', 'safe': False, 'heartbeat': 0.0}

    def check(self, p, where):
        if p['active'] not in ('high', 'low'):
            raise ValueError(f'{where}: active must be high or low, not {p["active"]!r}')
        if not isinstance(p['safe'], bool):
            raise ValueError(f'{where}: safe must be true or false')
        _number(p, 'heartbeat', where, 0, 1000)

    def safe(self, p):
        return p['safe']

    def primitive(self, value, p):
        if value not in (0, 1) and not isinstance(value, bool):
            raise ValueError(f'switch value {value!r} is not on/off')
        return bool(value) == (p['active'] == 'high')

    def value(self, primitive, p):
        return bool(primitive) == (p['active'] == 'high')


class Duty(Kind):
    name = 'pwm'
    about = 'duty cycle: a motor driver, dimmer or buzzer'
    capability = 'pwm'
    units = 'duty 0..1'
    defaults = {'frequency': 1000.0, 'safe': 0.0}

    def check(self, p, where):
        _number(p, 'frequency', where, 1, 10_000_000)
        _number(p, 'safe', where, 0, 1)

    def safe(self, p):
        return p['safe']

    def primitive(self, value, p):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 1:
            raise ValueError(f'duty {value!r} is outside 0..1')
        period = period_ns(p['frequency'])
        return period, round(period * value)

    def value(self, primitive, p):
        return primitive[1] / primitive[0] if primitive[0] else 0.0


class Pixel(Kind):
    name = 'pixel'
    about = 'addressable LEDs (NeoPixel)'
    capability = 'pixel'
    units = 'rgb list'
    defaults = {'count': 1, 'order': 'grb'}

    def check(self, p, where):
        if isinstance(p['count'], bool) or not isinstance(p['count'], int) or not 1 <= p['count'] <= 4096:
            raise ValueError(f'{where}: count must be a whole number 1..4096')
        if sorted(str(p['order'])) != ['b', 'g', 'r']:
            raise ValueError(f'{where}: order must be a permutation of rgb, not {p["order"]!r}')

    def safe(self, p):
        return [[0, 0, 0]] * p['count']

    def primitive(self, value, p):
        pixels = [list(pixel) for pixel in value]
        if len(pixels) != p['count'] or any(len(px) != 3 or not all(
                isinstance(c, int) and 0 <= c <= 255 for c in px) for px in pixels):
            raise ValueError(f'pixel value must be {p["count"]} [r, g, b] triples of 0..255')
        return [[px['rgb'.index(c)] for c in p['order']] for px in pixels]

    def value(self, primitive, p):
        return [[px[p['order'].index(c)] for c in 'rgb'] for px in primitive]


KINDS = {kind.name: kind for kind in (Esc(), Servo(), Switch(), Duty(), Pixel())}
