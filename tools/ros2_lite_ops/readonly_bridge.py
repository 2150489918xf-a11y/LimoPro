#!/usr/bin/env python3
"""Run verified Foxy rosbridge with read access and optional /goal_pose only."""

import argparse
import math
import os
from pathlib import Path
import runpy
import signal
import socket
import subprocess
import sys
import time


READ_SERVICES = {
    '/rosapi/topics', '/rosapi/topics_and_raw_types', '/rosapi/topic_type',
    '/rosapi/topics_for_type', '/rosapi/services', '/rosapi/service_type',
    '/rosapi/services_for_type', '/rosapi/nodes', '/rosapi/node_details',
    '/rosapi/publishers', '/rosapi/subscribers', '/rosapi/get_time',
}


def goal_pose(message):
    """Validate an explicitly enabled goal before any ROS message is published."""
    if message.get('topic') != '/goal_pose' or message.get('latch', False):
        raise ValueError('Only non-latched /goal_pose publishing is enabled')
    value = message.get('msg', {})
    if value.get('header', {}).get('frame_id') != 'map':
        raise ValueError('Goal frame_id must be map')
    pose = value.get('pose', {})
    position, orientation = pose.get('position', {}), pose.get('orientation', {})
    values = []
    for source, keys in [(position, 'xyz'), (orientation, 'xyzw')]:
        for key in keys:
            number = source.get(key)
            if isinstance(number, bool) or not isinstance(number, (int, float)):
                raise ValueError('Goal position/orientation must contain numeric values')
            try:
                number = float(number)
            except OverflowError:
                raise ValueError('Goal values must be finite')
            if not math.isfinite(number):
                raise ValueError('Goal values must be finite')
            values.append(number)
    x, y, z, qx, qy, qz, qw = values
    if abs(z) > .001 or abs(qx) > .001 or abs(qy) > .001:
        raise ValueError('Goal must be a planar pose')
    if abs(qx*qx + qy*qy + qz*qz + qw*qw - 1.) > .001:
        raise ValueError('Goal quaternion must have unit length')
    return x, y, z, qx, qy, qz, qw


def trigger_typedef(response=False):
    """Canonical std_srvs/Trigger schema; old rosapi crashes introspecting bool."""
    return {'type': 'std_srvs/Trigger_Response' if response else 'std_srvs/Trigger_Request',
            'fieldnames': ['success', 'message'] if response else [],
            'fieldtypes': ['bool', 'string'] if response else [],
            'fieldarraylen': [-1, -1] if response else [],
            'examples': ['False', ''] if response else [],
            'constnames': [], 'constvalues': []}


