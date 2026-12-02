"""Bounded, isolated mock Action runtime for a Windows WebSocket client."""

import argparse
import json
from pathlib import Path
import signal
import threading
import time

import rclpy
from rclpy.action import ActionServer, GoalResponse, CancelResponse
from rclpy.callback_groups import ReentrantCallbackGroup
from rclpy.executors import MultiThreadedExecutor
from rclpy.node import Node
from nav2_msgs.action import NavigateToPose
from nav_msgs.msg import OccupancyGrid
from rclpy.qos import QoSProfile, DurabilityPolicy, ReliabilityPolicy

from limo_ops.navigation import Navigation, ACTION, require_isolated_environment


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--validation-id', required=True)
    parser.add_argument('--seconds', type=float, default=120)
    args = parser.parse_args()
    require_isolated_environment()
    if not 10 <= args.seconds <= 620:
        parser.error('Bounded test duration must be 10-620 seconds')
    rclpy.init(args=[])
    node = Node('ops_websocket_mock_nav2', enable_rosout=False)
    adapter = Navigation(args.output / 'task-events.jsonl', ready=lambda: (True, 'isolated_fixture'),
                         validation_id=args.validation_id)
    outcomes = []
    stopping = threading.Event()
    qos = QoSProfile(depth=1, reliability=ReliabilityPolicy.RELIABLE,
                     durability=DurabilityPolicy.TRANSIENT_LOCAL)
    map_pub = node.create_publisher(OccupancyGrid, '/ops_test/map', qos)
    grid = OccupancyGrid()
    grid.header.frame_id = 'map'
    grid.header.stamp = node.get_clock().now().to_msg()
    grid.info.resolution = .5
    grid.info.width = grid.info.height = 20
    grid.info.origin.position.x = grid.info.origin.position.y = -5.
    grid.info.origin.orientation.w = 1.
    grid.data = [100 if x in [0,19] or y in [0,19] else 0 for y in range(20) for x in range(20)]
    map_pub.publish(grid)

    def execute(handle):
        end = time.monotonic() + (5 if handle.request.pose.pose.position.x == 2 else .6)
        while time.monotonic() < end and not stopping.is_set():
            if handle.is_cancel_requested:
                handle.canceled()
                outcomes.append('canceled')
                return NavigateToPose.Result()
            feedback = NavigateToPose.Feedback()
            feedback.distance_remaining = 1.25
            feedback.number_of_recoveries = 1
            handle.publish_feedback(feedback)
            time.sleep(.05)
        if stopping.is_set():
            handle.abort()
            outcomes.append('aborted_on_fixture_stop')
        else:
            handle.succeed()
            outcomes.append('succeeded')
        return NavigateToPose.Result()

    server = ActionServer(node, NavigateToPose, ACTION, execute,
                          goal_callback=lambda request: GoalResponse.ACCEPT,
                          cancel_callback=lambda request: CancelResponse.ACCEPT,
                          callback_group=ReentrantCallbackGroup())
    executor = MultiThreadedExecutor(num_threads=4)
    executor.add_node(node)
    executor.add_node(adapter)
    thread = threading.Thread(target=executor.spin, daemon=True)
    thread.start()
    signal.signal(signal.SIGINT, lambda *_: stopping.set())
    signal.signal(signal.SIGTERM, lambda *_: stopping.set())
    try:
        print('MOCK_READY', args.validation_id, flush=True)
        stopping.wait(args.seconds)
    finally:
        stopping.set()
        executor.shutdown(timeout_sec=4)
        thread.join(timeout=4)
        adapter.close()
        server.destroy()
        node.destroy_node()
        rclpy.shutdown()
        (args.output / 'mock-results.json').write_text(json.dumps(
            {'test_only': True, 'action': ACTION, 'outcomes': outcomes,
             'validation_id': args.validation_id}), encoding='utf-8')


if __name__ == '__main__':
    main()
