#!/usr/bin/env python3
"""Test the installed Foxy BT navigator, with fake child actions and no hardware."""

import argparse
import asyncio
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    from limo_ops.navigation import require_isolated_environment
    require_isolated_environment()
    root = Path('/home/agilex/limo_records_validation').resolve()
    if root not in args.output.resolve().parents:
        parser.error('Output must be inside the validation directory')
    args.output.mkdir(parents=True, exist_ok=False)

    import rclpy
    from rclpy.action import ActionServer, CancelResponse
    from rclpy.callback_groups import ReentrantCallbackGroup
    from rclpy.executors import MultiThreadedExecutor
    from lifecycle_msgs.srv import ChangeState
    from nav2_msgs.action import ComputePathToPose, FollowPath
    from geometry_msgs.msg import TransformStamped
    from tf2_ros.static_transform_broadcaster import StaticTransformBroadcaster
    from tornado.websocket import websocket_connect

    rclpy.init()
    node = rclpy.create_node('cancel_real_bt_fixture', enable_rosout=False)
    complete = threading.Event()
    stop = threading.Event()
    started = threading.Event()
    child_outcomes = []

    def plan(handle):
        result = ComputePathToPose.Result()
        result.path.header = handle.request.pose.header
        result.path.poses = [handle.request.pose]
        handle.succeed()
        return result

    def follow(handle):
        started.set()
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline and not stop.is_set():
            if handle.is_cancel_requested:
                handle.canceled()
                child_outcomes.append(5)
                return FollowPath.Result()
            if complete.is_set():
                handle.succeed()
                child_outcomes.append(4)
                return FollowPath.Result()
            time.sleep(.01)
        handle.abort()
        child_outcomes.append(6)
        return FollowPath.Result()

    group = ReentrantCallbackGroup()
    planner = ActionServer(node, ComputePathToPose, '/compute_path_to_pose', plan,
                           callback_group=group)
    controller = ActionServer(node, FollowPath, '/follow_path', follow,
                              cancel_callback=lambda _: CancelResponse.ACCEPT,
                              callback_group=group)
    transform = TransformStamped()
    transform.header.frame_id = 'map'
    transform.child_frame_id = 'base_link'
    transform.header.stamp = node.get_clock().now().to_msg()
    transform.transform.rotation.w = 1.
    broadcaster = StaticTransformBroadcaster(node)
    broadcaster.sendTransform(transform)
    lifecycle = node.create_client(ChangeState, '/bt_navigator/change_state')
    executor = MultiThreadedExecutor(num_threads=4)
    executor.add_node(node)
    thread = threading.Thread(target=executor.spin, daemon=True)
    thread.start()

    tree = args.output / 'test-tree.xml'
    tree.write_text('''<root main_tree_to_execute="MainTree">
  <BehaviorTree ID="MainTree"><Sequence>
    <ComputePathToPose goal="{goal}" path="{path}" planner_id="GridBased"/>
    <FollowPath path="{path}" controller_id="FollowPath"/>
  </Sequence></BehaviorTree>
</root>''')
    params = args.output / 'test-params.yaml'
    params.write_text('''bt_navigator:
  ros__parameters:
    use_sim_time: false
    enable_groot_monitoring: false
    global_frame: map
    robot_base_frame: base_link
    default_bt_xml_filename: "''' + str(tree) + '''"
    plugin_lib_names:
      - nav2_compute_path_to_pose_action_bt_node
      - nav2_follow_path_action_bt_node
''')
    prefix = '/home/agilex/limo_records_validation/bridge-20261201/dependency-root/opt/ros/foxy'
    bridge_script = Path(__file__).resolve().parents[1] / 'tools/ros2_lite_ops/readonly_bridge.py'
    bt_binary = '/home/agilex/limo_ros2_ws/install/nav2_bt_navigator/lib/nav2_bt_navigator/bt_navigator'
    processes, logs = [], []
    report = {'domain': 77, 'test_only': True, 'real_bt_navigator': bt_binary,
              'fake_compute_path_and_follow_path': True, 'checks': {}, 'success': False}

    async def future_result(future, seconds=8):
        end = time.monotonic() + seconds
        while not future.done():
            if time.monotonic() > end:
                raise TimeoutError('ROS future timed out')
            await asyncio.sleep(.01)
        return future.result()

    async def run():
        end = time.monotonic() + 10
        while not lifecycle.service_is_ready():
            if time.monotonic() > end:
                raise TimeoutError('Isolated lifecycle service not ready')
            await asyncio.sleep(.05)
        for transition in (1, 3):
            request = ChangeState.Request()
            request.transition.id = transition
            assert (await future_result(lifecycle.call_async(request))).success
        while True:
            try:
                ws = await websocket_connect('ws://127.0.0.1:19093', connect_timeout=1)
                break
            except OSError:
                if time.monotonic() > end:
                    raise
                await asyncio.sleep(.1)
        serial = 0

        async def call(service='/ops/navigation/get_cancel_state'):
            nonlocal serial
            serial += 1
            identity = 'request-' + str(serial)
            ws.write_message(json.dumps({'op': 'call_service', 'service': service,
                                         'args': {}, 'id': identity}))
            while True:
                data = json.loads(await asyncio.wait_for(ws.read_message(), timeout=8))
                if data.get('id') == identity and data.get('op') == 'service_response':
                    assert data.get('result'), data
                    return data['values']

        async def snapshot():
            return json.loads((await call())['message'])

        async def wait_for(predicate, seconds=8):
            deadline = time.monotonic() + seconds
            while time.monotonic() < deadline:
                value = await snapshot()
                if predicate(value):
                    return value
                await asyncio.sleep(.02)
            raise TimeoutError('Expected bridge status not observed')

        async def publish_goal():
            await asyncio.sleep(.5)
            started.clear()
            ws.write_message(json.dumps({'op': 'publish', 'topic': '/goal_pose', 'id': 'test-goal',
                'msg': {'header': {'frame_id': 'map'}, 'pose': {
                    'position': {'x': 5., 'y': 0., 'z': 0.},
                    'orientation': {'x': 0., 'y': 0., 'z': 0., 'w': 1.}}}}))
            active = await wait_for(lambda value: len(value['active_goals']) == 1 and
                                    value['active_goals'][0]['status'] == 2)
            deadline = time.monotonic() + 3
            while not started.is_set():
                if time.monotonic() > deadline:
                    raise TimeoutError('Fake controller did not start')
                await asyncio.sleep(.02)
            return active['active_goals'][0]['uuid']

        try:
            await snapshot()
            selected = await publish_goal()
            await asyncio.sleep(.3)
            begin = time.monotonic()
            response = await call('/ops/navigation/cancel_current')
            assert response['success'], response
            final = await wait_for(lambda value: (value.get('final_outcome') or {}).get('status') == 5)
            report['cancel_to_final_seconds'] = time.monotonic() - begin
            assert final['final_outcome']['uuid'] == selected, final
            assert child_outcomes == [5], child_outcomes
            report['checks']['websocket_goal_to_real_bt_to_child_cancel_confirmed'] = True
            report['canceled_uuid'] = selected

            await publish_goal()
            complete.set()
            finished = await wait_for(lambda value: not value['active_goals'] and any(
                item['status'] == 4 for item in value['observed_goals']))
            response = await call('/ops/navigation/cancel_current')
            assert not response['success'] and 'SUCCEEDED' in response['message'], response
            # Foxy may send an updated FollowPath before the tree consumes success.
            assert len(child_outcomes) >= 2 and child_outcomes[0] == 5 and all(
                outcome == 4 for outcome in child_outcomes[1:]), child_outcomes
            report['checks']['completed_task_rejected_with_terminal_context'] = True
            report['completed_cancel_response'] = response
            report['completed_snapshot'] = finished
            report['success'] = True
        finally:
            ws.close()

    try:
        for name, command in [
            ('navigator', [bt_binary, '--ros-args', '--params-file', str(params)]),
            ('bridge', [sys.executable, str(bridge_script), '--dependency-prefix', prefix,
                        '--address', '127.0.0.1', '--port', '19093', '--bridge-worker',
                        '--allow-goal-pose'])]:
            log = (args.output / (name + '.log')).open('wb')
            logs.append(log)
            processes.append(subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT,
                                               start_new_session=True))
        asyncio.run(run())
    except Exception as exc:
        report['error'] = repr(exc)
        raise
    finally:
        stop.set()
        for process in reversed(processes):
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGINT)
                try:
                    process.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    os.killpg(process.pid, signal.SIGTERM)
                    process.wait(timeout=3)
        executor.shutdown(timeout_sec=5)
        thread.join(timeout=2)
        planner.destroy()
        controller.destroy()
        node.destroy_node()
        rclpy.shutdown()
        for log in logs:
            log.close()
        report.update(child_outcomes=child_outcomes,
                      returncodes=[process.returncode for process in processes])
        (args.output / 'result.json').write_text(json.dumps(report, indent=2))
        print(json.dumps(report, indent=2), flush=True)


if __name__ == '__main__':
    main()
