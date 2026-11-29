"""Offline AVI export from Foxy SQLite bags; no recorder or vehicle connection."""

import argparse
import csv
import heapq
from pathlib import Path
import sqlite3

import yaml


def camera_messages(bag, topic):
    metadata = yaml.safe_load((bag / 'metadata.yaml').read_text())
    connections = []
    streams = []
    try:
        for name in metadata['rosbag2_bagfile_information']['relative_file_paths']:
            path = bag / name
            if path.is_symlink() or path.resolve().parent != bag.resolve():
                raise ValueError('无效的 bag 分卷路径')
            db = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)
            connections.append(db)
            streams.append(iter(db.execute(
                'SELECT m.timestamp, m.data FROM messages m JOIN topics t ON t.id=m.topic_id '
                'WHERE t.name=? ORDER BY m.timestamp, m.id', (topic,))))
        yield from heapq.merge(*streams, key=lambda row: row[0])
    finally:
        for db in connections:
            db.close()


def main():
    import cv2
    import numpy as np
    from rclpy.serialization import deserialize_message
    from sensor_msgs.msg import CompressedImage
    parser = argparse.ArgumentParser(description='离线导出相机 AVI，保留接收时间间隔和逐帧时间表')
    parser.add_argument('bag', type=Path, help='包含 metadata.yaml 的 bag 目录')
    parser.add_argument('output', type=Path, help='输出 .avi 文件，MJPEG 编码，无音频')
    parser.add_argument('--topic', default='/limo/recording/camera/compressed')
    parser.add_argument('--fps', type=float, default=5.0)
    args = parser.parse_args()
    if not 0 < args.fps <= 30 or args.output.suffix.lower() != '.avi':
        parser.error('fps 应为 0–30，输出后缀应为 .avi')
    sidecar = args.output.with_suffix('.timestamps.csv')
    if args.output.exists() or sidecar.exists():
        parser.error('输出已存在，不覆盖已有视频或时间表')
    writer = None
    frame_index = 0
    previous = None
    first_stamp = None
    previous_stamp = None
    previous_header = None
    try:
        with sidecar.open('x', newline='', encoding='utf-8') as stream:
            table = csv.writer(stream)
            table.writerow(['frame', 'video_seconds', 'bag_receive_nanoseconds',
                            'source_header_nanoseconds', 'repeated_frame'])
            for stamp, data in camera_messages(args.bag.resolve(), args.topic):
                msg = deserialize_message(data, CompressedImage)
                image = cv2.imdecode(np.frombuffer(msg.data, dtype=np.uint8), cv2.IMREAD_COLOR)
                if image is None:
                    continue
                if writer is None:
                    height, width = image.shape[:2]
                    writer = cv2.VideoWriter(str(args.output), cv2.VideoWriter_fourcc(*'MJPG'),
                                             args.fps, (width, height))
                    if not writer.isOpened():
                        raise RuntimeError('OpenCV 无法打开 MJPEG AVI 编码器')
                    first_stamp = stamp
                if image.shape[:2] != (height, width):
                    raise ValueError('录像中相机分辨率变化，导出停止')
                target_frame = int(round((stamp - first_stamp) / 1e9 * args.fps))
                while previous is not None and frame_index < target_frame:
                    writer.write(previous)
                    table.writerow([frame_index, frame_index/args.fps, previous_stamp,
                                    previous_header, True])
                    frame_index += 1
                previous = image
                previous_stamp = stamp
                previous_header = msg.header.stamp.sec*10**9 + msg.header.stamp.nanosec
                if frame_index == target_frame:
                    writer.write(image)
                    table.writerow([frame_index, frame_index/args.fps, stamp, previous_header, False])
                    frame_index += 1
        if writer is None:
            raise RuntimeError('指定话题没有可解码的相机消息')
        print('已导出 {} 帧：{}；时间表：{}'.format(frame_index, args.output, sidecar))
    finally:
        if writer:
            writer.release()
