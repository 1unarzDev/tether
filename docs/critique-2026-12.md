# tether: where it stands (2026-12-10)

A review of tether as students start using it: once with the crane simulator, then on the boat. Each item says
where it bites (sim, boat or both), what is done and what is left. The design (docs/design.md) holds up. Most gaps
are things not built yet, not wrong decisions.

## Fixed this round

| Where | Was | Now |
|---|---|---|
| sim | `tether test`/`set` in sim moved nothing: a virtual pin lived only in that one process's memory, and crane reads `/thrusters/pwm`, which only the thruster driver published | A virtual board is shared per host (`$TETHER_LOCKS/virtual/`). mhseals_hardware's `sim_pins_relay` (started with the sim bridge) publishes the thruster pins' values on `/thrusters/pwm` while `thruster_pwm_node` is down. The sim boat moves under `astro tether test thruster_fl 1700`, and claims are unchanged. |
| both | `astro tether test` / `free` ran wherever astro was typed (an operator laptop has no pins) | They run on `boat_computer`: the boat's computer, or the sim's container beside the driver and the relay |

## Open, in order of how much they matter

1. **Host and container locks are separate (boat).** Locks live in `/tmp/tether`, and the dev container does not
   mount the host's `/tmp`. So a `tether` run on the ODROID host and `thruster_pwm_node` in the container can both
   claim the same pins.
   - Workaround: always run tether through `astro` (it runs in the container).
   - Fix: mount one lock directory into the container (`/run/tether`, created by `tether-access.service` with the
     right owner) and set `TETHER_LOCKS` to it on both sides.
   - Not done today: it needs a container rebuild on the boat and a boot-time service change.
2. **No firmware watchdog (boat).** On Linux sysfs, a hung driver process leaves PWM at its last value until the
   heartbeat circuit cuts the power. The safety today is the mhseals e-stop chain plus the heartbeat. A serial or
   microcontroller driver with its own watchdog is roadmap item 2.
3. **No access control on `/pins/*` (both).** Anything on the ROS domain can write a pin that `tether_node` owns,
   and call `/pins/safe`. Per-robot domains and the sim's loopback-only domain limit who can reach them. Input
   interlocks (a kill switch that pins depend on) are designed but not built.
4. **`tether_node` skips grouped pins (both).** The thrusters are a group owned by the driver, so `/pins/<name>`
   cannot drive them. That is correct (one owner per pin), but `astro tether` should say so instead of leaving a
   student wondering why `/pins/thruster_fl` does nothing.
5. **The virtual board accepts anything (sim).** `boards/virtual.yaml` is `open: true`, so a pin the ODROID cannot
   drive (wrong capability, a reserved pad) still passes `tether check` in sim. Suggestion: `tether check --against
   odroid-m2`, which checks a sim map against the board it stands in for.
6. **Pin-map edits in sim go to the sim's layer (sim, by design).** `tether init`/`set` and the screen write only
   the last layer (design.md, "Where configuration lives"), so edits made in sim land in `profiles/sim/pins.yaml`
   and never reach the boat. That is deliberate: one robot never edits the fleet's pins. Students need to be told:
   change the boat's wiring from the boat (`astro tether set` with the boat robot selected), or edit
   `profiles/blastoise/pins.yaml` and commit it.
7. **No sim feedback for non-thruster pins (sim).** crane shows thrust only. A water gun or LED pin on the virtual
   board shows in `/pins/state` and on the pin screen, not in the 3-D world.
8. **Manual boot steps (boat).** The device-tree overlay and pin access come from
   `mhseals_hardware/scripts/install_odroid_access.sh` and `host/tether-access.service`. `tether check` names a
   missing overlay but cannot install it, by design. A fresh ODROID needs a checklist.
9. **`astro down drive` does not stop a crane-started drive layer (sim).** crane's stack starts drive inside its
   bringup, so astro reports "drive down" while `thruster_pwm_node` still holds the thrusters.
   `astro tether free` stops the holder and is the right command. Better: astro should know about crane-started
   layers (astro_dock).

## What a student should know

- tether is the robot's list of named outputs: which wire is `thruster_fl` and what values are safe for it. It is not
  a controller and not a remote.
- In sim and on the boat the names, kinds and safe values are the same. Only the board differs: virtual or the
  ODROID.
- One program holds a pin at a time. "held by thruster_pwm_node" means the drive layer is running, and
  `astro tether free` stops it.
