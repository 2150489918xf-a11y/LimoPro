"""Opt-in real Foxy Action transport, mock server only, no chassis process."""

import json
import os
import threading
import time

import pytest


pytestmark = pytest.mark.skipif(os.environ.get('LIMO_OPS_ISOLATED_TEST') != '1',
                                reason='Opt-in isolated ROS tests')


def wait_for(predicate, timeout=5):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return
        time.sleep(.02)
    raise AssertionError('Timed out waiting for isolated Action transition')


@pytest.fixture
def system(tmp_path):
    import rclpy
    from rclpy.node import Node
    from rclpy.action import ActionServer, GoalResponse, CancelResponse
    from rclpy.callback_groups import ReentrantCallbackGroup
    from rclpy.executors import MultiThreadedExecutor
    from nav2_msgs.action import NavigateToPose
    from limo_ops.navigation import Navigation, ACTION, require_isolated_environment

    require_isolated_environment()
    rclpy.init(args=[])
    fixture = {'accepted': [], 'executed': [], 'canceled': [], 'reject_cancel': False}
    server_node = Node('ops_mock_nav2', enable_rosout=False)
    gate = {'ready': True}
    adapter = Navigation(tmp_path / 'events.jsonl', ready=lambda: (gate['ready'], 'not_ready'), ack_timeout=.4)

    def goal(request):
        x = request.pose.pose.position.x
        if x == 9:
            return GoalResponse.REJECT
        if x == 7:
            time.sleep(.75)  # delayed acceptance tests uncertain ownership
        fixture['accepted'].append(x)
        return GoalResponse.ACCEPT

    def cancel(handle):
        fixture['canceled'].append(bytes(handle.goal_id.uuid).hex())
        return CancelResponse.REJECT if fixture['reject_cancel'] else CancelResponse.ACCEPT

    def execute(handle):
        x = handle.request.pose.pose.position.x
        fixture['executed'].append(x)
        end = time.monotonic() + (1.2 if x in [2, 7, 8] else .25)
        while time.monotonic() < end:
            if handle.is_cancel_requested:
                handle.canceled()
                return NavigateToPose.Result()
            feedback = NavigateToPose.Feedback()
            feedback.distance_remaining = 1.25
            feedback.number_of_recoveries = 2
            feedback.current_pose.header.frame_id = 'map'
            feedback.current_pose.pose.orientation.w = 1.
            handle.publish_feedback(feedback)
            time.sleep(.03)
        if x == 3:
            handle.abort()
        else:
            handle.succeed()
        return NavigateToPose.Result()

    server = ActionServer(server_node, NavigateToPose, ACTION, execute,
                          goal_callback=goal, cancel_callback=cancel,
                          callback_group=ReentrantCallbackGroup())
    executor = MultiThreadedExecutor(num_threads=4)
    executor.add_node(adapter)
    executor.add_node(server_node)
    thread = threading.Thread(target=executor.spin, daemon=True)
    thread.start()
    wait_for(adapter.client.server_is_ready)
    fixture.update(adapter=adapter, gate=gate, path=tmp_path, node=server_node,
                   executor=executor)
    try:
        yield fixture
    finally:
        try:
            wait_for(lambda: adapter.tasks.active_id is None, timeout=5)
        finally:
            executor.shutdown(timeout_sec=3)
            thread.join(timeout=3)
            adapter.close()
            server.destroy()
            server_node.destroy_node()
            rclpy.shutdown()


def pose(x):
    return {'frame_id': 'map', 'position': {'x': float(x), 'y': 2., 'z': 0.},
            'orientation': {'x': 0., 'y': 0., 'z': 0., 'w': 1.}}


def test_accept_feedback_success_rejection_abort_and_idempotence(system):
    adapter = system['adapter']
    task = adapter.submit(pose(1), 'success', 'test')
    adapter.submit(pose(1), 'success', 'test')
    wait_for(lambda: task['state'] == 'succeeded')
    assert len(system['executed']) == 1
    for x, state in [(9, 'rejected'), (3, 'aborted')]:
        task = adapter.submit(pose(x), str(x), 'test')
        wait_for(lambda: task['state'] == state)
    system['gate']['ready'] = False
    assert adapter.submit(pose(1), 'not-ready', 'test')['state'] == 'rejected'
    events = [json.loads(line) for line in (system['path'] / 'events.jsonl').read_text().splitlines()]
    assert any(e['event'] == 'feedback' and e['detail']['distance_remaining'] == 1.25 for e in events)
    assert any(e['event'] == 'accepted' and len(e['task']['action_uuid']) == 32 for e in events)
    assert not any(e['event'] == 'canceled' for e in events)


def test_structured_integer_coordinates_and_malformed_json(system):
    from std_msgs.msg import String
    adapter = system['adapter']
    adapter.json_request(String(data='{broken'))
    assert adapter.tasks.current['event'] == 'invalid_request'
    value = pose(1)
    value['position']['x'] = 1
    value['orientation']['w'] = 1
    adapter.json_request(String(data=json.dumps({'request_id': 'integer-pose', 'pose': value})))
    task = adapter.tasks.tasks['integer-pose']
    wait_for(lambda: task['state'] == 'succeeded')


