#!/usr/bin/env python3
"""Read-only rosbridge client: inspect, subscribe, disconnect, then reconnect.

Run against an isolated replay server, not as an unattended production recorder.
Requires websocket-client 1.8.0 and Pillow. Writes no ROS messages or parameters.
"""

import argparse
import base64
from collections import Counter
from io import BytesIO
import json
from pathlib import Path
import time

from PIL import Image
import websocket


TOPICS = {
    '/limo/recording/camera/compressed': 'sensor_msgs/msg/CompressedImage',
    '/scan': 'sensor_msgs/msg/LaserScan',
    '/tf': 'tf2_msgs/msg/TFMessage',
    '/tf_static': 'tf2_msgs/msg/TFMessage',
    '/odom': 'nav_msgs/msg/Odometry',
    '/limo_status': 'limo_msgs/msg/LimoStatus',
    '/map': 'nav_msgs/msg/OccupancyGrid',
    '/local_plan': 'nav_msgs/msg/Path',
    '/plan': 'nav_msgs/msg/Path',
    '/local_costmap/costmap': 'nav_msgs/msg/OccupancyGrid',
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--url', required=True)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--connected-seconds', type=float, default=30)
    parser.add_argument('--offline-seconds', type=float, default=15)
    parser.add_argument('--reconnected-seconds', type=float, default=35)
    args = parser.parse_args()
    if args.output.exists():
        parser.error('Refusing to overwrite output')
    if any(v <= 0 for v in [args.connected_seconds, args.offline_seconds,
                            args.reconnected_seconds]):
        parser.error('Durations must be positive')
    report = {'url': args.url, 'protocol': 'rosbridge JSON WebSocket',
              'phases': [], 'errors': [], 'service_responses': {},
              'images': 0, 'success': False}
    counts = Counter()
    ws = None

    def connect():
        connection = websocket.create_connection(args.url, timeout=2, http_proxy_host=None)
        for index, (topic, typename) in enumerate(TOPICS.items()):
            connection.send(json.dumps({'op': 'subscribe', 'id': 'test-' + str(index),
                                        'topic': topic, 'type': typename, 'queue_length': 10}))
        for index, service in enumerate(['/rosapi/topics', '/rosapi/topics_and_raw_types']):
            connection.send(json.dumps({'op': 'call_service', 'id': 'inspect-' + str(index),
                                        'service': service, 'args': {}}))
        return connection

    def receive(seconds, label):
        phase = {'label': label, 'started_epoch': time.time(), 'bytes': 0}
        phase_counts = Counter()
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            try:
                raw = ws.recv()
            except websocket.WebSocketTimeoutException:
                continue
            if not raw:
                raise RuntimeError('WebSocket closed')
            phase['bytes'] += len(raw.encode() if isinstance(raw, str) else raw)
            event = json.loads(raw)
            if event.get('op') == 'publish':
                topic, value = event['topic'], event['msg']
                assert topic in TOPICS
                counts[topic] += 1
                phase_counts[topic] += 1
                if topic.endswith('/camera/compressed'):
                    image = Image.open(BytesIO(base64.b64decode(value['data'], validate=True)))
                    image.load()
                    assert image.size == (640, 480)
                    report['images'] += 1
                elif topic == '/scan':
                    assert len(value['ranges']) > 100 and value['header']['frame_id'] == 'laser_link'
                elif topic in ['/tf', '/tf_static']:
                    assert value['transforms']
                elif topic == '/odom':
                    assert 'pose' in value and 'twist' in value
                elif topic == '/limo_status':
                    assert 0 < value['battery_voltage'] < 100 and 'error_code' in value
            elif event.get('op') == 'service_response':
                report['service_responses'][label + ':' + event.get('id', '')] = event
            elif event.get('op') == 'status' and event.get('level') in ['error', 'warning']:
                report['errors'].append(event)
        phase['ended_epoch'] = time.time()
        phase['counts'] = dict(phase_counts)
        report['phases'].append(phase)
        print('PHASE', json.dumps(phase), flush=True)

    try:
        ws = connect()
        receive(args.connected_seconds, 'connected')
        ws.close()
        ws = None
        report['disconnect_started_epoch'] = time.time()
        print('CLIENT_DISCONNECTED', flush=True)
        time.sleep(args.offline_seconds)
        report['reconnect_epoch'] = time.time()
        ws = connect()
        receive(args.reconnected_seconds, 'reconnected')
        report['success'] = (
            all(counts[t] > 0 for t in TOPICS) and not report['errors']
            and all(report['service_responses'].get(phase + ':inspect-' + str(i), {})
                    .get('result') is True
                    for phase in ['connected', 'reconnected'] for i in range(2)))
    except Exception as error:
        report['exception'] = repr(error)
    finally:
        if ws is not None:
            ws.close()
        report['counts'] = dict(counts)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        print('SUCCESS', report['success'], flush=True)
    return 0 if report['success'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
