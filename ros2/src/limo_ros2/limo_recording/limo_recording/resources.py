"""Timestamp tegrastats output without changing the navigation process."""

import argparse
from datetime import datetime
import json
from pathlib import Path
import signal
import subprocess
import time


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--raw', required=True, type=Path)
    args = parser.parse_args()
    child = subprocess.Popen(['tegrastats', '--interval', '1000'], stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, universal_newlines=True, bufsize=1)

    def stop(signum, frame):
        if child.poll() is None:
            child.send_signal(signum)

    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)
    try:
        with args.raw.open('x', encoding='utf-8', buffering=1) as raw:
            for line in child.stdout:
                raw.write(line)
                print(json.dumps({'received_at': datetime.now().astimezone().isoformat(),
                                  'received_time_ns': time.time_ns(),
                                  'monotonic_ns': time.monotonic_ns(),
                                  'text': line.rstrip('\n')}, ensure_ascii=False), flush=True)
        return child.wait(timeout=3)
    finally:
        if child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=3)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=3)
        child.stdout.close()


if __name__ == '__main__':
    raise SystemExit(main())
