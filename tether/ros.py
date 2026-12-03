"""The ROS contract every pin owner shares, so a simulator or a log sees every pin the same way.

/pins/state (sensor_msgs/JointState): name[] the pin names an owner holds, position[] the value each holds
now in its kind's units (esc and servo µs, switch 1/0, pwm duty). Each owner publishes its own pins at the
pin map's rate and after each write it calls publish() for; readers merge by name. Pixel pins are not
numbers and are left out.
"""

STATE_TOPIC = '/pins/state'


class State:
    """/pins/state for the pins of PINS (claim.Pins) on NODE."""

    def __init__(self, node, pins, rate=None):
        from sensor_msgs.msg import JointState
        self.message = JointState
        self.node = node
        self.pins = pins
        self.publisher = node.create_publisher(JointState, STATE_TOPIC, 10)
        self.timer = node.create_timer(1.0 / float(rate or pins.map.rate), self.publish)

    def publish(self):
        names, values = [], []
        for name, value in self.pins.values().items():
            if isinstance(value, (bool, int, float)):
                names.append(name)
                values.append(float(value))
        message = self.message(name=names, position=values)
        message.header.stamp = self.node.get_clock().now().to_msg()
        self.publisher.publish(message)


def attach(node, pins, rate=None):
    """Publish PINS on /pins/state from NODE; returns the State (call .publish() right after a write)."""
    return State(node, pins, rate)
