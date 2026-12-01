"""Read-only SQLite coverage/time checks and optional ROS content decoding.

No bag playback, ROS node, goal, parameter change or MCAP conversion is performed.
"""

import argparse
import hashlib
import json
import math
from pathlib import Path
import sqlite3
import struct

import yaml

from .artifacts import resolve_message, write_json


HEADER_TYPES = {'sensor_msgs/msg/LaserScan', 'sensor_msgs/msg/Imu',
                'sensor_msgs/msg/CompressedImage', 'sensor_msgs/msg/CameraInfo',
                'nav_msgs/msg/Odometry', 'geometry_msgs/msg/PoseWithCovarianceStamped',
                'limo_msgs/msg/LimoStatus'}


def bag_files(folder):
    folder = Path(folder).resolve()
    info = yaml.safe_load((folder / 'metadata.yaml').read_text(encoding='utf-8'))[
        'rosbag2_bagfile_information']
    names = info['relative_file_paths']
    if not isinstance(names, list) or not names or len(set(names)) != len(names):
        raise ValueError('bag 分卷列表为空或重复')
    paths = []
    for name in names:
        path = folder / name
        if path.is_symlink() or path.resolve().parent != folder or not path.is_file():
            raise ValueError('分卷丢失或路径无效: ' + str(name))
        paths.append(path)
    return info, paths


def inspect_bag(folder):
    """Structural checks only; preserve the public result used by the recorder."""
    report = {'valid': False, 'message_counts': {}, 'topic_types': {}, 'errors': []}
    try:
        info, files = bag_files(folder)
        for path in files:
            with sqlite3.connect(path.as_uri() + '?mode=ro', uri=True) as db:
                if db.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
                    raise ValueError('SQLite 完整性检查失败: ' + path.name)
                rows = db.execute('SELECT t.name,t.type,count(m.id) FROM topics t '
                                  'LEFT JOIN messages m ON m.topic_id=t.id GROUP BY t.id')
                for topic, typ, count in rows:
                    if report['topic_types'].get(topic, typ) != typ:
                        raise ValueError('分卷间话题类型冲突: ' + topic)
                    report['topic_types'][topic] = typ
                    report['message_counts'][topic] = report['message_counts'].get(topic, 0) + count
                if db.execute('SELECT count(*) FROM messages WHERE topic_id NOT IN '
                              '(SELECT id FROM topics)').fetchone()[0]:
                    raise ValueError('消息引用了不存在的话题')
        total = sum(report['message_counts'].values())
        if not total:
            raise ValueError('没有录到任何消息')
        if 'message_count' in info and info['message_count'] != total:
            raise ValueError('metadata 总消息数与数据库不一致')
        for entry in info.get('topics_with_message_count', []):
            topic = entry['topic_metadata']['name']
            if report['message_counts'].get(topic, 0) != entry['message_count']:
                raise ValueError('metadata 话题数量不一致: ' + topic)
        report['valid'] = True
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error, yaml.YAMLError) as exc:
        report['errors'].append(str(exc))
    return report


