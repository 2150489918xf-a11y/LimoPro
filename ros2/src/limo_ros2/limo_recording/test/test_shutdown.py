"""Exercise the native-hang escape hatch in disposable Linux processes."""

import os
from pathlib import Path
import signal
import subprocess
import sys

import pytest


pytestmark = pytest.mark.skipif(sys.platform != 'linux', reason='Vehicle uses Linux')


def run_script(code):
    env = dict(os.environ)
    package = str(Path(__file__).parents[1])
    env['PYTHONPATH'] = package + os.pathsep + env.get('PYTHONPATH', '')
    return subprocess.run([sys.executable, '-c', code], env=env,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          timeout=8, encoding='utf-8')


def test_normal_cleanup_cancels_watchdog():
    result = run_script('''
from limo_recording.shutdown import ShutdownWatchdog
with ShutdownWatchdog(timeout_sec=2) as guard:
    print('normal teardown', flush=True)
assert guard.process.returncode == 0
print('cancelled', flush=True)
''')
    assert result.returncode == 0, result.stderr
    assert 'cancelled' in result.stdout
    assert '资源清理超过' not in result.stderr


def test_cli_finishes_recording_before_deadline_and_escapes_native_hang(tmp_path):
    saved = tmp_path / 'saved.txt'
    closed = tmp_path / 'closed.txt'
    result = run_script('''
import ctypes
from pathlib import Path
import sys
import time
import types
from limo_recording.shutdown import ShutdownWatchdog

saved = Path({saved!r})
closed = Path({closed!r})
pending = saved.parent / 'pending'
pending.mkdir()

ament = types.ModuleType('ament_index_python.packages')
ament.get_package_share_directory = lambda _: {package!r}
sys.modules['ament_index_python'] = types.ModuleType('ament_index_python')
sys.modules['ament_index_python.packages'] = ament
ros = types.ModuleType('rclpy')
ros.init = lambda **_: None
ros.ok = lambda: True
ros.shutdown = lambda: None
sys.modules['rclpy'] = ros

class Observer:
    def __init__(self, *_): pass
    def close(self):
        assert closed.exists(), 'Recorder still owns its files'
        # PyDLL holds the GIL, reproducing native DDS teardown blocking Python.
        ctypes.PyDLL(None).sleep(30)

support = types.ModuleType('limo_recording.ros_support')
support.Observer = Observer
sys.modules['limo_recording.ros_support'] = support

class Recorder:
    def __init__(self, *_):
        self.active = False
        self.store = types.SimpleNamespace(pending=pending)
    def start(self, *_): self.active = True
    def tick(self): return None
    def finish(self, **_):
        # Deliberately slower than the DDS deadline: saving must finish first.
        time.sleep(.6)
        saved.write_text('finalized', encoding='utf-8')
        self.active = False
        return dict(state='saved')
    def close(self):
        assert saved.exists()
        closed.write_text('closed', encoding='utf-8')

from limo_recording import cli
cli.Recorder = Recorder
cli.ShutdownWatchdog = lambda: ShutdownWatchdog(timeout_sec=.2)
sys.argv = ['recorder', '--duration', '.01', '--no-camera']
cli.main()
'''.format(saved=str(saved), closed=str(closed),
           package=str(Path(__file__).parents[1])))
    assert result.returncode == -signal.SIGKILL, result.stderr
    assert saved.read_text(encoding='utf-8') == 'finalized'
    assert closed.read_text(encoding='utf-8') == 'closed'
    assert '录制文件已完成收尾' in result.stderr