def bridge_worker(prefix, address, port, allow_goal_pose=False):
    from rosbridge_library.capability import Capability
    from rosbridge_library.capabilities.call_service import CallService
    from rosbridge_library.capabilities.defragmentation import Defragment
    from rosbridge_library.capabilities.subscribe import Subscribe
    from rosbridge_library.rosbridge_protocol import RosbridgeProtocol
    navigation_cancel = None

    class ReadService(CallService):
        def call_service(self, message):
            if message.get('service') == '/ops/navigation/cancel_current':
                self.protocol.node_handle.get_logger().info(
                    'NAV_CANCEL_CALL id={} protocol_received_at_ns={}'.format(
                        message.get('id'), self.protocol.node_handle.get_clock().now().nanoseconds))
            cancel_services = {'/ops/navigation/cancel_current', '/ops/navigation/get_cancel_state'}
            allowed = READ_SERVICES | (cancel_services if allow_goal_pose else set())
            metadata = {'/rosapi/service_request_details', '/rosapi/service_response_details'}
            args = message.get('args', {})
            trigger_metadata = (allow_goal_pose and message.get('service') in metadata and
                                isinstance(args, dict) and
                                args.get('type') in ('std_srvs/Trigger', 'std_srvs/srv/Trigger'))
            if trigger_metadata:
                self.protocol.send({
                    'op': 'service_response', 'id': message.get('id'),
                    'service': message['service'], 'result': True,
                    'values': {'typedefs': [trigger_typedef(
                        message['service'].endswith('service_response_details'))]}})
                return
            if message.get('service') not in allowed and not trigger_metadata:
                reason = 'Service is not in the viewer allowlist'
                self.protocol.log('error', reason, message.get('id'))
                self.protocol.send({'op': 'service_response', 'id': message.get('id'),
                                    'service': message.get('service'), 'result': False,
                                    'values': {'message': reason}})
                return
            return super().call_service(message)

    class GoalPublisher(Capability):
        """One exact topic; no generic ROS publishers, service writes or latched goals."""

        def __init__(self, protocol):
            nonlocal navigation_cancel
            super().__init__(protocol)
            if navigation_cancel is None:
                from navigation_cancel import NavigationCancel
                navigation_cancel = NavigationCancel(protocol.node_handle)
            from lifecycle_msgs.srv import GetState
            from geometry_msgs.msg import PoseStamped
            from rclpy.qos import QoSProfile, DurabilityPolicy, ReliabilityPolicy
            self.client = protocol.node_handle.create_client(GetState, '/bt_navigator/get_state')
            # Create on connection so DDS discovery can finish before the first click.
            # Volatile durability prevents old goals being replayed to late subscribers.
            self.publisher = protocol.node_handle.create_publisher(
                PoseStamped, '/goal_pose', QoSProfile(
                    depth=1, durability=DurabilityPolicy.VOLATILE,
                    reliability=ReliabilityPolicy.RELIABLE))
            self.pending = None
            self.closed = False
            self.timer = protocol.node_handle.create_timer(.1, self.check_timeout)
            protocol.register_operation('advertise', self.advertise)
            protocol.register_operation('unadvertise', lambda _: None)
            protocol.register_operation('publish', self.publish)

        def status(self, message, level, text):
            self.protocol.log(level, text, message.get('id'))
            self.protocol.send({'op': 'status', 'level': level, 'id': message.get('id'),
                                'msg': text})

        def advertise(self, message):
            # The 3D panel also advertises its unused default tools. Ignore those
            # declarations, creating no publishers; an actual disallowed publish
            # is explicitly rejected below.
            if message.get('topic') != '/goal_pose':
                return
            if message.get('type') not in ('geometry_msgs/PoseStamped',
                                            'geometry_msgs/msg/PoseStamped'):
                self.status(message, 'error', '/goal_pose requires geometry_msgs/PoseStamped')
            elif message.get('latch', False):
                self.status(message, 'error', 'Latched goals are not allowed')

        def publish(self, message):
            try:
                values = goal_pose(message)
            except (ValueError, TypeError, AttributeError) as exc:
                self.status(message, 'error', str(exc))
                return
            if self.pending:
                self.status(message, 'error', 'Previous goal is still being checked')
                return
            if not self.client.service_is_ready():
                self.status(message, 'error', 'Nav2 state service is unavailable')
                return
            from lifecycle_msgs.srv import GetState
            future = self.client.call_async(GetState.Request())
            self.pending = (future, time.monotonic(), message)

            def ready(done):
                if self.closed or not self.pending or self.pending[0] is not done:
                    return
                expired = time.monotonic() - self.pending[1] > 2.
                self.pending = None
                try:
                    if expired:
                        raise ValueError('Nav2 state response arrived after the 2 second deadline')
                    state = done.result().current_state
                    if state.id != 3:
                        raise ValueError('bt_navigator is not active: ' + state.label)
                    from geometry_msgs.msg import PoseStamped
                    node = self.protocol.node_handle
                    if not any(i.node_name == 'bt_navigator' for i in
                               node.get_subscriptions_info_by_topic('/goal_pose')):
                        raise ValueError('bt_navigator has no discovered /goal_pose subscription')
                    goal = PoseStamped()
                    goal.header.frame_id = 'map'
                    goal.header.stamp = node.get_clock().now().to_msg()
                    (goal.pose.position.x, goal.pose.position.y, goal.pose.position.z,
                     goal.pose.orientation.x, goal.pose.orientation.y,
                     goal.pose.orientation.z, goal.pose.orientation.w) = values
                    self.publisher.publish(goal)
                    self.status(message, 'info', 'Forwarded /goal_pose x={} y={}; '
                                'watch Nav2 action status for acceptance/result'.format(*values[:2]))
                except Exception as exc:
                    self.status(message, 'error', 'Goal was not forwarded: ' + str(exc))

            future.add_done_callback(ready)

        def check_timeout(self):
            if self.pending and time.monotonic() - self.pending[1] > 2.:
                future, _, message = self.pending
                self.pending = None
                future.cancel()
                self.status(message, 'error', 'Nav2 state check timed out; goal was not forwarded')

        def finish(self):
            self.closed = True
            if self.pending:
                self.pending[0].cancel()
                self.pending = None
            node = self.protocol.node_handle
            node.destroy_timer(self.timer)
            node.destroy_client(self.client)
            if self.publisher is not None:
                node.destroy_publisher(self.publisher)

    # Exclude generic Publish, Advertise, AdvertiseService and UnadvertiseService.
    # Do not change the installed upstream files or rely on a shared topic glob,
    # which would permit publishing on every topic allowed for subscription.
    RosbridgeProtocol.rosbridge_capabilities = [ReadService, Subscribe, Defragment]
    if allow_goal_pose:
        RosbridgeProtocol.rosbridge_capabilities.append(GoalPublisher)
    sys.argv = [str(prefix / 'lib/rosbridge_server/rosbridge_websocket'), '--ros-args',
                '-p', 'address:=' + address, '-p', 'port:=' + str(port),
                '-p', 'unregister_timeout:=1.0']
    runpy.run_path(sys.argv[0], run_name='__main__')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dependency-prefix', required=True, type=Path)
    parser.add_argument('--address', required=True, help='Explicit local interface IP to listen on')
    parser.add_argument('--port', type=int, default=9090)
    parser.add_argument('--log-dir', type=Path)
    parser.add_argument('--allow-goal-pose', action='store_true',
                        help='Explicitly enable validated /goal_pose requests to active Nav2')
    parser.add_argument('--bridge-worker', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args()
    if os.name != 'posix':
        parser.error('Run on the Linux ROS robot')
    prefix = args.dependency_prefix.resolve()
    for rel in ['lib/rosapi/rosapi_node', 'lib/rosbridge_server/rosbridge_websocket']:
        if not (prefix / rel).is_file():
            parser.error('Missing verified dependency: ' + str(prefix / rel))
    if args.address in ['', '0.0.0.0', '::'] or not 1024 <= args.port <= 65535:
        parser.error('Use an explicit local interface IP and a port between 1024 and 65535')
    if args.bridge_worker:
        bridge_worker(prefix, args.address, args.port, args.allow_goal_pose)
        return 0
    if args.log_dir is None:
        parser.error('--log-dir is required')
    # Fail before starting ROS children if another server already owns the port.
    with socket.socket() as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        probe.bind((args.address, args.port))
    args.log_dir.mkdir(parents=True, exist_ok=False)
    children, logs = [], []
    stopping = False

    def stop(*_):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)
    try:
        worker = [sys.executable, str(Path(__file__).resolve()),
                  '--dependency-prefix', str(prefix), '--address', args.address,
                  '--port', str(args.port), '--bridge-worker']
        if args.allow_goal_pose:
            worker.append('--allow-goal-pose')
        commands = [
            ('rosapi', [str(prefix / 'lib/rosapi/rosapi_node')]),
            ('bridge', worker),
        ]
        for name, command in commands:
            log = (args.log_dir / (name + '.log')).open('wb')
            logs.append(log)
            children.append(subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT,
                                             start_new_session=True))
        print('VIEW ws://{}:{} ROS_DOMAIN_ID={} allow_goal_pose={}'.format(
            args.address, args.port, os.environ.get('ROS_DOMAIN_ID', '0'),
            args.allow_goal_pose), flush=True)
        while not stopping:
            if any(p.poll() is not None for p in children):
                raise RuntimeError('A viewer child exited; inspect ' + str(args.log_dir))
            time.sleep(.2)
    finally:
        for process in reversed(children):
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGINT)
                try:
                    process.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    os.killpg(process.pid, signal.SIGTERM)
                    process.wait(timeout=5)
        for log in logs:
            log.close()
        print('READ_ONLY_VIEW_STOPPED', flush=True)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
