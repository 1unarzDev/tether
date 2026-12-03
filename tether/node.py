"""tether_node: drive named pins from ROS topics, with no code per device.

    ros2 run tether tether_node [--ros-args -p owns:="[gun, light]"]

It owns ``owns`` (pin and group names), else every pin of the map that is in no group (a group belongs to its
own controller, such as a thruster driver). A pin another process already holds is skipped with a warning
when not named in ``owns``, and refuses the start when named.

  /pins/<name>  std_msgs/Float64 in the pin's kind units (esc/servo µs, switch 0/1, pwm duty);
                std_msgs/UInt8MultiArray r,g,b,r,g,b... for a pixel pin
  /pins/state   what it holds (ros.py)
  /pins/safe    std_srvs/Trigger: every owned pin to its safe value

A pin with ``timeout`` in the pin map goes safe when no command came for that long; a switch with
``heartbeat`` flips while on. Ctrl+C or SIGTERM closes every pin safe.
"""

import signal
import time

import rclpy
from rclpy.node import Node
from std_msgs.msg import Float64, UInt8MultiArray
from std_srvs.srv import Trigger

from tether import claim, pinmap, ros


class TetherNode(Node):
    def __init__(self, **kwargs):
        super().__init__('tether_node', **kwargs)
        self.declare_parameter('owns', [''])
        self.declare_parameter('pin_map', '')
        owns = [name for name in self.get_parameter('owns').value if name]
        self.map = pinmap.load(self.get_parameter('pin_map').value or None)
        self.pins = self.claim(owns)
        self.last = {}
        self.stale = set()
        try:
            for name, pin in self.pins.items.items():
                if pin.kind.name == 'pixel':
                    self.create_subscription(UInt8MultiArray, f'/pins/{name}',
                                             lambda m, n=name: self.pixel(n, m), 10)
                else:
                    self.create_subscription(Float64, f'/pins/{name}', lambda m, n=name: self.command(n, m), 10)
                if pin.kind.name == 'switch' and pin.params['heartbeat']:
                    self.create_timer(0.5 / pin.params['heartbeat'], pin.beat)
            self.state = ros.attach(self, self.pins)
            self.create_service(Trigger, '/pins/safe', self.safe_service)
            self.create_timer(0.05, self.timeouts)
        except BaseException:
            self.pins.close()
            raise
        self.get_logger().info('tether_node owns ' + (', '.join(sorted(self.pins.items)) or 'nothing') +
                               f' ({self.map.file})')

    def claim(self, owns):
        """Named pins all at once (any failure refuses the start); by default each free ungrouped pin."""
        if owns:
            return claim.claim(self.map, owns)
        free = []
        for name in self.map.pins:
            if self.map.group_of(name):
                continue
            who = claim.holder(self.map.pins[name])
            if who:
                self.get_logger().warning(f'{name} is held by {who}; not owning it')
            else:
                free.append(name)
        return claim.claim(self.map, free)

    def command(self, name, message):
        pin = self.pins[name]
        value = message.data
        if pin.kind.name == 'switch':
            value = value >= 0.5
        self.write(pin, value)

    def pixel(self, name, message):
        data = list(message.data)
        self.write(self.pins[name], [data[i:i + 3] for i in range(0, len(data), 3)])

    def write(self, pin, value):
        try:
            pin.write(value)
        except (ValueError, TypeError) as error:
            self.get_logger().warning(f'/pins/{pin.name}: {error}', throttle_duration_sec=1.0)
            return
        self.last[pin.name] = time.monotonic()
        self.stale.discard(pin.name)
        self.state.publish()

    def timeouts(self):
        now = time.monotonic()
        for name, pin in self.pins.items.items():
            if pin.spec.timeout and name not in self.stale and now - self.last.get(name, 0) > pin.spec.timeout:
                self.stale.add(name)
                if pin.value != pin.kind.safe(pin.params):
                    pin.safe()
                    self.get_logger().info(f'{name}: no command for {pin.spec.timeout:g} s; safe')
                    self.state.publish()

    def safe_service(self, _request, response):
        try:
            self.pins.safe()
            response.success, response.message = True, 'every owned pin safe'
        except Exception as error:
            response.success, response.message = False, str(error)
        self.state.publish()
        return response

    def destroy_node(self):
        previous = {}
        for signum in (signal.SIGINT, signal.SIGTERM):
            try:
                previous[signum] = signal.signal(signum, signal.SIG_IGN)
            except ValueError:
                pass
        try:
            self.pins.close()
        finally:
            try:
                super().destroy_node()
            finally:
                for signum, handler in previous.items():
                    signal.signal(signum, handler)


def stop(_signum, _frame):
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    raise KeyboardInterrupt


def main(args=None):
    signal.signal(signal.SIGTERM, stop)
    rclpy.init(args=args)
    node = None
    try:
        node = TetherNode()
        rclpy.spin(node)
    except KeyboardInterrupt:
        pass
    finally:
        if node is not None:
            node.destroy_node()
        rclpy.try_shutdown()


if __name__ == '__main__':
    main()
