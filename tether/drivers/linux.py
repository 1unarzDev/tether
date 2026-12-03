"""Linux: the sysfs PWM ABI for pwm pins, the GPIO character device (libgpiod 1.x or 2.x) for gpio pins.

Board file addresses:
    pwm:  {chip: /sys/devices/platform/DEVICE/pwm/pwmchip*, channel: N}   a stable platform glob, since
          pwmchip numbers are allocated at boot
    gpio: {bank: LABEL, line: N}     the bank's label (or /dev/gpiochipN): gpiochip numbers move too

A gpio line is requested from the kernel, which grants it to one process: a second owner fails at open.
"""

import glob
import os
from pathlib import Path
import time

PLATFORM = '/sys/devices/platform'
SYSFS_GPIO = '/sys/bus/gpio/devices'


def line(board, pin, capability, address, name):
    if capability == 'pwm':
        return PwmLine(address['chip'], address.get('channel', 0))
    if capability == 'gpio':
        return GpioLine(address['bank'], address['line'], name)
    raise ValueError(f'{board.type} pin {pin}: the linux driver has no {capability}')


def resolve_pwm_chip(value):
    """Resolve one stable platform glob to exactly one pwmchip directory."""
    matches = tuple(glob.glob(str(value)))
    if not matches and not any(char in str(value) for char in '*?['):
        return Path(value)
    if len(matches) != 1:
        raise FileNotFoundError(f'expected exactly one PWM controller matching {value}, found {len(matches)}')
    return Path(matches[0])


def resolve_gpio_chip(value, sysfs=SYSFS_GPIO):
    """The /dev/gpiochipN of a bank label, through sysfs or the GPIO character API."""
    if str(value).startswith('/dev/gpiochip'):
        return str(value)
    matches = {'/dev/' + p.parent.name for p in Path(sysfs).glob('gpiochip*/label')
               if p.read_text().strip() == value}
    # Some kernels no longer expose gpiochip labels in sysfs; the character-device ioctl still has them.
    try:
        import gpiod
    except ImportError:
        gpiod = None
    if gpiod is not None:
        for path in glob.glob('/dev/gpiochip*'):
            chip = None
            try:
                chip = gpiod.Chip(path)
                label = chip.get_info().label if hasattr(chip, 'get_info') else chip.label()
                if label == value:
                    matches.add(path)
            except (OSError, PermissionError):
                continue
            finally:
                if chip is not None and hasattr(chip, 'close'):
                    chip.close()
    if len(matches) != 1:
        raise FileNotFoundError(f'expected one GPIO bank labelled {value}, found {len(matches)}; '
                                'check gpiodetect and the container /sys and /dev mounts')
    return matches.pop()


def pwm_device(chip_glob):
    """The platform device a chip glob names (the path part ending .pwm), or None."""
    return next((part for part in Path(str(chip_glob)).parts if part.endswith('.pwm')), None)


def check(address, capability):
    """(problem, fix) with ADDRESS on this host, or ('', '') when it is reachable and writable."""
    access = 'tether access install (once per machine, after wiring changes)'
    if capability == 'pwm':
        found = glob.glob(str(address['chip']))
        if len(found) != 1:
            return (f'{address["chip"]} matches {len(found)} PWM controllers',
                    'enable the board\'s overlay for this pin (see its note), then reboot')
        channel = Path(found[0]) / f'pwm{address.get("channel", 0)}'
        if not channel.is_dir() and not os.access(Path(found[0]) / 'export', os.W_OK):
            return 'channel not exported and this user cannot export it', access
        if channel.is_dir() and not os.access(channel / 'duty_cycle', os.W_OK):
            return 'channel not writable by this user', access
    if capability == 'gpio':
        try:
            chip = resolve_gpio_chip(address['bank'])
        except (FileNotFoundError, OSError) as error:
            return str(error), 'check gpiodetect on the host, and the container\'s /dev and /sys mounts'
        if not os.access(chip, os.R_OK | os.W_OK):
            return f'{chip} not readable and writable by this user', access
    return '', ''


class PwmLine:
    """One channel of the Linux PWM sysfs ABI."""

    def __init__(self, chip, channel=0, wait=1.0):
        self.chip_spec = str(chip)
        self.chip = Path(chip)
        self.channel = int(channel)
        self.path = self.chip / f'pwm{self.channel}'
        self.wait = wait
        self.exported_here = False
        self.period = None

    @staticmethod
    def _write(path, value):
        Path(path).write_text(str(value), encoding='ascii')

    def open(self, primitive):
        self.chip = resolve_pwm_chip(self.chip_spec)
        self.path = self.chip / f'pwm{self.channel}'
        if not self.chip.is_dir():
            raise FileNotFoundError(f'{self.chip} is unavailable; enable its PWM controller and pass '
                                    'the PWM devices into the container')
        if not self.path.exists():
            self._write(self.chip / 'export', self.channel)
            self.exported_here = True
            deadline = time.monotonic() + self.wait
            while not self.path.exists() and time.monotonic() < deadline:
                time.sleep(0.01)
        if not self.path.exists():
            raise RuntimeError(f'kernel did not export {self.path}')
        period, duty = primitive
        self._write(self.path / 'enable', 0)
        self._write(self.path / 'polarity', 'normal')
        self._write(self.path / 'duty_cycle', 0)      # a shorter period cannot go in while duty exceeds it
        self._write(self.path / 'period', period)
        self._write(self.path / 'duty_cycle', duty)
        self._write(self.path / 'enable', 1)
        self.period = period
        return self

    def write(self, primitive):
        period, duty = primitive
        if period != self.period:
            raise ValueError(f'{self.path}: period {period} ns, opened at {self.period} ns')
        self._write(self.path / 'duty_cycle', duty)

    def read(self):
        return self.period, int((self.path / 'duty_cycle').read_text(encoding='ascii'))

    def close(self, unexport=False):
        try:
            if self.path.exists():
                self._write(self.path / 'enable', 0)
        finally:
            # A fresh export can refuse even the first write; the unexport must still be attempted.
            if unexport and self.exported_here:
                self._write(self.chip / 'unexport', self.channel)


