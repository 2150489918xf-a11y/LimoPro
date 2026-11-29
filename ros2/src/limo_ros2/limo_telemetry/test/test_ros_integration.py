"""Exercise real ROS messages on isolated topics, never the vehicle command topic."""

import time
import unittest
import uuid

try:
    import rclpy
    from rclpy.executors import SingleThreadedExecutor
    from rclpy.node import Node
    from rclpy.parameter import Parameter
    from rclpy.qos import (
        DurabilityPolicy, QoSProfile, ReliabilityPolicy, qos_profile_sensor_data,
    )
    from geometry_msgs.msg import Twist
    from limo_msgs.msg import LimoStatus
    from nav_msgs.msg import Odometry
    from rviz_2d_overlay_msgs.msg import OverlayText
    from limo_telemetry.overlay_node import TelemetryOverlay
    HAVE_ROS = True
except ImportError:
    HAVE_ROS = False


@unittest.skipUnless(HAVE_ROS, 'Requires the built ROS workspace')
class OverlayIntegrationTest(unittest.TestCase):
    def test_live_values_then_stale_values(self):
        rclpy.init()
        prefix = '/telemetry_test_' + uuid.uuid4().hex[:8]
        overrides = {
            'odom_topic': prefix + '/odom',
            'cmd_vel_topic': prefix + '/command',
            'status_topic': prefix + '/status',
            'overlay_topic': prefix + '/overlay',
            'refresh_hz': 20.0,
            'odom_timeout': 0.3,
            'command_timeout': 0.3,
            'status_timeout': 0.4,
            'acceleration_tau': 0.0,
        }
        bridge = TelemetryOverlay(
            namespace=prefix,
            parameter_overrides=[Parameter(k, value=v) for k, v in overrides.items()])
        source = Node('source', namespace=prefix)
        executor = SingleThreadedExecutor()
        executor.add_node(bridge)
        executor.add_node(source)
        messages = []
        qos = QoSProfile(depth=1, reliability=ReliabilityPolicy.RELIABLE,
                         durability=DurabilityPolicy.TRANSIENT_LOCAL)
        subscription = source.create_subscription(
            OverlayText, prefix + '/overlay', messages.append, qos)
        odom_pub = source.create_publisher(Odometry, prefix + '/odom', qos_profile_sensor_data)
        cmd_pub = source.create_publisher(Twist, prefix + '/command', qos_profile_sensor_data)
        status_pub = source.create_publisher(LimoStatus, prefix + '/status', qos_profile_sensor_data)

        def wait_for(predicate, publish=None, timeout=4.0):
            deadline = time.monotonic() + timeout
            next_publish = 0.0
            while time.monotonic() < deadline:
                if publish and time.monotonic() >= next_publish:
                    publish()
                    next_publish = time.monotonic() + 0.05
                executor.spin_once(timeout_sec=0.02)
                if predicate():
                    return
            self.fail('Timed out waiting for overlay state')

        odom = Odometry()
        odom.header.stamp.sec = 100
        odom.twist.twist.linear.x = 0.2
        odom.twist.twist.angular.z = -0.1
        cmd = Twist()
        cmd.linear.x = 0.4
        status = LimoStatus()
        status.battery_voltage = 12.34
        status.error_code = 1

        def publish():
            odom_pub.publish(odom)
            cmd_pub.publish(cmd)
            status_pub.publish(status)

        try:
            wait_for(lambda: messages and '等待数据' in messages[-1].text)
            wait_for(lambda: messages and '+0.200' in messages[-1].text
                     and '12.34' in messages[-1].text, publish)
            odom.header.stamp.nanosec = 100000000
            odom.twist.twist.linear.x = 0.3
            wait_for(lambda: messages and '+1.000' in messages[-1].text, publish)
            self.assertIn('+0.400', messages[-1].text)
            self.assertIn('-0.100', messages[-1].text)
            self.assertIn('0x0001', messages[-1].text)
            self.assertEqual(messages[-1].horizontal_alignment, OverlayText.RIGHT)
            wait_for(lambda: messages and messages[-1].text.count('数据过期') >= 5
                     and '无近期指令' in messages[-1].text)
            self.assertNotIn('+0.300', messages[-1].text)
            self.assertNotIn('12.34', messages[-1].text)
            # The bridge publishes visualization only, not even a test command.
            self.assertFalse(any(name == prefix + '/command'
                                 for name, _ in source.get_publisher_names_and_types_by_node(
                                     bridge.get_name(), bridge.get_namespace())))
        finally:
            source.destroy_subscription(subscription)
            executor.remove_node(source)
            executor.remove_node(bridge)
            source.destroy_node()
            bridge.destroy_node()
            executor.shutdown()
            rclpy.shutdown()


if __name__ == '__main__':
    unittest.main()
