#!/usr/bin/env python3
"""Isolated ROS 2 Foxy rosbridge/SQLite coexistence experiment, not a service.

Requires pre-extracted official Debian dependencies under the output root.
Publishes historical motion messages ONLY in domain 77 on loopback. An external
read-only WebSocket client can connect to the temporary port during this test.
"""

import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import time


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--duration', type=float, default=120)
    parser.add_argument('--port', type=int, default=19090)
    args = parser.parse_args()
    root = Path('/home/agilex/limo_records_validation/bridge-20261201')
    uri = os.environ.get('CYCLONEDDS_URI', '')
    if (os.environ.get('ROS_DOMAIN_ID') != '77'
            or os.environ.get('ROS_LOCALHOST_ONLY') != '1'
            or os.environ.get('RMW_IMPLEMENTATION') != 'rmw_cyclonedds_cpp'
            or any(x not in uri for x in ['<NetworkInterfaceAddress>lo</NetworkInterfaceAddress>',
                                         '<AllowMulticast>false</AllowMulticast>',
                                         '<Transport>udp</Transport>',
                                         '<ParticipantIndex>auto</ParticipantIndex>'])):
        parser.error('Requires domain 77, loopback IPv4 Cyclone DDS and no multicast')
    if root.resolve() not in args.output.resolve().parents or not 1 <= args.duration <= 305:
        parser.error('Output/duration outside validation scope')
    args.output.mkdir(parents=True, exist_ok=False)

    import rclpy
    from rclpy.node import Node
    from rclpy.qos import QoSProfile, ReliabilityPolicy, DurabilityPolicy
    from rosidl_runtime_py.utilities import get_message

    source = sqlite3.connect('file:' + str(args.source.resolve()) + '?mode=ro', uri=True)
    topics = source.execute('SELECT t.id,t.name,t.type,COUNT(m.id) FROM topics t '
                            'LEFT JOIN messages m ON t.id=m.topic_id GROUP BY t.id').fetchall()
    topics = [r for r in topics if r[3]]
    t0 = source.execute('SELECT MIN(timestamp) FROM messages').fetchone()[0]
    rclpy.init()
    node = Node('rosbridge_validation_publisher', enable_rosout=False)
    children, logs = [], []
    report = {'topics': {r[1]: r[2] for r in topics}, 'port': args.port,
              'domain': 77, 'source': str(args.source), 'test_only': True,
              'phases': [], 'success': False}
    (args.output / 'topics.json').write_text(json.dumps(report['topics'], indent=2))
    counts = Counter()
    hashes = {r[1]: hashlib.sha256() for r in topics}

    def start(label, command):
        log = (args.output / (label + '.log')).open('wb')
        logs.append(log)
        child = subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT,
                                 start_new_session=True)
        children.append((label, child))
        return child

    try:
        deadline = time.monotonic() + 1
        while time.monotonic() < deadline:
            rclpy.spin_once(node, timeout_sec=0.05)
        others = [n for n in node.get_node_names() if n != node.get_name()]
        if others:
            raise RuntimeError('Test domain occupied: ' + repr(others))
        pubs = {}
        for tid, topic, typ, _ in topics:
            qos = QoSProfile(depth=100, reliability=ReliabilityPolicy.RELIABLE,
                             durability=(DurabilityPolicy.TRANSIENT_LOCAL
                                         if topic in ['/map', '/tf_static']
                                         else DurabilityPolicy.VOLATILE))
            pubs[tid] = node.create_publisher(get_message(typ), topic, qos)
        prefix = root / 'dependency-root/opt/ros/foxy'
        start('rosapi', [str(prefix / 'lib/rosapi/rosapi_node')])
        bridge = start('rosbridge', [str(prefix / 'lib/rosbridge_server/rosbridge_websocket'),
                                    '--ros-args', '-p', 'port:=' + str(args.port),
                                    '-p', 'address:=0.0.0.0', '-p', 'unregister_timeout:=1.0',
                                    '-p', 'use_compression:=false'])
        # Avoid discovery-order-dependent /rosout durability selection: bridge and
        # rosapi advertise transient logs while the replay source is volatile.
        qos_path = args.output / 'qos.json'
        qos_path.write_text(json.dumps({
            '/rosout': {'history': 'keep_last', 'depth': 100,
                        'reliability': 'reliable', 'durability': 'volatile'},
            '/map': {'history': 'keep_last', 'depth': 10,
                     'reliability': 'reliable', 'durability': 'transient_local'},
            '/tf_static': {'history': 'keep_last', 'depth': 100,
                           'reliability': 'reliable', 'durability': 'transient_local'},
        }))
        recorder = start('recorder', ['ros2', 'bag', 'record', '-s', 'sqlite3',
                                     '-o', str(args.output / 'bag'),
                                     '--qos-profile-overrides-path', str(qos_path),
                                     '--include-hidden-topics', '--polling-interval', '100']
                                    + [r[1] for r in topics])
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            if any(c.poll() is not None for _, c in children):
                raise RuntimeError('A child process exited during discovery')
            rclpy.spin_once(node, timeout_sec=0.05)
            if all(p.get_subscription_count() for p in pubs.values()):
                break
        else:
            raise RuntimeError('SQLite recorder did not subscribe to all topics')
        print('READY_FOR_WEBSOCKET', json.dumps({'port': args.port, 'pid': os.getpid()}),
              flush=True)
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            rclpy.spin_once(node, timeout_sec=0.05)
        started = time.monotonic()
        report['publish_start_epoch'] = time.time()
        names = {r[0]: r[1] for r in topics}
        next_sample = started
        for tid, stamp, raw in source.execute(
                'SELECT topic_id,timestamp,data FROM messages WHERE timestamp<=? '
                'ORDER BY timestamp,id', (t0 + int(args.duration * 1e9),)):
            if tid not in pubs:
                continue
            due = started + (stamp - t0) / 1e9
            while time.monotonic() < due:
                rclpy.spin_once(node, timeout_sec=max(0, min(0.01, due - time.monotonic())))
            if any(c.poll() is not None for _, c in children):
                raise RuntimeError('A child process exited during streaming')
            pubs[tid].publish(raw)
            topic = names[tid]
            counts[topic] += 1
            hashes[topic].update(len(raw).to_bytes(8, 'little'))
            hashes[topic].update(raw)
            if time.monotonic() >= next_sample:
                report['phases'].append({'epoch': time.time(), 'published': sum(counts.values()),
                                         'recording_alive': recorder.poll() is None,
                                         'bridge_alive': bridge.poll() is None})
                next_sample += 5
        report['publish_end_epoch'] = time.time()
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            rclpy.spin_once(node, timeout_sec=0.05)
        stopped = time.monotonic()
        os.killpg(recorder.pid, signal.SIGINT)
        recorder.wait(timeout=30)
        report['recorder_stop_seconds'] = time.monotonic() - stopped
        report['success'] = recorder.returncode in (0, 2, -signal.SIGINT)
    except Exception as error:
        report['error'] = str(error)
    finally:
        report['published_counts'] = dict(counts)
        report['published_hashes'] = {t: h.hexdigest() for t, h in hashes.items() if counts[t]}
        for label, child in reversed(children):
            if child.poll() is None:
                os.killpg(child.pid, signal.SIGINT)
                try:
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    os.killpg(child.pid, signal.SIGTERM)
                    child.wait(timeout=5)
            report[label + '_returncode'] = child.returncode
        for log in logs:
            log.close()
        (args.output / 'result.json').write_text(json.dumps(report, indent=2))
        print('FINISHED', json.dumps({k: report[k] for k in report
                                    if k not in ['published_hashes', 'phases', 'topics']}), flush=True)
        node.destroy_node()
        rclpy.shutdown()
        source.close()
    return 0 if report['success'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
