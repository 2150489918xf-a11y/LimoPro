import sqlite3
from pathlib import Path

import pytest
import yaml

from limo_recording.recorder import SessionStore, copy_map, inspect_bag, load_config, write_yaml


def make_bag(path):
    path.mkdir()
    with sqlite3.connect(str(path / 'test_0.db3')) as db:
        db.execute('CREATE TABLE topics (id INTEGER PRIMARY KEY, name TEXT, type TEXT)')
        db.execute('CREATE TABLE messages (id INTEGER PRIMARY KEY, topic_id INTEGER)')
        db.execute("INSERT INTO topics VALUES (1, '/scan', 'sensor_msgs/msg/LaserScan')")
        db.execute('INSERT INTO messages VALUES (1, 1)')
    write_yaml(path / 'metadata.yaml', {'rosbag2_bagfile_information': {
        'relative_file_paths': ['test_0.db3']}})


def test_save_and_discard_only_owned_session(tmp_path):
    store = SessionStore(tmp_path / 'records')
    first, meta = store.begin('../../test')
    (first / 'important.txt').write_text('keep')
    destination = store.save(first, meta)
    assert (destination / 'important.txt').read_text() == 'keep'
    second, other = store.begin('discard')
    with pytest.raises(ValueError):
        store.discard(destination, meta['session_id'])
    with pytest.raises(ValueError):
        store.discard(second, 'wrong identity')
    store.discard(second, other['session_id'])
    assert not second.exists() and destination.exists()


def test_reject_symlink_session_and_root(tmp_path):
    outside = tmp_path / 'outside'
    outside.mkdir()
    try:
        (tmp_path / 'pending').symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip('Symlink creation unavailable')
    with pytest.raises(ValueError):
        SessionStore(tmp_path)


def test_bag_integrity_and_missing_metadata(tmp_path):
    make_bag(tmp_path / 'bag')
    report = inspect_bag(tmp_path / 'bag')
    assert report['valid'] and report['message_counts']['/scan'] == 1
    (tmp_path / 'bag/metadata.yaml').unlink()
    assert not inspect_bag(tmp_path / 'bag')['valid']


def test_bag_metadata_cannot_escape_folder(tmp_path):
    make_bag(tmp_path / 'bag')
    write_yaml(tmp_path / 'bag/metadata.yaml', {'rosbag2_bagfile_information': {
        'relative_file_paths': ['../another.db3']}})
    assert not inspect_bag(tmp_path / 'bag')['valid']


def test_map_copy_is_relocatable_and_preserves_image(tmp_path):
    source = tmp_path / 'original'
    source.mkdir()
    (source / 'lab.pgm').write_bytes(b'P5\n1 1\n255\n\x00')
    write_yaml(source / 'lab.yaml', {'image': 'lab.pgm', 'resolution': .05})
    info = copy_map(source / 'lab.yaml', tmp_path / 'snapshot')
    copied = yaml.safe_load((tmp_path / 'snapshot/map.yaml').read_text())
    assert copied['image'] == 'map.pgm'
    assert (tmp_path / 'snapshot/map.pgm').read_bytes() == (source / 'lab.pgm').read_bytes()
    assert len(info['sha256']['image']) == 64


def test_invalid_camera_config_is_rejected(tmp_path):
    source = Path(__file__).parents[1] / 'config/topics.yaml'
    cfg = load_config(source)
    cfg['camera']['fps'] = 0
    write_yaml(tmp_path / 'bad.yaml', cfg)
    with pytest.raises(ValueError):
        load_config(tmp_path / 'bad.yaml')


def test_qos_is_accepted_by_installed_rosbag2():
    api = pytest.importorskip('ros2bag.api')
    source = Path(__file__).parents[1] / 'config/qos.yaml'
    profiles = api.convert_yaml_to_qos_profile(yaml.safe_load(source.read_text()))
    assert '/tf_static' in profiles and '/map' in profiles


def test_foxy_sigint_return_code_only_counts_after_requested_stop(tmp_path, monkeypatch):
    from limo_recording.recorder import Child
    import signal

    class Process:
        pid = 123
        returncode = None

        def poll(self):
            return self.returncode

        def wait(self, timeout):
            self.returncode = signal.SIGINT

    child = Child.__new__(Child)
    child.process = Process()
    child.log = (tmp_path / 'child.log').open('ab')
    monkeypatch.setattr('os.killpg', lambda pid, signum: None)
    assert child.stop(1)
    child.log = (tmp_path / 'child.log').open('ab')
    assert not child.stop(1)  # An already-exited code 2 is not normal shutdown.


def test_terminal_reads_batched_commands_without_an_extra_keystroke():
    import os
    from limo_recording.cli import TerminalLines
    read_fd, write_fd = os.pipe()
    with os.fdopen(read_fd, 'r', encoding='utf-8') as stream:
        terminal = TerminalLines(stream)
        os.write(write_fd, '4\n5 事件\n3\ndiscard\n'.encode())
        os.close(write_fd)
        assert [terminal.read(.1) for _ in range(4)] == ['4', '5 事件', '3', 'discard']
        with pytest.raises(EOFError):
            terminal.read(.1)
