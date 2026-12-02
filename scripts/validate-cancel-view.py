#!/usr/bin/env python3
"""Bounded WebSocket cancellation tests on domain 77 with mock Nav2 only."""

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
    from rclpy.action import ActionClient, ActionServer, GoalResponse, CancelResponse
    from rclpy.callback_groups import ReentrantCallbackGroup
    from rclpy.executors import MultiThreadedExecutor
    from nav2_msgs.action import NavigateToPose
    from std_srvs.srv import Trigger
    from tornado.websocket import websocket_connect
    rclpy.init()
    node = rclpy.create_node('cancel_mock_nav2', enable_rosout=False)
    received_cancels, outcomes = [], []

    def cancel(handle):
        received_cancels.append(bytes(handle.goal_id.uuid).hex())
        if handle.request.pose.pose.position.x == 4.:
            time.sleep(6.)
        return CancelResponse.REJECT if handle.request.pose.pose.position.x == 2. else CancelResponse.ACCEPT

    def execute(handle):
        deadline = time.monotonic() + (2. if handle.request.pose.pose.position.x == 2. else 18.)
        while time.monotonic() < deadline:
            if handle.is_cancel_requested:
                handle.canceled()
                outcomes.append('canceled')
                return NavigateToPose.Result()
            time.sleep(.02)
        handle.succeed()
        outcomes.append('succeeded')
        return NavigateToPose.Result()

    server = ActionServer(node, NavigateToPose, '/navigate_to_pose', execute,
                          goal_callback=lambda _: GoalResponse.ACCEPT, cancel_callback=cancel,
                          callback_group=ReentrantCallbackGroup())
    client = ActionClient(node, NavigateToPose, '/navigate_to_pose')
    service_probe = node.create_client(Trigger, '/ops/navigation/cancel_current')
    executor = MultiThreadedExecutor(num_threads=6)
    executor.add_node(node)
    thread = threading.Thread(target=executor.spin, daemon=True)
    thread.start()
    prefix = '/home/agilex/limo_records_validation/bridge-20261201/dependency-root/opt/ros/foxy'
    script = Path(__file__).resolve().parents[1] / 'tools/ros2_lite_ops/readonly_bridge.py'
    log = (args.output / 'bridge.log').open('wb')
    bridge = subprocess.Popen([sys.executable, str(script), '--dependency-prefix', prefix,
                               '--address', '127.0.0.1', '--port', '19092', '--bridge-worker',
                               '--allow-goal-pose'], stdout=log, stderr=subprocess.STDOUT,
                              start_new_session=True)
    report = {'domain': 77, 'test_only': True, 'checks': {}, 'success': False}

    async def future_result(future, seconds=8):
        end = time.monotonic() + seconds
        while not future.done():
            if time.monotonic() > end:
                raise TimeoutError('ROS future timed out')
            await asyncio.sleep(.02)
        return future.result()

    async def run():
        end = time.monotonic() + 8
        while True:
            try:
                ws = await websocket_connect('ws://127.0.0.1:19092', connect_timeout=1)
                break
            except OSError:
                if time.monotonic() > end:
                    raise
                await asyncio.sleep(.1)
        try:
            while not service_probe.service_is_ready() or not client.server_is_ready():
                if time.monotonic() > end:
                    raise TimeoutError('Isolated services did not become ready')
                await asyncio.sleep(.1)
            serial = 0

            async def call(service='/ops/navigation/cancel_current', args=None):
                nonlocal serial
                serial += 1
                identity = 'request-' + str(serial)
                ws.write_message(json.dumps({'op': 'call_service', 'service': service,
                                             'args': args or {}, 'id': identity}))
                while True:
                    message = await asyncio.wait_for(ws.read_message(), timeout=8)
                    data = json.loads(message)
                    if data.get('id') == identity and data.get('op') == 'service_response':
                        assert data.get('result'), data
                        return data['values']

            async def goal(x):
                value = NavigateToPose.Goal()
                value.pose.header.frame_id = 'map'
                value.pose.pose.position.x = float(x)
                value.pose.pose.orientation.w = 1.
                handle = await future_result(client.send_goal_async(value))
                assert handle.accepted
                await asyncio.sleep(.15)
                return handle

            async def event(name, seconds=8):
                end = time.monotonic() + seconds
                while time.monotonic() < end:
                    snapshot = json.loads((await call('/ops/navigation/get_cancel_state'))['message'])
                    final_status = {'goal_canceled': 5, 'goal_succeeded': 4}.get(name)
                    if ((snapshot.get('last_event') or {}).get('event') == name or
                            (final_status and (snapshot.get('final_outcome') or {}).get('status') == final_status)):
                        return snapshot
                    await asyncio.sleep(.05)
                raise TimeoutError('Expected event ' + name)

            request_schema = await call('/rosapi/service_request_details', {'type': 'std_srvs/srv/Trigger'})
            response_schema = await call('/rosapi/service_response_details', {'type': 'std_srvs/srv/Trigger'})
            assert request_schema['typedefs'][0]['fieldnames'] == []
            assert response_schema['typedefs'][0]['fieldnames'] == ['success', 'message']
            assert response_schema['typedefs'][0]['fieldtypes'] == ['bool', 'string']
            report['checks']['trigger_schema_queries_do_not_call_broken_rosapi'] = True

            no_task = await call()
            assert not no_task['success'], no_task
            report['checks']['no_active_task_rejected'] = True

            handle = await goal(1)
            selected = bytes(handle.goal_id.uuid).hex()
            requested = await call()
            assert requested['success'] and selected in requested['message'], requested
            result = await future_result(handle.get_result_async())
            assert result.status == 5
            snapshot = await event('goal_canceled')
            assert snapshot['final_outcome'] == {'uuid': selected, 'status': 5}, snapshot
            assert received_cancels == [selected]
            report['checks']['exact_uuid_canceled_and_final_confirmed'] = True

            handle = await goal(2)
            assert (await call())['success']
            await event('cancel_rejected')
            assert (await future_result(handle.get_result_async())).status == 4
            await event('goal_succeeded')
            report['checks']['cancel_rejection_does_not_claim_canceled'] = True

            handles = [await goal(1), await goal(3)]
            before = len(received_cancels)
            ambiguous = await call()
            assert not ambiguous['success'] and 'Multiple active' in ambiguous['message'], ambiguous
            assert len(received_cancels) == before
            for handle in handles:
                await future_result(handle.cancel_goal_async())
                await future_result(handle.get_result_async())
            report['checks']['multiple_active_tasks_rejected_without_cancel_all'] = True

            handle = await goal(4)
            assert (await call())['success']
            unknown = await event('cancel_response_unknown', seconds=7)
            assert unknown['final_outcome'] is None
            assert (await future_result(handle.get_result_async(), seconds=8)).status == 5
            end = time.monotonic() + 3
            while time.monotonic() < end:
                final = json.loads((await call('/ops/navigation/get_cancel_state'))['message'])
                if (final.get('final_outcome') or {}).get('status') == 5:
                    break
                await asyncio.sleep(.05)
            assert final['final_outcome']['status'] == 5, final
            report['checks']['timeout_unknown_then_late_final_canceled'] = True
            report['success'] = True
        finally:
            ws.close()

    try:
        asyncio.run(run())
    except Exception as exc:
        report['error'] = repr(exc)
        raise
    finally:
        if bridge.poll() is None:
            os.killpg(bridge.pid, signal.SIGINT)
            bridge.wait(timeout=8)
        executor.shutdown(timeout_sec=20)
        thread.join(timeout=5)
        server.destroy()
        client.destroy()
        node.destroy_node()
        rclpy.shutdown()
        log.close()
        report.update(received_cancel_uuids=received_cancels, mock_outcomes=outcomes,
                      bridge_returncode=bridge.returncode)
        (args.output / 'result.json').write_text(json.dumps(report, indent=2))
        print(json.dumps(report, indent=2), flush=True)


if __name__ == '__main__':
    main()
