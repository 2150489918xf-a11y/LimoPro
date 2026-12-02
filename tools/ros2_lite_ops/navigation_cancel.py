"""Cancel the unique active Nav2 UUID without exposing cancel-all or generic writes."""

import json
import time


STATUS_NAMES = {0: 'UNKNOWN', 1: 'ACCEPTED', 2: 'EXECUTING', 3: 'CANCELING',
                4: 'SUCCEEDED', 5: 'CANCELED', 6: 'ABORTED'}


def unique_active_goal(statuses):
    """Return (nonzero UUID bytes, status), refusing ambiguous active tasks."""
    active = {}
    for identity, status in statuses:
        if status not in (1, 2, 3):
            continue
        identity = bytes(identity)
        if len(identity) != 16 or not any(identity):
            raise ValueError('Invalid active goal UUID; cancel-all is never allowed')
        active[identity] = status
    if not active:
        raise ValueError('No active Nav2 navigation task')
    if len(active) != 1:
        raise ValueError('Multiple active Nav2 tasks; refusing ambiguous cancellation')
    return next(iter(active.items()))


class NavigationCancel:
    """Shared across WebSocket connections; scope is Nav2, not browser ownership."""

    def __init__(self, node):
        from action_msgs.msg import GoalStatusArray
        from action_msgs.srv import CancelGoal
        from rclpy.qos import QoSProfile, DurabilityPolicy, ReliabilityPolicy
        from std_msgs.msg import String
        from std_srvs.srv import Trigger
        self.node = node
        self.statuses = []
        self.status_seen = False
        self.status_received_at_ns = None
        self.observed_goals = {}
        self.target = None
        self.pending = None
        self.last_event = None
        self.final_outcome = None
        self.sequence = 0
        transient = QoSProfile(depth=1, durability=DurabilityPolicy.TRANSIENT_LOCAL,
                               reliability=ReliabilityPolicy.RELIABLE)
        self.publisher = node.create_publisher(String, '/ops/navigation/cancel_state', transient)
        self.client = node.create_client(CancelGoal, '/navigate_to_pose/_action/cancel_goal')
        self.subscription = node.create_subscription(
            GoalStatusArray, '/navigate_to_pose/_action/status', self.status, transient)
        self.cancel_service = node.create_service(
            Trigger, '/ops/navigation/cancel_current', self.cancel)
        self.state_service = node.create_service(
            Trigger, '/ops/navigation/get_cancel_state', self.get_state)
        self.timer = node.create_timer(.1, self.check_timeout)
        self.event('ready', detail='Cancels unique current Nav2 task regardless of goal source')

    def snapshot(self):
        return {'scope': 'unique_current_nav2_goal_any_source',
                'status_received': self.status_seen,
                'snapshot_at_ns': self.node.get_clock().now().nanoseconds,
                'status_received_at_ns': self.status_received_at_ns,
                'observed_goals': list(self.observed_goals.values()),
                'active_goals': [{'uuid': identity.hex(), 'status': status}
                                 for identity, status in self.statuses if status in (1, 2, 3)],
                'selected_uuid': self.target.hex() if self.target else None,
                'final_outcome': self.final_outcome,
                'last_event': self.last_event}

    def publish_state(self):
        from std_msgs.msg import String
        self.publisher.publish(String(data=json.dumps(self.snapshot())))

    def event(self, name, identity=None, **detail):
        self.sequence += 1
        self.last_event = {'sequence': self.sequence, 'time_ns': self.node.get_clock().now().nanoseconds,
                           'event': name, 'uuid': identity.hex() if identity else None,
                           'detail': detail}
        self.publish_state()
        self.node.get_logger().info('NAV_CANCEL ' + json.dumps(self.last_event))

    def status(self, message):
        statuses = [(bytes(s.goal_info.goal_id.uuid), s.status) for s in message.status_list]
        changed = not self.status_seen or statuses != self.statuses
        self.status_seen = True
        self.status_received_at_ns = self.node.get_clock().now().nanoseconds
        for entry in message.status_list:
            identity = bytes(entry.goal_info.goal_id.uuid).hex()
            previous = self.observed_goals.get(identity)
            if previous is None or previous['status'] != entry.status:
                observation = {
                    'uuid': identity, 'status': entry.status,
                    'status_name': STATUS_NAMES.get(entry.status, 'UNKNOWN'),
                    'accepted_at_ns': (entry.goal_info.stamp.sec * 1000000000 +
                                       entry.goal_info.stamp.nanosec),
                    # An observation timestamp is not the server's transition timestamp.
                    'observed_at_ns': self.status_received_at_ns,
                }
                self.observed_goals[identity] = observation
                self.node.get_logger().info('NAV_GOAL_STATUS ' + json.dumps(observation))
        # Bound historical diagnostics; currently active UUIDs must remain available.
        active_ids = {identity.hex() for identity, status in statuses if status in (1, 2, 3)}
        historical = [identity for identity in self.observed_goals if identity not in active_ids]
        for identity in historical[:-16]:
            del self.observed_goals[identity]
        self.statuses = statuses
        if self.target:
            for identity, status in self.statuses:
                if identity == self.target and status in (4, 5, 6):
                    self.final_outcome = {'uuid': identity.hex(), 'status': status}
                    self.target = None
                    self.event({4: 'goal_succeeded', 5: 'goal_canceled', 6: 'goal_aborted'}[status],
                               identity, final_status=status)
                    return
        if changed:
            self.publish_state()

    def get_state(self, request, response):
        response.success = True
        response.message = json.dumps(self.snapshot())
        return response

    def cancel(self, request, response):
        from action_msgs.srv import CancelGoal
        self.node.get_logger().info('NAV_CANCEL_EVALUATE ' + json.dumps(self.snapshot()))
        try:
            if not self.status_seen:
                raise ValueError('Nav2 status has not been received yet')
            identity, status = unique_active_goal(self.statuses)
            if status == 3:
                response.success = True
                response.message = 'Task {} is already canceling; wait for final status'.format(identity.hex())
                return response
            if self.pending:
                response.success = True
                response.message = 'A cancellation is already awaiting its response'
                return response
            if not self.client.service_is_ready():
                raise ValueError('Nav2 cancel service is unavailable')
            cancel = CancelGoal.Request()
            cancel.goal_info.goal_id.uuid = list(identity)
            # Nonzero exact UUID + zero stamp selects just this goal, never all goals.
            future = self.client.call_async(cancel)
            self.pending = (future, time.monotonic(), identity)
            self.target = identity
            self.final_outcome = None
            self.event('cancel_requested', identity)
            response.success = True
            response.message = ('Cancel requested for {}. This is not a final canceled result; '
                                'watch /ops/navigation/cancel_state or Nav2 status.').format(identity.hex())

            def done(result):
                late = not self.pending or self.pending[0] is not result
                if not late:
                    self.pending = None
                try:
                    value = result.result()
                    acknowledged = value.return_code == 0 and any(
                        bytes(g.goal_id.uuid) == identity for g in value.goals_canceling)
                    self.event('cancel_acknowledged' if acknowledged else 'cancel_rejected',
                               identity, return_code=value.return_code, late_response=late,
                               final_canceled=False)
                except Exception as exc:
                    self.event('cancel_response_unknown', identity, reason=str(exc))

            future.add_done_callback(done)
        except (ValueError, RuntimeError) as exc:
            response.success = False
            response.message = str(exc)
            latest = max(self.observed_goals.values(),
                         key=lambda item: (item['observed_at_ns'], item['accepted_at_ns']),
                         default=None)
            if latest is not None and not any(status in (1, 2, 3) for _, status in self.statuses):
                response.message += '; last observed task {} is {}'.format(
                    latest['uuid'], latest['status_name'])
            self.event('cancel_not_sent', reason=str(exc), last_observed_goal=latest)
        return response

    def check_timeout(self):
        if self.pending and time.monotonic() - self.pending[1] > 5.:
            _, _, identity = self.pending
            self.pending = None
            self.event('cancel_response_unknown', identity, reason='response_timeout',
                       final_canceled=False)
