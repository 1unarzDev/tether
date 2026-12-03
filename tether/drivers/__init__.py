"""Drivers: how a board's pins are reached. One module per transport, named by a board file's ``driver:``.

A driver module has ``line(board, pin, capability, address, name) -> Line``. A Line is one physical output:

    open(primitive)   take it (exclusively where the transport allows) and hold PRIMITIVE
    write(primitive)  hold PRIMITIVE now
    read()            the primitive it holds now, read back from the hardware where possible
    close(unexport)   let it go; the caller writes the safe primitive first

Primitives are per capability (kinds.py): pwm (period ns, duty ns), gpio a physical level, pixel byte triples.
"""

import importlib


def module(name):
    try:
        return importlib.import_module(f'tether.drivers.{name}')
    except ModuleNotFoundError as error:
        if error.name != f'tether.drivers.{name}':
            raise
        raise ValueError(f'no pins driver {name!r} (tether/drivers/{name}.py)') from None
