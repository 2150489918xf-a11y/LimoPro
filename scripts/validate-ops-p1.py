#!/usr/bin/env python3
"""Bounded Foxy/rosbridge P1 fixture; launches only in guarded domain 77."""

import argparse
import json
from pathlib import Path
import signal
import subprocess
import sys
import time
import uuid


def main():
    from limo_ops.navigation import require_isolated_environment
    require_isolated_environment()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--port', type=int, default=19090)
    parser.add_argument('--seconds', type=int, default=110, help='Bounded fixture lifetime, maximum 600')
    args = parser.parse_args()
    if not 10 <= args.seconds <= 600:
        parser.error('Fixture lifetime must be 10-600 seconds')
    root = Path('/home/agilex/limo_records_validation/ops-p1-20261202').resolve()
    if root not in args.output.resolve().parents:
        parser.error('Output must be a new child of the isolated validation root')
    args.output.mkdir(parents=True, exist_ok=False)
    prefix = Path('/home/agilex/limo_records_validation/bridge-20261201/dependency-root/opt/ros/foxy')
    # Detect another participant before adding any mock publishers/services.
    import rclpy
    rclpy.init(args=[])
    node = rclpy.create_node('ops_fixture_domain_probe', enable_rosout=False)
    end = time.monotonic() + 1.5
    while time.monotonic() < end:
        rclpy.spin_once(node, timeout_sec=.05)
    others = [name for name in node.get_node_names() if name != node.get_name()]
    node.destroy_node()
    rclpy.shutdown()
    if others:
        raise RuntimeError('Domain 77 occupied: ' + repr(others))
    validation_id = uuid.uuid4().hex
    report = {'validation_id': validation_id, 'domain': 77, 'port': args.port, 'test_only': True}
    children, logs = [], []
    stopping = False

    def stop(*_):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)

    def start(label, command):
        log = (args.output / (label + '.log')).open('wb')
        logs.append(log)
        process = subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        children.append((label, process))
        return process

    try:
        start('rosapi', [str(prefix / 'lib/rosapi/rosapi_node')])
        start('rosbridge', [str(prefix / 'lib/rosbridge_server/rosbridge_websocket'), '--ros-args',
                            '-p', 'port:=' + str(args.port), '-p', 'address:=0.0.0.0',
                            '-p', 'unregister_timeout:=1.0'])
        import limo_ops
        mock = Path(limo_ops.__file__).parents[1] / 'test/mock_runtime.py'
        # Installed tests need not be installed as a ROS executable; pass source path.
        if not mock.is_file():
            mock = root / 'ws/src/limo_ops/test/mock_runtime.py'
        start('mock', [sys.executable, '-u', str(mock), '--output', str(args.output),
                       '--validation-id', validation_id, '--seconds', str(args.seconds + 10)])
        topics = ['/ops/navigation/context', '/ops/navigation/events', '/ops/navigation/state',
                  '/ops/navigation/goal', '/ops_test/initialpose']
        qos = args.output / 'qos.json'
        qos.write_text(json.dumps({t: {'history': 'keep_last', 'depth': 200,
                                      'reliability': 'reliable',
                                      'durability': 'volatile'} for t in topics}))
        start('recorder', ['ros2', 'bag', 'record', '-s', 'sqlite3', '-o', str(args.output / 'bag'),
                            '--qos-profile-overrides-path', str(qos)] + topics)
        report_path = args.output / 'result.json'
        report_path.write_text(json.dumps(report, indent=2))
        print('P1_READY', json.dumps(report), flush=True)
        end = time.monotonic() + args.seconds
        while not stopping and time.monotonic() < end and not (args.output / 'stop').exists():
            if any(p.poll() is not None for _, p in children):
                raise RuntimeError('A test child exited unexpectedly')
            time.sleep(.2)
    except Exception as exc:
        report['error'] = str(exc)
    finally:
        import os
        for label, process in reversed(children):
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGINT)
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    os.killpg(process.pid, signal.SIGTERM)
                    process.wait(timeout=5)
            report[label + '_returncode'] = process.returncode
        for log in logs:
            log.close()
        report['all_children_exited'] = all(p.poll() is not None for _, p in children)
        (args.output / 'result.json').write_text(json.dumps(report, indent=2))
        print('P1_FINISHED', json.dumps(report), flush=True)
    return int('error' in report)


if __name__ == '__main__':
    raise SystemExit(main())
