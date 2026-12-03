# tether design

What tether is, the parts it is built from, the inputs it will grow, and what it takes from ros2_control or
deliberately leaves out.

## What it is, and what it is not

tether answers one question for every program on a robot: *which physical thing is the pin called
`water_gun`, and how do I safely put a value on it?* It owns:

- the **pin map** (names, kinds, groups) and **board files** (what each physical pin can do);
- **drivers**, one per transport (Linux sysfs/gpiod, virtual, later serial, I2C expanders);
- **claims**: exclusive ownership across processes, with safe values and a group power order;
- the **ROS contract**: `/pins/state`, `/pins/<name>`, `/pins/safe`;
- the `tether` CLI and pin screen.

It is **not** a controller framework. Mixing four thrusters from a twist, holding a heading or calibrating a
motor stays in ordinary nodes, which claim pins through tether. This line is what keeps tether small enough to
put on every robot, and it is the main place tether parts ways with ros2_control (below).

## Parts and why they are separate

| Part | Knows | Does not know | Why apart |
|---|---|---|---|
| kind (`kinds.py`) | what a value means: µs, on/off, duty, colours; limits; safe value | which board | one ESC definition for every board |
| board file | each physical pin's capabilities and addresses | what is wired to it | one file per board type, shared by every robot with that board |
| driver | how to reach an address | names, kinds | a new board family is one driver, no other change |
| pin map | names → board/pin + kind + settings; groups | how drivers work | the one file people edit (TUI, CLI, by hand) |
| claim | who holds what; safe order | ROS | the same rules for a node, the CLI and a test |
| ROS bridge | topics, services | drivers | a simulator only ever sees this |

Layers are plain files: `$TETHER_MAP` lists `pins.yaml` layers root first. tether never chooses layers; a
workspace tool (astro) sets the variable from the robot's profile chain. Strict YAML (no duplicate keys,
anchors or merge keys) because a silently duplicated pin is a thruster on the wrong output.

## Adding a device

