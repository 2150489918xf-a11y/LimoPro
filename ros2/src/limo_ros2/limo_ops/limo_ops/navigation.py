"""P1 Action adapter, executable only on domain 77 / loopback / mock Action name."""

import argparse
import json
import math
import os
from pathlib import Path
import time
import uuid
import xml.etree.ElementTree as ET

import rclpy
from action_msgs.msg import GoalStatusArray
from geometry_msgs.msg import PoseStamped, PoseWithCovarianceStamped
from nav2_msgs.action import NavigateToPose
from rcl_interfaces.msg import Log
from rclpy.action import ActionClient
from rclpy.node import Node
from rclpy.qos import QoSProfile, ReliabilityPolicy, DurabilityPolicy
from std_msgs.msg import String
from std_srvs.srv import Trigger

from .model import Tasks, TERMINAL, valid_pose


ACTION = '/ops_test/navigate_to_pose'
INITIAL_POSE = '/ops_test/initialpose'


def require_isolated_environment():
    if (os.environ.get('ROS_DOMAIN_ID') != '77' or os.environ.get('ROS_LOCALHOST_ONLY') != '1'
            or os.environ.get('RMW_IMPLEMENTATION') != 'rmw_cyclonedds_cpp'):
        raise RuntimeError('Prototype requires domain 77, localhost-only Cyclone DDS')
    root = ET.fromstring(os.environ.get('CYCLONEDDS_URI', ''))
    domains = root.findall('Domain')
    if root.tag != 'CycloneDDS' or len(domains) != 1 or domains[0].get('id') not in [None, 'any', '77']:
        raise RuntimeError('DDS configuration must apply to the isolated domain')
    if domains[0].findtext('Id') not in [None, 'any', '77']:
        raise RuntimeError('DDS configuration domain does not match the isolated domain')
    checks = {'NetworkInterfaceAddress': 'lo', 'AllowMulticast': 'false', 'Transport': 'udp'}
    for tag, value in checks.items():
        found = root.findall('.//' + tag)
        if len(found) != 1 or found[0].text != value:
            raise RuntimeError('Prototype requires explicit loopback IPv4 and no multicast')
    peers = root.findall('.//Peer')
    if not peers or any(p.get('address') != '127.0.0.1' for p in peers):
        raise RuntimeError('Only localhost peers allowed')


def pose_fields(msg):
    return {'frame_id': msg.header.frame_id,
            'position': {k: getattr(msg.pose.position, k) for k in ['x', 'y', 'z']},
            'orientation': {k: getattr(msg.pose.orientation, k) for k in ['x', 'y', 'z', 'w']}}


