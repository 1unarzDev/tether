# tether

Named hardware pins for robots. Every output a robot drives (thrusters, power switches, servos, a water gun,
LEDs) is a **named pin** in one YAML pin map. Moving a pin to another board, or the whole robot to another
board, changes the map, never code.

A tether is the line between a vessel and what it controls. tether sits between a robot's programs and its
boards, beside astro (the workspace) and crane (the simulator), and needs neither.

```
ROS contract  /pins/state · /pins/<name> · /pins/safe          what a simulator or another robot sees
consumers     your driver nodes · tether_node · tether CLI/TUI  claim pins by name, write kind units
kinds         esc · servo · switch · pwm · pixel                value -> primitive, limits, safe value
drivers       linux (sysfs pwm + gpiod) · virtual               how to reach a pin
boards        boards/<type>.yaml                                what each physical pin can do, and where
```

## The pin map

`$TETHER_MAP` lists `pins.yaml` layers separated by `:`, root first; later layers override earlier ones key by
key, and edits go to the last one. A board type is found in a `boards/` directory beside any layer (nearest
first), then in tether's own `boards/` (`virtual`).

```yaml
# pins.yaml
boards:
  main: {type: my-board}               # boards/my-board.yaml
pins:
  thruster_l:  {at: main/7,  kind: esc}
  thruster_r:  {at: main/15, kind: esc, invert: true}
  esc_power:   {at: main/13, kind: switch}
  water_gun:   {at: main/16, kind: switch, timeout: 1.0}
groups:
  thrusters: {pins: [thruster_l, thruster_r], power: esc_power}
```

```yaml
# boards/my-board.yaml
driver: linux
header: J2
pins:
  '7':  {label: GPIO0_D0, pwm: {chip: /sys/devices/platform/febd0030.pwm/pwm/pwmchip*, channel: 0}}
  '13': {label: GPIO3_D5, gpio: {bank: gpio3, line: 29}}
  '6':  {label: GND}
```

A simulator layers `boards: {main: {type: virtual}}` over the robot's map: the same names, no hardware.

## Using it

```
tether                      the pin screen: boards on the left, named pins on the right; Enter assigns
tether list | board | check
tether set water_gun main/16 switch timeout=1.0
tether test water_gun on 2  hold it on for 2 s, then safe
tether free thruster_l      stop whatever holds it
tether access install       boot-time service so programs reach the pins without root
ros2 run tether tether_node every pin no other program holds, driven from /pins/<name>
```

In Python a program claims pins (exclusive across processes; a busy pin names its holder) and writes values in
the kind's units:

```python
from tether import claim, pinmap
pins = claim.claim(pinmap.load(), ['thrusters'])   # members at neutral, then power on
pins.group('thrusters').effort([0.2, 0.2])
pins.close()                                       # power off first, then every member safe
```

`docs/design.md` covers the safety order, the ROS contract, the planned inputs and how tether relates to
ros2_control.

Tests: `python3 -m pytest test` (the node test needs rclpy).