| What is new | What to add | Example |
|---|---|---|
| a board of a known family | a board file: title, match, headers (layout), pins with label and capabilities | a Jetson or Pi header on the linux driver |
| a board nobody described | `tether board scan --write TYPE` drafts it; `tether board blink` finds pins | a custom carrier board |
| a new way to reach boards | one module in `tether/drivers/` (`line`, optional `check`, `scan`) | `serial` for a microcontroller |
| a limit shared by pins | `clock:` in the pwm address; loading and the screen enforce one frequency | the Pico's PWM slices, a PCA9685 |
| a PWM output routable to several pads | `controller:` and `route:` (the overlay) in each pad's pwm address; one pad at a time | an SBC's pwm7m0 / pwm7m1 |
| a pad the OS or boot uses | `reserved: why` (drawn, never assigned), `boot: what driving it at power-on does` | a debug console, a boot-mode pin |
| electrical facts | `volts` (board, header or pin), `also` (other functions), `rest` (the pad's level at reset) | 1.8 V banks, pads with pull-downs |

Routing a controller to another pad is a boot-time change (a device-tree overlay on an SBC), so tether shows
the route each pad needs and `tether check` names the overlay to enable; it never edits boot files. A
microcontroller routes in firmware, so its pads need no route.

`rest` is the safety question tether cannot answer alone: what a pin does between power-on and the moment a
program claims it. A board file gives the pad's reset pull; a robot's pins.yaml gives its wiring (an external
pull resistor). `tether check` flags every switch whose rest is unknown, floating, or away from its safe level,
because a power switch that floats can switch thrusters on during boot.

A board's layout is data (`dual`, `dip`, `single`, or explicit `rows`), so the screen draws a Pi header, a Pico's
edge and a custom connector the same way, and only boards that describe a layout are drawn positionally; the
rest are lists. The Pico file is in the catalog already: maps that use it draw, edit and check today, and are
driven once the serial driver and its firmware exist (roadmap 2).

## Where configuration lives

tether reads files, never a configuration system. The rule is: **board files describe hardware anyone can buy**
(the catalog in tether), **pin maps describe one robot** (wherever that robot's configuration lives).

- A team keeps each robot's `pins.yaml` beside the rest of that robot's configuration (for astro users, in the
  profile directory), and custom boards in a `boards/` next to them.
- Layering is how a fleet shares: the fleet layer's `pins.yaml` (or just its `boards/`) under each robot's, and
  a simulator layer on top that swaps boards to `virtual`.
- `TETHER_MAP` is the only contract. astro computes it from the profile chain; a robot without astro sets it
  in its environment or keeps a `pins.yaml` where tether runs.
- `tether init` and the screen write only the last layer, so a fleet's shared pins are never edited from one
  robot.

## Safety model

- Every kind has a safe value; opening a pin writes it before anything else.
- A **group** names members and an optional power pin. Open: power requested held off (a second owner fails
  before any member moves), members to safe, power on. Close: power off first, then members safe and released,
  continuing past errors so one bad line never leaves another live.
- A pin's `timeout` sends it safe without commands; a switch's `heartbeat` toggles it while on, for hardware
  watchdogs.
- Claims are `flock`s that die with the process, so a crash frees the pin; the lock file records the holder so
  `tether free` and busy errors can name it.
- On boards with their own processor (Pico, custom PCB) the board firmware also gets a watchdog to safe values,
  so a dead host cannot leave a pin live. That belongs in the driver's protocol, not in every caller.

## Inputs (planned)

Outputs came first because that is what the robots need today. Inputs use the same four parts, so a button on a
Pico and a button on the Odroid header are the same pin to every program.

### Kinds

| kind | capability | value | settings (defaults in the kind) |
|---|---|---|---|
| `digital_in` | `gpio` (input) | true/false (logical) | `active: high`, `pull: none\|up\|down`, `debounce` (s), `edge: both\|rising\|falling` |
| `analog` | `adc` | units after `scale`/`offset` | `scale`, `offset`, `units`, `rate`, `filter` (moving average n) |
| `counter` | `counter` (or two `gpio`) | counts, and counts/s | `per_unit` (counts per revolution or metre), `rate` |
| `pulse_in` | `pulse_in` | µs high time | `rate`; for RC receiver channels and echo sensors |

A two-pin input (a quadrature encoder) names both pins: `{at: [main/5, main/6], kind: counter}`; the board
must give both the capability, and the claim holds both.

### Driver interface

Today a driver line has `open`, `write`, `read`, `close`. Inputs add one method:

- `wait(timeout) -> [(time, value)]`: the samples or edge events since the last call. Linux gpiod gives edge
  events with kernel timestamps and hardware debounce (libgpiod v2); IIO ADCs are polled at `rate`; a
  microcontroller board streams samples over its link.

Software debounce and filtering live in the kind, so every driver gets them; a driver that does them in
hardware says so and the kind skips its own.

### Ownership and ROS

Reading a gpio line still requests it from the kernel exclusively, so inputs are claimed like outputs: one
holder. By default `tether_node` holds every input that no other program claims and publishes it:

- `/pins/state` carries inputs too (`position` = value; `velocity` = rate for counters), so one topic shows
  the whole robot's pins;
- `/pins/<name>`: the value on change (`std_msgs/Bool` for digital, `Float64` otherwise), so the topic name
  is the same for an input as for an output and the direction comes from the kind;
- a program that needs the lowest latency (a kill switch that must cut power with no ROS hop) claims the input
  itself through the library, exactly as a thruster driver claims its outputs.

### Interlocks

A group may name inputs that force it safe: `thrusters: {pins: [...], power: esc_power, kill: [estop_button]}`.
The library enforces it inside whichever process holds the group, so it works without ROS. On a board with
firmware the same rule is pushed down to the board. Policy beyond "this input forces this group safe" (latching,
clearing, causes) stays in the controller, as e-stop logic does today.

### Simulation and tests

The virtual driver keeps inputs settable: in tests by `virtual.LINES[...]`, and from a simulator through
`tether_node`, which accepts writes to an input's `/pins/<name>` only on a virtual board. A simulator then drives
buttons, encoders and ADCs on the same names as the real robot.

### Screen and CLI

`tether test NAME` on an input prints live values until Enter; the pin screen shows inputs' live values next to
outputs' applied ones; `tether check` reports a stuck input (no events and constant value) as a warning only.

## ros2_control: what tether takes and what it leaves

ros2_control is the standard ROS answer to "hardware behind controllers". tether takes the ideas that make
hardware swappable and leaves the parts that make it a controller runtime.

### Taken

| ros2_control | In tether | Why |
|---|---|---|
| Hardware interface separate from controllers | drivers + board files, consumers claim by name | the core of being able to swap boards |
| State and command interfaces | outputs report applied values; inputs report state; both on `/pins/state` | one view of every pin |
| Exclusive claiming of command interfaces | `flock` claims across processes, holder named | the same guarantee without one shared process |
| Lifecycle (configure, activate, deactivate) | open at safe → write → safe → close; group power order is activation | safe transitions are the point |
| `joint_state_broadcaster` | `/pins/state` as `sensor_msgs/JointState` | standard message, any tool can plot it |
| `forward_command_controller`, `gpio_controller` | `tether_node`'s `/pins/<name>` | a pin with no code of its own |
| `mock_components/GenericSystem` | the `virtual` driver | sim and tests on the real names |
| Joint limits | kind `min`/`max`, refused not clamped on raw writes; `effort` clamps | a bad value is a bug to see |
| Transmissions (actuator ↔ joint) | kind `invert`, `effort`/`effort_of`; later a per-pin calibration table | the common cases without URDF |

### Left out

| ros2_control | Why not in tether |
|---|---|
| One real-time controller manager loop (read → update → write) | tether writes directly from the owner with no loop or hop; hard timing belongs in board firmware, not a Python process on Linux |
| Controller plugins, spawners, chaining | controllers are ordinary nodes; tether must not become the place control logic lives |
| URDF `<ros2_control>` tags as the config | pins must be editable from a screen and a one-line CLI; a robot need not have a URDF to have a water gun |
| Interfaces as doubles only | tether keeps typed values (on/off, colour lists) and units per kind |
| All hardware in one process | claims let a thruster driver, `tether_node` and a bench test share a board safely |
| C++ plugin ABI per hardware | a driver is a small Python module; a firmware board is a protocol, not a plugin |

### The bridge (later)

Robots that want ros2_control controllers (diff drive, joint trajectory) on tether pins get an optional
`tether_hardware` package: a `SystemInterface` that reads the pin map and exposes each pin as a command or
state interface, claiming through tether like any other program. ros2_control stays optional; tether never
depends on it.

## Roadmap

1. Inputs: `digital_in` and `analog` on Linux, then `counter`.
2. Serial driver and microcontroller firmware: one line protocol for pwm, gpio, pixels and inputs, with a board
   watchdog; a per-board server so several processes share one serial link.
3. I2C expanders (PCA9685 for pwm, MCP23017 for gpio) as drivers on a bus address.
4. Jetson and Raspberry Pi board files (no code: the Linux driver already reaches them).
5. `tether_hardware` for ros2_control.