def inspect_content(topic, msg, state, camera_topic='/limo/recording/camera/compressed'):
    """Return semantic findings for a decoded message; state holds bounded aggregates."""
    findings = []
    if topic == '/odom':
        twist = msg.twist.twist
        if not all(math.isfinite(x) for x in [twist.linear.x, twist.linear.y, twist.angular.z]):
            findings.append(('error', 'nonfinite_odometry_velocity'))
        elif abs(twist.linear.x) > .02 or abs(twist.linear.y) > .02 or abs(twist.angular.z) > .05:
            state['moving_odom_messages'] = state.get('moving_odom_messages', 0) + 1
    if hasattr(msg, 'poses') and hasattr(msg, 'header'):
        parent = msg.header.frame_id
        if not parent or any(p.header.frame_id != parent for p in msg.poses):
            findings.append(('warning', 'path_frame_mismatch'))
        for pose in msg.poses:
            p, q = pose.pose.position, pose.pose.orientation
            if not all(math.isfinite(x) for x in [p.x, p.y, p.z, q.x, q.y, q.z, q.w]):
                findings.append(('error', 'nonfinite_path'))
                break
    if hasattr(msg, 'info') and hasattr(msg.info, 'resolution'):
        if (msg.info.width * msg.info.height != len(msg.data) or not msg.info.width
                or not msg.info.height or not math.isfinite(msg.info.resolution)
                or msg.info.resolution <= 0):
            findings.append(('error', 'invalid_grid'))
    if hasattr(msg, 'ranges'):
        if not len(msg.ranges) or not math.isfinite(msg.angle_increment) or msg.angle_increment <= 0:
            findings.append(('error', 'invalid_scan_geometry'))
        valid = sum(math.isfinite(float(x)) and msg.range_min <= x <= msg.range_max
                    for x in msg.ranges)
        item = state.setdefault('scan', {'frames': 0, 'points': 0, 'valid_points': 0})
        item['frames'] += 1
        item['points'] += len(msg.ranges)
        item['valid_points'] += valid
    if topic in ['/tf', '/tf_static']:
        edges = state.setdefault('tf_edges', {})
        for transform in msg.transforms:
            parent, child = transform.header.frame_id, transform.child_frame_id
            if not parent or not child or parent == child:
                findings.append(('error', 'invalid_tf_edge'))
                continue
            key = parent + ' -> ' + child
            edge = edges.setdefault(key, {'parent': parent, 'child': child,
                                         'static': topic == '/tf_static', 'count': 0,
                                         'first_stamp_ns': None, 'last_stamp_ns': None,
                                         'max_stamp_gap_sec': 0.0})
            stamp = transform.header.stamp.sec * 10**9 + transform.header.stamp.nanosec
            previous = edge['last_stamp_ns']
            if previous is not None and stamp >= previous:
                edge['max_stamp_gap_sec'] = max(edge['max_stamp_gap_sec'], (stamp-previous)/1e9)
            edge['count'] += 1
            edge['first_stamp_ns'] = stamp if edge['first_stamp_ns'] is None else min(
                edge['first_stamp_ns'], stamp)
            edge['last_stamp_ns'] = stamp if previous is None else max(previous, stamp)
            q, p = transform.transform.rotation, transform.transform.translation
            values = [q.x, q.y, q.z, q.w, p.x, p.y, p.z]
            if not all(math.isfinite(x) for x in values) or sum(x*x for x in values[:4]) < .5:
                findings.append(('error', 'invalid_tf_values'))
    if topic == camera_topic:
        import cv2
        import numpy as np
        image = cv2.imdecode(np.frombuffer(bytes(msg.data), dtype=np.uint8), cv2.IMREAD_COLOR)
        if image is None:
            findings.append(('error', 'image_decode_failed'))
        else:
            sizes = state.setdefault('image_sizes', {})
            size = str(image.shape[1]) + 'x' + str(image.shape[0])
            sizes[size] = sizes.get(size, 0) + 1
    if hasattr(msg, 'k') and hasattr(msg, 'width'):
        state.setdefault('camera_info_sizes', {})[str(msg.width) + 'x' + str(msg.height)] = True
    return findings