class GpioLine:
    """One output line of the GPIO character device, requested for this process alone."""

    def __init__(self, bank, offset, name):
        self.bank = str(bank)
        self.offset = int(offset)
        self.consumer = f'tether:{name}'
        self.chip = None
        self.request = None
        self.level = None

    def open(self, primitive):
        try:
            import gpiod
        except ImportError as error:
            raise RuntimeError('python3-libgpiod is required for gpio pins') from error
        self.gpiod = gpiod
        self.chip = gpiod.Chip(resolve_gpio_chip(self.bank))
        try:
            if hasattr(self.chip, 'request_lines'):
                settings = gpiod.LineSettings(direction=gpiod.line.Direction.OUTPUT,
                                              output_value=self._value(primitive))
                self.request = self.chip.request_lines(consumer=self.consumer,
                                                       config={self.offset: settings})
            else:
                request = self.chip.get_line(self.offset)
                request.request(consumer=self.consumer, type=gpiod.LINE_REQ_DIR_OUT,
                                default_vals=[int(bool(primitive))])
                self.request = request
        except Exception:
            self._close_chip()
            raise
        self.level = bool(primitive)
        return self

    def _value(self, level):
        try:
            return self.gpiod.line.Value.ACTIVE if level else self.gpiod.line.Value.INACTIVE
        except AttributeError:
            return int(level)

    def write(self, primitive):
        level = bool(primitive)
        if hasattr(self.request, 'set_value'):
            try:
                self.request.set_value(self.offset, self._value(level))
            except TypeError:
                self.request.set_value(self._value(level))
        else:
            self.request.set_values({self.offset: int(level)})
        self.level = level

    def read(self):
        return self.level

    def close(self, unexport=False):
        if self.request is not None:
            self.request.release()
            self.request = None
        self._close_chip()

    def _close_chip(self):
        if self.chip is not None:
            close = getattr(self.chip, 'close', None)
            if close is not None:
                close()
            self.chip = None


# Describing a new board: what the kernel offers, for `tether board scan` to draft a board file from.

SYSFS_PWM = '/sys/class/pwm'


def scan(pwm_root=SYSFS_PWM, gpio_root=SYSFS_GPIO):
    """{'pwm': [(chip glob, channel)], 'gpio': [(bank label, line count, {line: name})]}: every PWM channel by its
    stable platform path and every GPIO bank by label, with the line names the kernel has (where it has them, a
    header's pins usually are named)."""
    pwm = []
    for chip in sorted(Path(pwm_root).glob('pwmchip*')):
        device = Path(os.path.realpath(chip)).parent           # .../DEVICE/pwm
        try:
            channels = int((chip / 'npwm').read_text())
        except (OSError, ValueError):
            channels = 1
        pwm += [(f'{device}/pwmchip*', channel) for channel in range(channels)]
    gpio = []
    try:
        import gpiod
    except ImportError:
        gpiod = None
    for path in sorted(glob.glob('/dev/gpiochip*')) if gpiod is not None else ():
        chip = None
        try:
            chip = gpiod.Chip(path)
            if hasattr(chip, 'get_info'):                          # libgpiod v2
                info = chip.get_info()
                label, count = info.label, info.num_lines
                names = {i: chip.get_line_info(i).name for i in range(count)}
            else:
                label, count = chip.label(), chip.num_lines()
                names = {i: chip.get_line(i).name() for i in range(count)}
            gpio.append((label, count, {i: n for i, n in names.items() if n}))
        except (OSError, PermissionError):
            continue
        finally:
            if chip is not None and hasattr(chip, 'close'):
                chip.close()
    if not gpio:                                                   # no gpiod: labels from sysfs, no names
        for label in sorted(Path(gpio_root).glob('gpiochip*/label')):
            ngpio = label.parent / 'ngpio'
            gpio.append((label.read_text().strip(), int(ngpio.read_text()) if ngpio.is_file() else 0, {}))
    return {'pwm': pwm, 'gpio': gpio}


def blink(bank, line_number, seconds=0.5, stop=None):
    """Toggle one GPIO line (bank label, line) every SECONDS until STOP() is true, then release it low: find which
    header pin it is with an LED or a meter. The kernel refuses a line another program holds."""
    held = GpioLine(bank, int(line_number), 'blink')
    level = True
    held.open(False)
    try:
        while not (stop and stop()):
            held.write(level)
            level = not level
            time.sleep(seconds)
    finally:
        held.write(False)
        held.close(False)
