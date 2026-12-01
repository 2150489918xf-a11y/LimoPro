"""Opt-in bounded history replay. Never run on the real control domain."""

import json
import hashlib
import os
from pathlib import Path
import sqlite3
import time

import pytest


@pytest.mark.skipif(not os.environ.get('LIMO_TEST_SOURCE_DB'), reason='Opt-in isolated ROS replay')
def test_isolated_history_recording_and_attachments(tmp_path):
    import rclpy
    from rclpy.node import Node
    from rclpy.qos import QoSProfile, ReliabilityPolicy, DurabilityPolicy
    from rclpy.serialization import deserialize_message
    from limo_recording.artifacts import resolve_message, sha256_file
    from limo_recording.recorder import Recorder, load_config
    from limo_recording.ros_support import Observer
    from limo_recording.validation import validate_session

    uri = os.environ.get('CYCLONEDDS_URI', '')
    assert os.environ.get('ROS_DOMAIN_ID') == '77'
    assert os.environ.get('ROS_LOCALHOST_ONLY') == '1'
    assert os.environ.get('RMW_IMPLEMENTATION') == 'rmw_cyclonedds_cpp'
    assert '<NetworkInterfaceAddress>lo</NetworkInterfaceAddress>' in uri
    assert '<AllowMulticast>false</AllowMulticast>' in uri
    db_path = Path(os.environ['LIMO_TEST_SOURCE_DB']).resolve()
    source_hash = sha256_file(db_path)
    source = sqlite3.connect(db_path.as_uri() + '?mode=ro', uri=True)
    rows = source.execute('SELECT id,name,type FROM topics WHERE id IN '
                          '(SELECT DISTINCT topic_id FROM messages)').fetchall()
    start_time = source.execute('SELECT min(timestamp) FROM messages').fetchone()[0]
    rclpy.init(args=[])
    node = Node('recording_v2_validation_source', enable_rosout=False)
    observer = recorder = None
    try:
        until = time.monotonic() + 1
        while time.monotonic() < until:
            rclpy.spin_once(node, timeout_sec=.05)
        assert node.get_node_names() == [node.get_name()], 'Isolated domain occupied'
        publishers = {}
        for tid, topic, typ in rows:
            qos = QoSProfile(depth=100, reliability=ReliabilityPolicy.RELIABLE,
                             durability=(DurabilityPolicy.TRANSIENT_LOCAL
                                         if topic in ['/map', '/tf_static',
                                                      '/local_costmap/costmap', '/global_costmap/costmap']
                                         else DurabilityPolicy.VOLATILE))
            publishers[tid] = node.create_publisher(resolve_message(typ), topic, qos)
        package = Path(__file__).parents[1]
        cfg = load_config(package / 'config/topics.yaml')
        cfg['output_root'] = str(tmp_path / 'records')
        cfg['camera']['enabled'] = False  # historical JPEG is already compressed
        cfg['topics'] = sorted(set(cfg['topics'] + [r[1] for r in rows]))
        observer = Observer(cfg['required_topics'])
        recorder = Recorder(cfg, package / 'config/topics.yaml', package / 'config/qos.yaml', observer)
        recorder.start('isolated_history')
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            rclpy.spin_once(node, timeout_sec=.05)
            if all(p.get_subscription_count() for p in publishers.values()):
                break
        else:
            pytest.fail('Recorder subscriptions not ready')
        # Allow recorder discovery as well as health watchers to settle.
        until = time.monotonic() + 3
        while time.monotonic() < until:
            rclpy.spin_once(node, timeout_sec=.05)
        started = time.monotonic()
        published = 0
        expected = {}
        topic_names = {r[0]: r[1] for r in rows}
        for tid, stamp, raw in source.execute('SELECT topic_id,timestamp,data FROM messages '
                                              'WHERE timestamp<=? ORDER BY timestamp,id',
                                              (start_time + 20 * 10**9,)):
            due = started + (stamp - start_time) / 1e9
            while time.monotonic() < due:
                rclpy.spin_once(node, timeout_sec=min(.01, max(0., due-time.monotonic())))
            publishers[tid].publish(raw)
            published += 1
            digest = expected.setdefault(topic_names[tid], hashlib.sha256())
            digest.update(len(raw).to_bytes(8, 'little'))
            digest.update(raw)
        until = time.monotonic() + 1
        while time.monotonic() < until:
            rclpy.spin_once(node, timeout_sec=.05)
        result = recorder.finish()
        assert result['state'] == 'saved', result
        assert sum(result['message_counts'].values()) == published
        session = Path(result['directory'])
        schemas = json.loads((session / 'config/ros2-schemas.json').read_text())
        assert schemas['complete'] and not schemas['errors']
        assert 'nav2_msgs/action/NavigateToPose_Feedback' in schemas['types']
        cache = {}

        def decode(raw, typ):
            if typ not in cache:
                cache[typ] = resolve_message(typ)
            return deserialize_message(raw, cache[typ])

        deep = validate_session(session, decoder=decode)
        assert not [f for f in deep['findings'] if f['severity'] == 'error'], deep['findings']
        assert any(f['code'] == 'header_time_offset' and f['topic'] == '/limo_status'
                   for f in deep['findings'])
        assert sum(t.get('decoded', 0) for t in deep['topics'].values()) == published
        actual = {}
        for part in sorted((session / 'bag').glob('*.db3')):
            with sqlite3.connect(part.as_uri() + '?mode=ro', uri=True) as recorded:
                for topic, raw in recorded.execute('SELECT t.name,m.data FROM messages m JOIN topics t '
                                                   'ON m.topic_id=t.id ORDER BY m.id'):
                    digest = actual.setdefault(topic, hashlib.sha256())
                    digest.update(len(raw).to_bytes(8, 'little'))
                    digest.update(raw)
        assert {t: h.hexdigest() for t,h in actual.items()} == {
            t: h.hexdigest() for t,h in expected.items()}
        manifest = json.loads((session / 'manifest.json').read_text())
        assert all(sha256_file(session / f['path']) == f['sha256'] for f in manifest['files'])
        assert (session / 'logs/tegrastats.jsonl').stat().st_size > 0
        assert sha256_file(db_path) == source_hash
        print('ISOLATED_RESULT', json.dumps({'session': str(session), 'messages': published,
                                            'deep_status': deep['status'],
                                            'all_payload_hashes_match': True,
                                            'definitions': len(schemas['types']),
                                            'manifest_files': len(manifest['files'])}))
    finally:
        if recorder:
            recorder.close()
        if observer:
            observer.close()
        node.destroy_node()
        rclpy.shutdown()
        source.close()
