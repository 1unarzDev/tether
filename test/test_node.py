"""tether_node on the virtual board: commands reach the pin and /pins/state, a timeout goes safe, a pin another
process holds is left alone. Needs rclpy (the dev container); skipped without it."""

from pathlib import Path
import sys
import time

import pytest

rclpy = pytest.importorskip('rclpy')
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sensor_msgs.msg import JointState  # noqa: E402
from std_msgs.msg import Float64  # noqa: E402
from std_srvs.srv import Trigger  # noqa: E402

from tether import claim, node, pinmap  # noqa: E402
from tether.drivers import virtual  # noqa: E402

MAP = """boards: {main: {type: virtual}}
pins:
  gun:   {at: main/1, kind: switch, timeout: 0.3}
  tilt:  {at: main/2, kind: servo}
  esc_a: {at: main/3, kind: esc}
  power: {at: main/4, kind: switch}
groups:
  drive: {pins: [esc_a], power: power}
"""


@pytest.fixture
def ros(tmp_path, monkeypatch):
    monkeypatch.setenv('TETHER_LOCKS', str(tmp_path / 'locks'))
    (tmp_path / 'pins.yaml').write_text(MAP)
    monkeypatch.setenv('TETHER_MAP', str(tmp_path / 'pins.yaml'))
    virtual.LINES.clear()
    rclpy.init()
    yield tmp_path
    rclpy.try_shutdown()


def spin_until(nodes, done, seconds=3.0):
    executor = rclpy.executors.SingleThreadedExecutor()
    for n in nodes:
        executor.add_node(n)
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline and not done():
        executor.spin_once(timeout_sec=0.02)
    for n in nodes:
        executor.remove_node(n)
    return done()


def test_commands_state_timeout_and_safe(ros):
    tether_node = node.TetherNode()
    assert sorted(tether_node.pins.items) == ['gun', 'tilt']          # the group is its controller's
    probe = rclpy.create_node('probe')
    states = []
    probe.create_subscription(JointState, '/pins/state', states.append, 10)
    gun = probe.create_publisher(Float64, '/pins/gun', 10)
    tilt = probe.create_publisher(Float64, '/pins/tilt', 10)
    spin_until([tether_node, probe], lambda: gun.get_subscription_count() and tilt.get_subscription_count())
    gun.publish(Float64(data=1.0))
    tilt.publish(Float64(data=1800.0))

    def held():
        return states and dict(zip(states[-1].name, states[-1].position)) == {'gun': 1.0, 'tilt': 1800.0}
    assert spin_until([tether_node, probe], held)
    assert virtual.LINES['main/1'].value is True
    assert virtual.LINES['main/2'].value == (20_000_000, 1_800_000)
    # No gun command for its timeout: back to safe; the servo has no timeout and holds.
    assert spin_until([tether_node, probe], lambda: virtual.LINES['main/1'].value is False, 2.0)
    assert virtual.LINES['main/2'].value == (20_000_000, 1_800_000)
    client = probe.create_client(Trigger, '/pins/safe')
    future = client.call_async(Trigger.Request())
    assert spin_until([tether_node, probe], future.done)
    assert future.result().success and virtual.LINES['main/2'].value == (20_000_000, 1_500_000)
    tether_node.destroy_node()
    assert virtual.LINES == {}
    probe.destroy_node()


def test_a_held_pin_is_skipped_unless_named(ros):
    other = claim.claim(pinmap.load(), ['gun'])
    tether_node = node.TetherNode()
    assert sorted(tether_node.pins.items) == ['tilt']
    tether_node.destroy_node()
    with pytest.raises(claim.Busy, match='gun'):
        node.TetherNode(parameter_overrides=[rclpy.parameter.Parameter('owns', value=['gun'])])
    other.close()
