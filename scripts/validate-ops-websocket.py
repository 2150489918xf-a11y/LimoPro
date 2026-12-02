#!/usr/bin/env python3
"""P1 test client: requires a nonce-verified isolated mock before publishing.

Requires websocket-client. Never targets the real /navigate_to_pose Action.
"""

import argparse
import json
from pathlib import Path
import time

import websocket


POSE = {'header': {'stamp': {'sec': 0, 'nanosec': 0}, 'frame_id': 'map'},
        'pose': {'position': {'x': 1., 'y': 2., 'z': 0.},
                 'orientation': {'x': 0., 'y': 0., 'z': 0., 'w': 1.}}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--url', required=True)
    parser.add_argument('--validation-id', required=True)
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    if args.output.exists():
        parser.error('Refusing to overwrite results')
    report = {'test_only': True, 'validation_id': args.validation_id, 'events': [],
              'success': False, 'received': {}, 'service_responses': {}}
    ws = None

    def send(value):
        ws.send(json.dumps(value, allow_nan=False))

    def receive_until(predicate, seconds=8):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if predicate():
                return
            try:
                raw = ws.recv()
            except websocket.WebSocketTimeoutException:
                continue
            if not raw:
                raise RuntimeError('Unexpected WebSocket close')
            value = json.loads(raw)
            if value.get('op') == 'status' and value.get('level') in ['error', 'warning']:
                raise RuntimeError('Bridge error: ' + json.dumps(value))
            if value.get('op') == 'service_response':
                report['service_responses'][value['id']] = value
            if value.get('op') == 'publish':
                topic = value['topic']
                report['received'][topic] = report['received'].get(topic, 0) + 1
                if topic == '/ops/navigation/context':
                    report['events'].append(json.loads(value['msg']['data']))
        if not predicate():
            raise RuntimeError('Timed out waiting for expected mock event')

    def connect(label):
        nonlocal ws
        ws = websocket.create_connection(args.url, timeout=.5, http_proxy_host=None)
        send({'op': 'call_service', 'service': '/ops/navigation/get_state', 'id': label, 'args': {}})
        receive_until(lambda: label in report['service_responses'])
        response = report['service_responses'][label]
        if not response.get('result') or not response.get('values', {}).get('success'):
            raise RuntimeError('Mock state service not available')
        state = json.loads(response['values']['message'])
        if (state.get('test_only') is not True or state.get('validation_id') != args.validation_id
                or state.get('action') != '/ops_test/navigate_to_pose'
                or state.get('initial_pose_output') != '/ops_test/initialpose'):
            raise RuntimeError('Refusing to publish: isolated mock identity not verified')
        for topic, typ in [('/ops/navigation/context', 'std_msgs/msg/String'),
                           ('/ops/navigation/events', 'rcl_interfaces/msg/Log'),
                           ('/ops/navigation/goal', 'geometry_msgs/msg/PoseStamped'),
                           ('/ops_test/initialpose', 'geometry_msgs/msg/PoseWithCovarianceStamped')]:
            send({'op': 'subscribe', 'id': topic, 'topic': topic, 'type': typ})
        for topic, typ in [('/ops/navigation/request_goal', 'geometry_msgs/msg/PoseStamped'),
                           ('/ops/navigation/request', 'std_msgs/msg/String'),
                           ('/ops/navigation/request_cancel', 'std_msgs/msg/String'),
                           ('/ops/localization/request_initial_pose', 'geometry_msgs/msg/PoseWithCovarianceStamped')]:
            send({'op': 'advertise', 'topic': topic, 'type': typ})
        return state

    def publish(topic, msg):
        send({'op': 'publish', 'topic': topic, 'msg': msg})

    def events(code, request_id=None):
        return [e for e in report['events'] if e['event'] == code and (
            request_id is None or (e.get('task') or {}).get('request_id') == request_id)]

    def structured(request_id, x):
        publish('/ops/navigation/request', {'data': json.dumps({
            'request_id': request_id,
            'pose': {'frame_id': 'map', 'position': {'x': x, 'y': 2., 'z': 0.},
                     'orientation': {'x': 0., 'y': 0., 'z': 0., 'w': 1.}}})})

    try:
        connect('handshake')
        # Bridge advertisement needs ROS graph discovery before first publish.
        time.sleep(1)
        publish('/ops/navigation/request_goal', POSE)
        receive_until(lambda: bool(events('succeeded')))
        assert events('accepted')[0]['task']['source'] == 'pose_topic'
        cancel_id = args.validation_id + '-cancel'
        structured(cancel_id, 2.)
        receive_until(lambda: bool(events('accepted', cancel_id)))
        task_id = events('accepted', cancel_id)[0]['task']['task_id']
        structured(args.validation_id + '-busy', 1.)
        receive_until(lambda: bool(events('rejected', args.validation_id + '-busy')))
        publish('/ops/navigation/request_cancel', {'data': json.dumps({'task_id': task_id})})
        receive_until(lambda: bool(events('canceled', cancel_id)))
        disconnected_id = args.validation_id + '-disconnect'
        structured(disconnected_id, 1.)
        receive_until(lambda: bool(events('accepted', disconnected_id)))
        report['disconnected_at_ns'] = time.time_ns()
        ws.close()
        ws = None
        time.sleep(1.2)
        state = connect('reconnect')
        report['reconnected_at_ns'] = time.time_ns()
        assert state['active_task_id'] is None
        assert state['latest_event']['event'] == 'succeeded'
        assert state['latest_event']['task']['request_id'] == disconnected_id
        report['state_after_disconnect'] = state
        initial = {'header': POSE['header'], 'pose': {'pose': POSE['pose'], 'covariance': [0.] * 36}}
        initial['pose']['covariance'][0] = .25
        time.sleep(.5)
        publish('/ops/localization/request_initial_pose', initial)
        receive_until(lambda: bool(events('initial_pose_published')) and
                      report['received'].get('/ops_test/initialpose', 0) > 0)
        assert report['received'].get('/ops/navigation/events', 0) > 0
        assert report['received'].get('/ops/navigation/goal', 0) > 0
        assert events('feedback')
        report['success'] = True
    except Exception as exc:
        report['error'] = repr(exc)
    finally:
        if ws is not None:
            ws.close()
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        print(json.dumps({k: v for k,v in report.items() if k not in ['events', 'service_responses']},
                         ensure_ascii=False, indent=2))
    return 0 if report['success'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
