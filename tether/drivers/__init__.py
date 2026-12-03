"""Drivers: how a board's pins are reached. One module per transport, named by a board file's ``driver:``.

Adding a device is a board file; adding a new way to reach devices is one module here. Nothing else changes: the
pin map, the diagram, init, claims and the ROS contract only see board files and this interface.

A driver module has ``line(board, pin, capability, address, name) -> Line``. A Line is one physical pin:

    open(primitive)   take it (exclusively where the transport allows) and hold PRIMITIVE
    write(primitive)  hold PRIMITIVE now
    read()            the primitive it holds now, read back from the hardware where possible
    close(unexport)   let it go; the caller writes the safe primitive first

Optional: ``check(address, capability) -> (problem, fix)`` for `tether check` (('', '') when fine), and
``scan()`` for `tether board scan` on machines of that kind.

Primitives are per capability (kinds.py): pwm (period ns, duty ns), gpio a physical level, pixel byte triples.
``address`` is the board file's entry for the capability, plus the pins.yaml board entry's other keys under
``board.options`` (a serial port, an I2C address). For example a microcontroller over USB serial (the pico board
file names driver serial) is a module that opens board.options['port'] and sends each write as one line; the
board's firmware holds the pins and drops them safe when the line goes quiet.
"""

import importlib


def module(name):
    try:
        return importlib.import_module(f'tether.drivers.{name}')
    except ModuleNotFoundError as error:
        if error.name != f'tether.drivers.{name}':
            raise
        raise ValueError(f'no tether driver {name!r} yet (tether/drivers/{name}.py); the map can be drawn and edited, '
                         'not driven') from None
