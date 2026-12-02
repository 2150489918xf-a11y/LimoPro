#!/usr/bin/env python3
"""Bounded domain-77 goal-view fixture. No Nav2 Action server or chassis."""

import argparse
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
    allowed = Path('/home/agilex/limo_records_validation').resolve()
    if allowed not in args.output.resolve().parents:
        parser.error('Output must be inside the validation directory')
    args.output.mkdir(parents=True, exist_ok=False)
    import rclpy
    from rclpy.node import Node
    from rclpy.executors import MultiThreadedExecutor
    from lifecycle_msgs.srv import GetState
    from geometry_msgs.msg import PoseStamped
    rclpy.init()
    node = Node('bt_navigator', enable_rosout=False)
    goals, requests = [], []

    def state(request, response):
        requests.append(time.time())
        if len(requests) >= 3:
            time.sleep(3.)
        response.current_state.id = 3 if len(requests) != 2 else 2
        response.current_state.label = 'active' if response.current_state.id == 3 else 'inactive'
        return response

    def capture(goal):
        goals.append({'x': goal.pose.position.x, 'y': goal.pose.position.y,
                      'frame_id': goal.header.frame_id})

    node.create_service(GetState, '/bt_navigator/get_state', state)
    node.create_subscription(PoseStamped, '/goal_pose', capture, 10)
    executor = MultiThreadedExecutor(num_threads=2)
    executor.add_node(node)
    thread = threading.Thread(target=executor.spin, daemon=True)
    thread.start()
    stopped = threading.Event()
    signal.signal(signal.SIGINT, lambda *_: stopped.set())
    prefix = '/home/agilex/limo_records_validation/bridge-20261201/dependency-root/opt/ros/foxy'
    script = Path(__file__).resolve().parents[1] / 'tools/ros2_lite_ops/readonly_bridge.py'
    log = (args.output / 'bridge.log').open('wb')
    bridge = subprocess.Popen([sys.executable, str(script), '--dependency-prefix', prefix,
                               '--address', '192.168.137.207', '--port', '19091',
                               '--bridge-worker', '--allow-goal-pose'],
                              stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
    try:
        print('ISOLATED_GOAL_VIEW_READY port=19091 domain=77', flush=True)
        end = time.monotonic() + 60
        while not stopped.is_set() and time.monotonic() < end and not (args.output / 'stop').exists():
            if bridge.poll() is not None:
                raise RuntimeError('Isolated bridge exited')
            stopped.wait(.2)
    finally:
        if bridge.poll() is None:
            os.killpg(bridge.pid, signal.SIGINT)
            bridge.wait(timeout=8)
        executor.shutdown(timeout_sec=5)
        thread.join(timeout=5)
        node.destroy_node()
        rclpy.shutdown()
        log.close()
        report = {'domain': 77, 'test_only': True, 'goals': goals,
                  'state_requests': len(requests), 'bridge_returncode': bridge.returncode}
        (args.output / 'result.json').write_text(json.dumps(report, indent=2))
        print(json.dumps(report), flush=True)


if __name__ == '__main__':
    main()