def test_busy_owner_cancel_and_cancel_rejected(system):
    from std_msgs.msg import String
    adapter = system['adapter']
    task = adapter.submit(pose(2), 'cancel-me', 'test')
    wait_for(lambda: task['state'] == 'executing')
    assert adapter.submit(pose(1), 'busy', 'test')['state'] == 'rejected'
    adapter.cancel_request(String(data=json.dumps({'task_id': 'unowned'})))
    assert not system['canceled']
    adapter.cancel_request(String(data=json.dumps({'task_id': task['task_id']})))
    wait_for(lambda: task['state'] == 'canceled')
    system['reject_cancel'] = True
    other = adapter.submit(pose(2), 'deny-cancel', 'test')
    wait_for(lambda: other['state'] == 'executing')
    adapter.cancel_request(String(data=json.dumps({'task_id': other['task_id']})))
    wait_for(lambda: other['cancel_requested'] is False)
    wait_for(lambda: other['state'] == 'succeeded')
    assert len(system['canceled']) == 2


def test_late_acceptance_retains_owner_and_queued_cancel(system):
    from std_msgs.msg import String
    adapter = system['adapter']
    task = adapter.submit(pose(7), 'slow-accept', 'test')
    wait_for(lambda: task['state'] == 'unknown')
    assert adapter.tasks.active_id == task['task_id']
    assert adapter.submit(pose(1), 'while-uncertain', 'test')['state'] == 'rejected'
    adapter.cancel_request(String(data=json.dumps({'task_id': task['task_id']})))
    wait_for(lambda: task['state'] == 'canceled')
    events = [json.loads(line) for line in (system['path'] / 'events.jsonl').read_text().splitlines()]
    assert any(e['event'] == 'unknown' and e['detail']['reason'] == 'send_response_timeout' for e in events)
    assert len(system['executed']) == 1


def test_topic_pose_initial_pose_and_late_state_snapshot(system):
    from geometry_msgs.msg import PoseStamped, PoseWithCovarianceStamped
    from std_msgs.msg import String
    from std_srvs.srv import Trigger
    from rclpy.qos import QoSProfile, ReliabilityPolicy, DurabilityPolicy
    from limo_ops.navigation import INITIAL_POSE
    node, adapter = system['node'], system['adapter']
    got_initial, got_state = [], []
    node.create_subscription(PoseWithCovarianceStamped, INITIAL_POSE, got_initial.append, 10)
    initial = PoseWithCovarianceStamped()
    initial.header.frame_id = 'map'
    initial.pose.pose.orientation.w = 1.
    initial.pose.covariance[0] = .25
    adapter.initial_request(initial)
    wait_for(lambda: len(got_initial) == 1)
    publisher = node.create_publisher(PoseStamped, '/ops/navigation/request_goal', 10)
    wait_for(lambda: publisher.get_subscription_count() > 0)
    message = PoseStamped()
    message.header.frame_id = 'map'
    message.pose.position.x = 1.
    message.pose.orientation.w = 1.
    publisher.publish(message)
    wait_for(lambda: bool(system['executed']))
    wait_for(lambda: adapter.tasks.active_id is None)
    qos = QoSProfile(depth=1, reliability=ReliabilityPolicy.RELIABLE,
                     durability=DurabilityPolicy.TRANSIENT_LOCAL)
    node.create_subscription(String, '/ops/navigation/state', got_state.append, qos)
    wait_for(lambda: bool(got_state))
    assert json.loads(got_state[-1].data)['latest_event']['event'] == 'succeeded'
    client = node.create_client(Trigger, '/ops/navigation/get_state')
    assert client.wait_for_service(timeout_sec=3)
    future = client.call_async(Trigger.Request())
    wait_for(future.done)
    assert json.loads(future.result().message)['active_task_id'] is None
    assert future.result().success


def test_external_action_blocks_new_goal_but_is_never_adopted(system):
    from geometry_msgs.msg import PoseWithCovarianceStamped
    from nav2_msgs.action import NavigateToPose
    from rclpy.action import ActionClient
    from std_msgs.msg import String
    from limo_ops.navigation import ACTION
    adapter = system['adapter']
    client = ActionClient(system['node'], NavigateToPose, ACTION)
    assert client.wait_for_server(timeout_sec=3)
    goal = NavigateToPose.Goal()
    goal.pose.header.frame_id = 'map'
    goal.pose.pose.orientation.w = 1.
    goal.pose.pose.position.x = 2.
    future = client.send_goal_async(goal)
    wait_for(future.done)
    external = future.result()
    result = external.get_result_async()
    wait_for(lambda: bool(adapter.server_active))
    task = adapter.submit(pose(1), 'external-busy', 'test')
    assert task['state'] == 'rejected'
    adapter.cancel_request(String(data=json.dumps({'task_id': bytes(external.goal_id.uuid).hex()})))
    assert not system['canceled']
    initial = PoseWithCovarianceStamped()
    initial.header.frame_id = 'map'
    initial.pose.pose.orientation.w = 1.
    adapter.initial_request(initial)
    assert adapter.tasks.current['event'] == 'invalid_initial_pose'
    wait_for(result.done)
    assert result.result().status == 4
    client.destroy()


def test_environment_guard_rejects_control_domain(system, monkeypatch):
    from limo_ops.navigation import require_isolated_environment
    monkeypatch.setenv('ROS_DOMAIN_ID', '2')
    with pytest.raises(RuntimeError):
        require_isolated_environment()
    monkeypatch.setenv('ROS_DOMAIN_ID', '77')
    monkeypatch.setenv('CYCLONEDDS_URI', os.environ['CYCLONEDDS_URI'].replace('<Domain>', '<Domain id="2">'))
    with pytest.raises(RuntimeError):
        require_isolated_environment()
