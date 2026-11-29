"""Subscribe to feedback only; publish visualization, never motion commands."""

import math
import time

import rclpy
from rclpy.clock import Clock, ClockType
from rclpy.node import Node
from rclpy.qos import (
    DurabilityPolicy, QoSProfile, ReliabilityPolicy, qos_profile_sensor_data,
)
from geometry_msgs.msg import Twist
from limo_msgs.msg import LimoStatus
from nav_msgs.msg import Odometry
from rviz_2d_overlay_msgs.msg import OverlayText

from .model import DEFAULT_ROWS, TelemetryModel, render_text


class TelemetryOverlay(Node):
    def __init__(self, **kwargs):
        super().__init__('telemetry_overlay', **kwargs)
        defaults = {
            'odom_topic': '/odom',
            'cmd_vel_topic': '/cmd_vel',
            'status_topic': '/limo_status',
            'overlay_topic': '/limo/telemetry_overlay',
            'refresh_hz': 5.0,
            'odom_timeout': 1.0,
            'command_timeout': 1.0,
            'status_timeout': 2.0,
            'acceleration_tau': 0.3,
            'acceleration_max_gap': 0.5,
            'title': 'LIMO 运行状态',
            'rows': list(DEFAULT_ROWS),
            'overlay_width': 370,
            'overlay_height': 330,
            'horizontal_distance': 16,
            'vertical_distance': 16,
            'horizontal_alignment': 'right',
            'vertical_alignment': 'top',
            'text_size': 14.0,
            'font': 'DejaVu Sans',
            'background_alpha': 0.88,
        }
        for name, value in defaults.items():
            self.declare_parameter(name, value)
        self.settings = {key: self.get_parameter(key).value for key in defaults}
        cfg = self.settings
        if not math.isfinite(cfg['refresh_hz']) or not 0 < cfg['refresh_hz'] <= 30:
            raise ValueError('refresh_hz must be between 0 and 30')
        if not cfg['rows'] or set(cfg['rows']) - set(DEFAULT_ROWS):
            raise ValueError('rows must select supported telemetry fields')
        if cfg['overlay_width'] <= 0 or cfg['overlay_height'] <= 0:
            raise ValueError('Overlay dimensions must be positive')
        if not math.isfinite(cfg['text_size']) or cfg['text_size'] <= 0:
            raise ValueError('text_size must be positive')
        if not 0 <= cfg['background_alpha'] <= 1:
            raise ValueError('background_alpha must be between 0 and 1')
        self.horizontal = {'left': OverlayText.LEFT, 'right': OverlayText.RIGHT,
                           'center': OverlayText.CENTER}[cfg['horizontal_alignment']]
        self.vertical = {'top': OverlayText.TOP, 'bottom': OverlayText.BOTTOM,
                         'center': OverlayText.CENTER}[cfg['vertical_alignment']]
        self.model = TelemetryModel(**{
            key: cfg[key] for key in (
                'odom_timeout', 'command_timeout', 'status_timeout',
                'acceleration_tau', 'acceleration_max_gap')})
        self.subscriptions_ = [
            self.create_subscription(
                Odometry, cfg['odom_topic'], self.on_odometry, qos_profile_sensor_data),
            self.create_subscription(
                Twist, cfg['cmd_vel_topic'], self.on_command, qos_profile_sensor_data),
            self.create_subscription(
                LimoStatus, cfg['status_topic'], self.on_status, qos_profile_sensor_data),
        ]
        qos = QoSProfile(depth=1, reliability=ReliabilityPolicy.RELIABLE,
                         durability=DurabilityPolicy.TRANSIENT_LOCAL)
        self.publisher_ = self.create_publisher(OverlayText, cfg['overlay_topic'], qos)
        # Freshness must still update when a simulated /clock pauses.
        self.steady_clock_ = Clock(clock_type=ClockType.STEADY_TIME)
        self.timer_ = self.create_timer(
            1.0 / cfg['refresh_hz'], self.publish_overlay, clock=self.steady_clock_)
        self.get_logger().info(
            'Read-only telemetry overlay: {} ({} Hz)'.format(
                cfg['overlay_topic'], cfg['refresh_hz']))

    def on_odometry(self, message):
        twist = message.twist.twist
        stamp = message.header.stamp.sec + message.header.stamp.nanosec * 1e-9
        self.model.update_odometry(
            twist.linear.x, twist.linear.y, twist.angular.z, stamp, time.monotonic())

    def on_command(self, message):
        self.model.update_command(message.linear.x, message.angular.z, time.monotonic())

    def on_status(self, message):
        self.model.update_status(
            message.battery_voltage, message.error_code, time.monotonic())

    def publish_overlay(self):
        cfg = self.settings
        message = OverlayText()
        message.action = OverlayText.ADD
        message.width = cfg['overlay_width']
        message.height = cfg['overlay_height']
        message.horizontal_distance = cfg['horizontal_distance']
        message.vertical_distance = cfg['vertical_distance']
        message.horizontal_alignment = self.horizontal
        message.vertical_alignment = self.vertical
        message.text_size = cfg['text_size']
        message.font = cfg['font']
        message.line_width = 1
        message.bg_color.r, message.bg_color.g, message.bg_color.b = 0.04, 0.07, 0.11
        message.bg_color.a = cfg['background_alpha']
        message.fg_color.r, message.fg_color.g, message.fg_color.b = 0.93, 0.96, 0.98
        message.fg_color.a = 1.0
        message.text = render_text(
            self.model, time.monotonic(), cfg['rows'], cfg['title'])
        self.publisher_.publish(message)


def main(args=None):
    rclpy.init(args=args)
    node = None
    try:
        node = TelemetryOverlay()
        rclpy.spin(node)
    except KeyboardInterrupt:
        pass
    finally:
        if node is not None:
            node.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()