def validate_session(folder, config=None, decoder=None, structural=None):
    folder = Path(folder)
    if config is None:
        config = yaml.safe_load((folder / 'config/topics.yaml').read_text(encoding='utf-8'))
    basic = structural if structural is not None else inspect_bag(folder / 'bag')
    findings = {}

    def issue(level, code, topic='', detail=''):
        key = (level, code, topic)
        item = findings.setdefault(key, {'severity': level, 'code': code,
                                         'topic': topic, 'count': 0, 'detail': detail})
        item['count'] += 1

    report = {'version': 1, 'profile': config.get('profile', 'legacy'),
              'file_integrity': 'pass' if basic['valid'] else 'fail',
              'structural': basic, 'topics': {}, 'content': 'pending' if decoder is None else 'checked',
              'mcap_validation': 'pending', 'foxglove_ui': 'not_checked', 'cloud': 'not_checked',
              'analysis_ready': False,
              'limitations': ['Counts/rates alone cannot prove zero source message loss',
                              'Action target service requests are not automatically recorded',
                              'TF topology/coverage checks do not prove localization accuracy']}
    for error in basic['errors']:
        issue('error', 'bag_structure', detail=error)
    if basic['valid']:
        counts = basic['message_counts']
        for topic in config.get('required_topics', []):
            if not counts.get(topic):
                issue('error', 'missing_required_topic', topic)
        camera = config.get('camera', {})
        if camera.get('enabled') and not counts.get(camera['output']):
            issue('error', 'missing_camera', camera['output'])
        for topic in config.get('topics', []):
            if not counts.get(topic) and topic not in config.get('required_topics', []):
                # Event-triggered/optional streams are listed, not treated as corruption.
                report['topics'][topic] = {'count': 0, 'note': 'No messages; may be event-triggered'}
        settings = config.get('validation', {})
        threshold = settings.get('header_offset_warning_sec', 5.0)
        gaps = settings.get('gap_warning_sec', {})
        digests, previous, previous_headers, decode_state = {}, {}, {}, {}
        _, files = bag_files(folder / 'bag')
        for path in files:
            with sqlite3.connect(path.as_uri() + '?mode=ro', uri=True) as db:
                topics = {r[0]: (r[1], r[2], r[3]) for r in db.execute(
                    'SELECT id,name,type,serialization_format FROM topics')}
                for tid, stamp, raw in db.execute('SELECT topic_id,timestamp,data FROM messages ORDER BY id'):
                    topic, typ, fmt = topics[tid]
                    stat = report['topics'].setdefault(topic, {'count': 0})
                    stat['count'] += 1
                    stat['type'] = typ
                    stat['first_time_ns'] = min(stat.get('first_time_ns', stamp), stamp)
                    stat['last_time_ns'] = max(stat.get('last_time_ns', stamp), stamp)
                    if topic in previous:
                        gap = (stamp - previous[topic]) / 1e9
                        stat['max_gap_sec'] = max(stat.get('max_gap_sec', 0.0), gap)
                        if gap < 0:
                            issue('warning', 'receive_time_regression', topic)
                    previous[topic] = stamp
                    digest = digests.setdefault(topic, hashlib.sha256())
                    digest.update(int(stamp).to_bytes(8, 'little', signed=True))
                    digest.update(len(raw).to_bytes(8, 'little'))
                    digest.update(raw)
                    if fmt != 'cdr':
                        issue('error', 'unsupported_serialization', topic, fmt)
                        continue
                    if typ in HEADER_TYPES:
                        try:
                            if len(raw) < 12 or raw[:2] not in [b'\x00\x01', b'\x00\x00']:
                                raise ValueError('Not supported plain CDR')
                            sec, nsec = struct.unpack_from(('<' if raw[1] else '>') + 'iI', raw, 4)
                            header_ns = sec * 10**9 + nsec
                            if nsec >= 10**9 or header_ns <= 0:
                                issue('warning', 'invalid_header_stamp', topic)
                            if topic in previous_headers and header_ns < previous_headers[topic]:
                                issue('warning', 'header_time_regression', topic)
                            previous_headers[topic] = header_ns
                            offset = (header_ns - stamp) / 1e9
                            stat['max_abs_header_offset_sec'] = max(
                                stat.get('max_abs_header_offset_sec', 0.0), abs(offset))
                            if abs(offset) > threshold:
                                issue('warning', 'header_time_offset', topic,
                                      'Header differs from bag receive time by more than configured threshold')
                        except (ValueError, struct.error):
                            issue('error', 'malformed_cdr_header', topic)
                    if decoder is not None:
                        try:
                            value = decoder(raw, typ)
                            for level, code in inspect_content(topic, value, decode_state,
                                                               camera.get('output', '')):
                                issue(level, code, topic)
                            stat['decoded'] = stat.get('decoded', 0) + 1
                        except Exception as exc:
                            issue('error', 'content_decode_failed', topic, str(exc))
        for topic, stat in report['topics'].items():
            if not stat['count']:
                continue
            span = (stat['last_time_ns'] - stat['first_time_ns']) / 1e9
            stat['span_sec'] = span
            stat['mean_hz'] = (stat['count'] - 1) / span if span > 0 else None
            stat['cdr_timestamp_sha256'] = digests[topic].hexdigest()
            if topic in gaps and stat.get('max_gap_sec', 0) > gaps[topic]:
                issue('warning', 'stream_gap', topic, 'Longest receive-time gap exceeds profile threshold')
        if decoder is not None:
            report['content_details'] = decode_state
            if decode_state.get('moving_odom_messages') and not counts.get('/cmd_vel'):
                issue('warning', 'motion_without_recorded_command', '/cmd_vel',
                      'May be manual motion or a different command topic; inspect control mode')
            edges = decode_state.get('tf_edges', {})
            parents = {}
            for edge in edges.values():
                parents.setdefault(edge['child'], set()).add(edge['parent'])
            for child, choices in parents.items():
                if len(choices) > 1:
                    issue('error', 'conflicting_tf_parents', child, ', '.join(sorted(choices)))
            for target in settings.get('required_tf_frames', ['odom', 'base_link', 'laser_link']):
                reachable = {'map'}
                for _ in range(len(edges) + 1):
                    for edge in edges.values():
                        if edge['parent'] in reachable:
                            reachable.add(edge['child'])
                if target not in reachable:
                    issue('error', 'missing_tf_chain', target)
            for key, edge in edges.items():
                if not edge['static'] and edge['max_stamp_gap_sec'] > settings.get('tf_gap_warning_sec', 1.0):
                    issue('warning', 'dynamic_tf_gap', key)
            if (decode_state.get('image_sizes') and decode_state.get('camera_info_sizes')
                    and not set(decode_state['image_sizes']).issubset(decode_state['camera_info_sizes'])):
                issue('warning', 'camera_info_size_mismatch')
    schemas = folder / 'config/ros2-schemas.json'
    if not schemas.is_file():
        issue('warning', 'message_definitions_missing')
    else:
        schema = json.loads(schemas.read_text(encoding='utf-8'))
        missing = set(basic['topic_types'].values()) - set(schema.get('types', {}))
        if missing or schema.get('errors') or schema.get('complete') is False:
            issue('warning', 'message_definitions_incomplete', detail=', '.join(sorted(missing)))
    session_file = folder / 'session.yaml'
    if session_file.exists():
        meta = yaml.safe_load(session_file.read_text(encoding='utf-8'))
        if meta.get('clean_shutdown') is False:
            issue('warning', 'unclean_shutdown')
        for warning in meta.get('input_warnings', []):
            issue('warning', 'navigation_input', detail=warning)
        for source in meta.get('observation_inputs', []):
            if source.get('has_publisher') and not basic['message_counts'].get(source['topic']):
                issue('warning', 'observation_source_not_recorded', source['topic'])
        for phase in ['snapshot_start', 'snapshot_end']:
            snapshot = meta.get(phase, {})
            for node, value in snapshot.get('nodes', {}).items():
                if 'error' in value:
                    issue('warning', 'parameter_snapshot_missing', node, value['error'])
            if not snapshot.get('map') or snapshot['map'].get('error'):
                issue('warning', 'map_file_snapshot_missing', detail=phase)
    report['findings'] = list(findings.values())
    levels = {item['severity'] for item in findings.values()}
    report['status'] = 'fail' if 'error' in levels else 'warning' if 'warning' in levels else 'pass'
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('session', type=Path)
    parser.add_argument('--deep', action='store_true', help='Use installed ROS types/OpenCV to decode all messages')
    parser.add_argument('--output', type=Path, help='Write outside archived session to preserve its manifest')
    args = parser.parse_args()
    decoder = None
    if args.deep:
        from rclpy.serialization import deserialize_message
        cache = {}

        def decoder(raw, typename):
            if typename not in cache:
                cache[typename] = resolve_message(typename)
            return deserialize_message(raw, cache[typename])
    result = validate_session(args.session, decoder=decoder)
    if args.output:
        if args.session.resolve() in args.output.resolve().parents or args.output.exists():
            parser.error('Report must be a new file outside the archived session')
        write_json(args.output, result)
    print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
    return 1 if result['status'] == 'fail' else 0


if __name__ == '__main__':
    raise SystemExit(main())
