import hashlib
import json
from pathlib import Path
import sqlite3
import struct
from types import SimpleNamespace as NS

import pytest

from limo_recording.artifacts import export_schemas, write_manifest
from limo_recording.recorder import write_yaml
from limo_recording.validation import inspect_bag, inspect_content, validate_session


def session(root, count=2, metadata_count=2):
    (root / 'bag').mkdir()
    (root / 'config').mkdir()
    typ = 'limo_msgs/msg/LimoStatus'
    with sqlite3.connect(str(root / 'bag/test.db3')) as db:
        db.execute('CREATE TABLE topics (id INTEGER PRIMARY KEY,name TEXT,type TEXT,serialization_format TEXT)')
        db.execute('CREATE TABLE messages (id INTEGER PRIMARY KEY,topic_id INTEGER,timestamp INTEGER,data BLOB)')
        db.execute('INSERT INTO topics VALUES (1,?,?,?)', ('/limo_status', typ, 'cdr'))
        for index in range(count):
            # Reproduce the real seconds-as-nanoseconds timestamp regression.
            raw = b'\x00\x01\x00\x00' + struct.pack('<iI', 1, 796018260)
            db.execute('INSERT INTO messages VALUES (?,?,?,?)',
                       (index + 1, 1, 1796018260000000000 + index * 10**9, raw))
    write_yaml(root / 'bag/metadata.yaml', {'rosbag2_bagfile_information': {
        'relative_file_paths': ['test.db3'], 'message_count': metadata_count}})
    cfg = {'profile': 'test', 'required_topics': ['/limo_status'],
           'topics': ['/limo_status', '/cmd_vel', '/initialpose'], 'camera': {'enabled': False}}
    write_yaml(root / 'config/topics.yaml', cfg)
    return cfg


def test_metadata_mismatch_duplicate_and_missing_parts(tmp_path):
    session(tmp_path, metadata_count=3)
    assert not inspect_bag(tmp_path / 'bag')['valid']
    write_yaml(tmp_path / 'bag/metadata.yaml', {'rosbag2_bagfile_information': {
        'relative_file_paths': ['test.db3', 'test.db3']}})
    assert not inspect_bag(tmp_path / 'bag')['valid']
    write_yaml(tmp_path / 'bag/metadata.yaml', {'rosbag2_bagfile_information': {
        'relative_file_paths': ['missing.db3']}})
    assert not inspect_bag(tmp_path / 'bag')['valid']
    assert not (tmp_path / 'bag/missing.db3').exists()


def test_header_units_warning_and_event_topics_not_false_failures(tmp_path):
    cfg = session(tmp_path)
    result = validate_session(tmp_path)
    assert result['status'] == 'warning'
    assert any(f['code'] == 'header_time_offset' and f['count'] == 2 for f in result['findings'])
    assert not any(f['topic'] in ['/cmd_vel', '/initialpose'] for f in result['findings'])
    assert not result['analysis_ready'] and result['mcap_validation'] == 'pending'
    cfg['required_topics'].append('/scan')
    assert validate_session(tmp_path, cfg)['status'] == 'fail'


def test_manifest_detects_modification_and_does_not_include_itself(tmp_path):
    (tmp_path / 'raw.bin').write_bytes(b'original')
    manifest = write_manifest(tmp_path)
    assert [f['path'] for f in manifest['files']] == ['raw.bin']
    assert manifest['files'][0]['sha256'] == hashlib.sha256(b'original').hexdigest()
    assert write_manifest(tmp_path) == manifest
    (tmp_path / 'raw.bin').write_bytes(b'changed')
    assert write_manifest(tmp_path)['files'][0]['sha256'] != manifest['files'][0]['sha256']


def test_generated_action_schema_recurses_and_keeps_failures_explicit():
    class BasicType:
        typename = 'double'

    class NamespacedType:
        namespaces = ['nav2_msgs', 'action']
        name = 'NavigateToPose_Feedback'

    class Generated:
        SLOT_TYPES = [NamespacedType()]

        @staticmethod
        def get_fields_and_field_types():
            return {'feedback': 'nav2_msgs/NavigateToPose_Feedback'}

    class Feedback:
        SLOT_TYPES = [BasicType()]

        @staticmethod
        def get_fields_and_field_types():
            return {'distance_remaining': 'double'}

    classes = {'nav2_msgs/action/NavigateToPose_FeedbackMessage': Generated,
               'nav2_msgs/action/NavigateToPose_Feedback': Feedback}
    result = export_schemas([next(iter(classes))], classes.__getitem__)
    assert result['complete'] and len(result['types']) == 2
    assert result['types']['nav2_msgs/action/NavigateToPose_Feedback'] == 'float64 distance_remaining\n'
    assert not export_schemas(['missing/msg/Type'], classes.__getitem__)['complete']


def test_path_frame_grid_size_and_invalid_scan_are_distinguished():
    path = NS(header=NS(frame_id='map'), poses=[NS(header=NS(frame_id=''), pose=NS(
        position=NS(x=0., y=0., z=0.), orientation=NS(x=0., y=0., z=0., w=1.)))])
    assert ('warning', 'path_frame_mismatch') in inspect_content('/plan', path, {})
    assert ('error', 'invalid_grid') in inspect_content('/map', NS(
        info=NS(width=2, height=2, resolution=.05), data=[0]), {})
    state = {}
    assert not inspect_content('/scan', NS(ranges=[float('inf'), float('nan'), 1.],
                                          range_min=.1, range_max=10., angle_increment=.01), state)
    assert state['scan']['valid_points'] == 1


def test_costmap_observation_discovery_includes_late_sources():
    pytest.importorskip('rclpy')
    from limo_recording.ros_support import Observer
    observer = object.__new__(Observer)
    observer.read_parameters = lambda node: {
        'plugins': ['obstacle', 'disabled'], 'obstacle.enabled': True,
        'obstacle.observation_sources': 'scan cloud',
        'obstacle.scan.topic': '/scan', 'obstacle.scan.data_type': 'LaserScan',
        'obstacle.cloud.topic': 'depth/points', 'obstacle.cloud.data_type': 'PointCloud2',
        'disabled.enabled': False, 'disabled.observation_sources': 'unused',
        'disabled.unused.topic': '/unused'}
    observer.get_publishers_info_by_topic = lambda name: [True] if name == '/scan' else []
    result = observer.discover_inputs()
    assert set(result['topics']) == {'/scan', '/local_costmap/depth/points',
                                     '/global_costmap/depth/points'}
    assert len(result['warnings']) == 2
    assert '/unused' not in result['topics']