class Navigation(Node):
    def __init__(self, journal, ready=lambda: (False, 'No supervisor readiness provider'), ack_timeout=5.0,
                 validation_id=None):
        require_isolated_environment()
        super().__init__('ops_navigation_isolated', enable_rosout=False)
        self.journal_path = Path(journal)
        self.journal_path.parent.mkdir(parents=True, exist_ok=True)
        self.journal = self.journal_path.open('x', encoding='utf-8', buffering=1)
        self.closed = False
        self.ready_provider = ready
        self.validation_id = validation_id or uuid.uuid4().hex
        self.client = ActionClient(self, NavigateToPose, ACTION)
        transient = QoSProfile(depth=1, reliability=ReliabilityPolicy.RELIABLE,
                               durability=DurabilityPolicy.TRANSIENT_LOCAL)
        self.context_pub = self.create_publisher(String, '/ops/navigation/context', 200)
        self.state_pub = self.create_publisher(String, '/ops/navigation/state', transient)
        self.event_pub = self.create_publisher(Log, '/ops/navigation/events', 200)
        self.goal_pub = self.create_publisher(PoseStamped, '/ops/navigation/goal', transient)
        self.initial_pub = self.create_publisher(PoseWithCovarianceStamped, INITIAL_POSE, 10)
        self.handles = {}
        self.deadlines = {}
        self.feedback_at = {}
        self.server_active = set()
        self.external_announced = set()
        self.ack_timeout = ack_timeout
        self.tasks = Tasks(self.emit, self.ready, 'isolated-test-map')
        self.create_subscription(PoseStamped, '/ops/navigation/request_goal', self.pose_request, 10)
        self.create_subscription(String, '/ops/navigation/request', self.json_request, 10)
        self.create_subscription(String, '/ops/navigation/request_cancel', self.cancel_request, 10)
        self.create_subscription(PoseWithCovarianceStamped, '/ops/localization/request_initial_pose',
                                 self.initial_request, 10)
        self.create_subscription(GoalStatusArray, ACTION + '/_action/status', self.server_status,
                                 QoSProfile(depth=1, reliability=ReliabilityPolicy.RELIABLE,
                                            durability=DurabilityPolicy.TRANSIENT_LOCAL))
        self.create_service(Trigger, '/ops/navigation/get_state', self.get_state)
        self.create_timer(.05, self.check_timeouts)
        self.tasks.event('adapter_started', detail={'isolated': True, 'action': ACTION,
                                                   'production_control_enabled': False})

    def ready(self):
        ready, reason = self.ready_provider()
        owned = {t['action_uuid'] for t in self.tasks.tasks.values()}
        if self.server_active - owned:
            return False, 'external_task_active'
        return (ready, reason) if not ready else (self.client.server_is_ready(), 'action_unavailable')

    def publish_state(self):
        self.state_pub.publish(String(data=json.dumps(self.snapshot(), allow_nan=False)))

    def snapshot(self):
        return dict(self.tasks.snapshot(), test_only=True, action=ACTION,
                    initial_pose_output=INITIAL_POSE, validation_id=self.validation_id)

    def emit(self, event):
        serialized = json.dumps(event, ensure_ascii=False, allow_nan=False)
        self.journal.write(serialized + '\n')
        self.context_pub.publish(String(data=serialized))
        log = Log()
        log.stamp = self.get_clock().now().to_msg()
        log.name = 'ops_navigation_isolated'
        # Foxy generates byte-valued constants, while the uint8 setter needs int.
        log.level = 30 if event['event'] in ['rejected', 'unknown', 'cancel_rejected',
                                            'invalid_request', 'external_task_detected'] else 20
        task = event.get('task') or {}
        log.msg = '{} task={} uuid={} {}'.format(event['event'], task.get('task_id'),
                                               task.get('action_uuid'), json.dumps(event['detail']))
        self.event_pub.publish(log)
        # Tasks.event assigns the latest event before invoking this callback.
        if hasattr(self, 'tasks'):
            self.publish_state()

    def json_request(self, msg):
        try:
            if len(msg.data.encode('utf-8')) > 16384:
                raise ValueError('Request too large')
            value = json.loads(msg.data)
            self.submit(value['pose'], value['request_id'], 'structured_topic')
        except (ValueError, TypeError, KeyError, RuntimeError) as exc:
            self.tasks.event('invalid_request', detail={'reason': str(exc)})

    def pose_request(self, msg):
        try:
            self.submit(pose_fields(msg), uuid.uuid4().hex, 'pose_topic',
                        {'sec': msg.header.stamp.sec, 'nanosec': msg.header.stamp.nanosec})
        except (ValueError, RuntimeError) as exc:
            self.tasks.event('invalid_request', detail={'reason': str(exc)})

    def submit(self, pose, request_id, source, client_stamp=None):
        task, send = self.tasks.submit(pose, request_id, source)
        if not send:
            self.tasks.event('request_not_sent', task)
            return task
        task_id = task['task_id']
        pose = task['pose']  # Model normalizes JSON integer coordinates to ROS doubles.
        task['client_stamp'] = client_stamp  # Preserve input time, don't trust it as robot time.
        goal = NavigateToPose.Goal()
        goal.pose.header.frame_id = 'map'
        goal.pose.header.stamp = self.get_clock().now().to_msg()
        for key, value in pose['position'].items():
            setattr(goal.pose.pose.position, key, value)
        for key, value in pose['orientation'].items():
            setattr(goal.pose.pose.orientation, key, value)
        task['sent_stamp'] = {'sec': goal.pose.header.stamp.sec,
                              'nanosec': goal.pose.header.stamp.nanosec}
        try:
            future = self.client.send_goal_async(goal, feedback_callback=lambda msg: self.feedback(task_id, msg))
            self.deadlines[(task_id, 'send')] = time.monotonic() + self.ack_timeout
            future.add_done_callback(lambda response: self.accepted(task_id, goal.pose, response))
        except Exception as exc:
            self.tasks.uncertain(task_id, 'send_exception:' + str(exc))
        return task

    def accepted(self, task_id, pose, future):
        self.deadlines.pop((task_id, 'send'), None)
        try:
            handle = future.result()
            if not handle.accepted:
                self.tasks.rejected(task_id, 'action_server_rejected')
                return
            self.handles[task_id] = handle
            cancel = self.tasks.accepted(task_id, bytes(handle.goal_id.uuid).hex())
            self.goal_pub.publish(pose)
            handle.get_result_async().add_done_callback(lambda response: self.result(task_id, response))
            if cancel:
                self.send_cancel(task_id)
        except Exception as exc:
            self.tasks.uncertain(task_id, 'acceptance_exception:' + str(exc))

    def result(self, task_id, future):
        try:
            response = future.result()
            self.tasks.finish(task_id, response.status)
            task = self.tasks.get(task_id)
            if task and task['state'] in TERMINAL:
                self.handles.pop(task_id, None)
                self.feedback_at.pop(task_id, None)
                self.deadlines.pop((task_id, 'cancel'), None)
        except Exception as exc:
            self.tasks.uncertain(task_id, 'result_exception:' + str(exc))

    def feedback(self, task_id, msg):
        now = time.monotonic()
        if now - self.feedback_at.get(task_id, 0) < .2:
            return
        value = msg.feedback
        distance = float(value.distance_remaining)
        if not math.isfinite(distance):
            self.tasks.event('invalid_feedback', self.tasks.get(task_id))
            return
        self.feedback_at[task_id] = now
        self.tasks.feedback(task_id, {'distance_remaining': distance,
                                     'number_of_recoveries': value.number_of_recoveries,
                                     'navigation_time_sec': value.navigation_time.sec +
                                                            value.navigation_time.nanosec / 1e9})

    def cancel_request(self, msg):
        try:
            if len(msg.data) > 1024:
                raise ValueError('Cancel request too large')
            value = json.loads(msg.data)
            task_id = value['task_id']
            if not isinstance(task_id, str):
                raise ValueError('task_id must be a string')
            if self.tasks.cancel(task_id):
                self.send_cancel(task_id)
        except (ValueError, TypeError, KeyError) as exc:
            self.tasks.event('invalid_request', detail={'reason': str(exc)})

    def send_cancel(self, task_id):
        handle = self.handles.get(task_id)
        if not handle:
            self.tasks.uncertain(task_id, 'Owned Action handle unavailable')
            return
        try:
            future = handle.cancel_goal_async()
            self.deadlines[(task_id, 'cancel')] = time.monotonic() + self.ack_timeout
            future.add_done_callback(lambda response: self.canceled(task_id, response))
        except Exception as exc:
            self.tasks.uncertain(task_id, 'cancel_exception:' + str(exc))

    def canceled(self, task_id, future):
        self.deadlines.pop((task_id, 'cancel'), None)
        try:
            response = future.result()
            task = self.tasks.get(task_id)
            acknowledged = bool(task and any(bytes(g.goal_id.uuid).hex() == task['action_uuid']
                                            for g in response.goals_canceling))
            self.tasks.cancel_response(task_id, acknowledged)
        except Exception as exc:
            self.tasks.uncertain(task_id, 'cancel_response_exception:' + str(exc))

    def check_timeouts(self):
        now = time.monotonic()
        for key, deadline in list(self.deadlines.items()):
            if deadline <= now:
                self.deadlines.pop(key)
                self.tasks.uncertain(key[0], key[1] + '_response_timeout')

    def server_status(self, msg):
        self.server_active = {bytes(s.goal_info.goal_id.uuid).hex()
                              for s in msg.status_list if s.status in [1, 2, 3]}
        owned = {t['action_uuid'] for t in self.tasks.tasks.values()}
        if any(t['state'] == 'sending' for t in self.tasks.tasks.values()):
            return  # Acceptance and status delivery can race; wait for owned UUID.
        external = self.server_active - owned
        for goal_uuid in external - self.external_announced:
            self.tasks.event('external_task_detected', detail={'action_uuid': goal_uuid,
                                                              'original_goal_known': False})
        self.external_announced = external

    def initial_request(self, msg):
        try:
            pose = PoseStamped()
            pose.header = msg.header
            pose.pose = msg.pose.pose
            valid_pose(pose_fields(pose))
            covariance = list(msg.pose.covariance)
            if (not all(math.isfinite(v) for v in covariance)
                    or any(covariance[i*6+i] < 0 for i in range(6))):
                raise ValueError('Invalid initial-pose covariance')
            ready, reason = self.ready()
            if not ready or self.tasks.active_id:
                raise ValueError('Initial pose not allowed: ' + ('active_task' if self.tasks.active_id else reason))
            self.tasks.event('initial_pose_requested', detail={'pose': pose_fields(pose),
                                                              'covariance': covariance})
            msg.header.stamp = self.get_clock().now().to_msg()
            self.initial_pub.publish(msg)
            self.tasks.event('initial_pose_published', detail={'output': INITIAL_POSE,
                                                              'localization_accuracy_verified': False})
        except (ValueError, TypeError) as exc:
            self.tasks.event('invalid_initial_pose', detail={'reason': str(exc)})

    def get_state(self, request, response):
        response.success = True
        response.message = json.dumps(self.snapshot(), allow_nan=False)
        return response

    def close(self):
        if not self.closed:
            self.tasks.event('adapter_stopped', detail={'active_task_id': self.tasks.active_id,
                                                       'active_task_automatically_canceled': False})
            self.journal.close()
            self.closed = True
        self.client.destroy()
        self.destroy_node()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--journal', required=True, type=Path)
    parser.add_argument('--isolated-test', action='store_true', help='Required; no production entry point exists yet')
    args = parser.parse_args()
    if not args.isolated_test:
        parser.error('Only --isolated-test is supported in P1; production readiness is not implemented')
    require_isolated_environment()
    rclpy.init(args=[])
    node = Navigation(args.journal, ready=lambda: (True, 'isolated_test_fixture'))
    try:
        rclpy.spin(node)
    except KeyboardInterrupt:
        pass
    finally:
        node.close()
        if rclpy.ok():
            rclpy.shutdown()


if __name__ == '__main__':
    main()
