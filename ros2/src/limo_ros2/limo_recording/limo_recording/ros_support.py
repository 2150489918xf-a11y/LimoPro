"""ROS adapters: live snapshots, JPEG images and session-scoped structured logs."""

from collections import Counter
import json
import os
from pathlib import Path
import subprocess
import threading
import time
import xml.etree.ElementTree as ET

import rclpy
from rcl_interfaces.msg import Log
from rcl_interfaces.srv import GetParameters, ListParameters
from rclpy.executors import SingleThreadedExecutor
from rclpy.node import Node
from rclpy.parameter import Parameter
from rclpy.qos import qos_profile_sensor_data, QoSProfile, DurabilityPolicy, ReliabilityPolicy
from sensor_msgs.msg import CompressedImage, Image

from .recorder import copy_map, timestamp, write_yaml
from .artifacts import write_json


class Observer(Node):
    def __init__(self, required_topics):
        super().__init__('limo_recording_' + str(os.getpid()))
        self.guard = threading.RLock()
        self.folder = None
        self.log_file = None
        self.camera_cfg = None
        self.camera_sub = None
        self.camera_pub = None
        self.counts = Counter()
        self.last_seen = {}
        self.next_frame = 0
        self.encode_errors = 0
        self.required_topics = required_topics
        self.watchers = {}
        self.bridge = None
        self.create_subscription(Log, '/rosout', self.on_log, qos_profile_sensor_data)
        self.create_timer(2, self.attach_watchers)
        self.executor_ = SingleThreadedExecutor()
        self.executor_.add_node(self)
        self.thread = threading.Thread(target=self.executor_.spin, daemon=True)
        self.thread.start()

    def attach_watchers(self):
        from rosidl_runtime_py.utilities import get_message
        types = dict(self.get_topic_names_and_types())
        for topic in self.required_topics:
            if topic in self.watchers or topic not in types:
                continue
            try:
                qos = (QoSProfile(depth=100, reliability=ReliabilityPolicy.RELIABLE,
                                  durability=DurabilityPolicy.TRANSIENT_LOCAL)
                       if topic in ['/map', '/tf_static'] else qos_profile_sensor_data)
                self.watchers[topic] = self.create_subscription(
                    get_message(types[topic][0]), topic,
                    lambda msg, name=topic: self.seen(name), qos)
            except (ImportError, ValueError, AttributeError):
                pass

    def seen(self, name):
        with self.guard:
            if self.folder:
                self.counts[name] += 1
                self.last_seen[name] = time.monotonic()

    def on_log(self, msg):
        with self.guard:
            if self.log_file:
                self.log_file.write(json.dumps({
                    'received_at': timestamp(), 'stamp_sec': msg.stamp.sec,
                    'stamp_nanosec': msg.stamp.nanosec, 'level': msg.level,
                    'node': msg.name, 'message': msg.msg, 'file': msg.file,
                    'function': msg.function, 'line': msg.line}, ensure_ascii=False) + '\n')

    def on_image(self, msg):
        with self.guard:
            if not self.camera_cfg or not self.folder:
                return
            now = time.monotonic()
            self.counts['camera_input'] += 1
            self.last_seen['camera_input'] = now
            if now < self.next_frame:
                return
            self.next_frame = now + 1 / self.camera_cfg['fps']
            try:
                import cv2
                image = self.bridge.imgmsg_to_cv2(msg, desired_encoding='bgr8')
                ok, encoded = cv2.imencode('.jpg', image, [
                    cv2.IMWRITE_JPEG_QUALITY, self.camera_cfg['jpeg_quality']])
                if not ok:
                    raise ValueError('JPEG 编码失败')
                compressed = CompressedImage()
                compressed.header = msg.header
                compressed.format = 'bgr8; jpeg compressed bgr8'
                compressed.data = encoded.tobytes()
                self.camera_pub.publish(compressed)
                self.counts['camera_output'] += 1
                self.last_seen['camera_output'] = time.monotonic()
            except Exception as exc:
                self.encode_errors += 1
                if self.encode_errors == 1:
                    self.get_logger().error('相机编码失败: ' + str(exc))

    def begin(self, folder, camera):
        # There must be exactly one owner of the dedicated output stream.
        if camera['enabled'] and self.get_publishers_info_by_topic(camera['output']):
            raise RuntimeError('相机录制话题已有发布者，请关闭另一套采集程序')
        with self.guard:
            self.folder = Path(folder)
            self.log_file = (self.folder / 'logs/rosout.jsonl').open(
                'a', encoding='utf-8', buffering=1)
            self.counts.clear()
            self.last_seen.clear()
            self.encode_errors = 0
            self.next_frame = 0
            if camera['enabled']:
                from cv_bridge import CvBridge
                self.bridge = CvBridge()
                self.camera_cfg = dict(camera)
                self.camera_pub = self.create_publisher(
                    CompressedImage, camera['output'], qos_profile_sensor_data)
                self.camera_sub = self.create_subscription(
                    Image, camera['input'], self.on_image, qos_profile_sensor_data)
        self.attach_watchers()

    def stop_camera(self):
        with self.guard:
            self.camera_cfg = None
            if self.camera_sub:
                self.destroy_subscription(self.camera_sub)
                self.camera_sub = None
            if self.camera_pub:
                self.destroy_publisher(self.camera_pub)
                self.camera_pub = None

    def end(self):
        self.stop_camera()
        with self.guard:
            if self.log_file:
                self.log_file.close()
                self.log_file = None
            self.folder = None

    def health(self):
        with self.guard:
            now = time.monotonic()
            return {'received_counts': dict(self.counts), 'last_received_age_sec': {
                key: round(now - value, 2) for key, value in self.last_seen.items()},
                'camera_encode_errors': self.encode_errors}

    def request(self, target, service, request, timeout=1):
        client = self.create_client(service, target)
        try:
            if not client.wait_for_service(timeout_sec=min(.4, timeout)):
                raise TimeoutError('service unavailable: ' + target)
            done = threading.Event()
            future = client.call_async(request)
            future.add_done_callback(lambda result: done.set())
            if not done.wait(timeout):
                future.cancel()
                raise TimeoutError('service timeout: ' + target)
            return future.result()
        finally:
            self.destroy_client(client)

    def snapshot(self, destination, targets):
        destination.mkdir(parents=True, exist_ok=True)
        result = {'captured_at': timestamp(), 'nodes': {}, 'map': None}
        graph = [{'name': name, 'types': types} for name, types in self.get_topic_names_and_types()]
        write_yaml(destination / 'topics.yaml', graph)
        publishers = {}
        for topic in graph:
            publishers[topic['name']] = [
                {'node': endpoint.node_name, 'namespace': endpoint.node_namespace,
                 'type': endpoint.topic_type,
                 'reliability': int(endpoint.qos_profile.reliability),
                 'durability': int(endpoint.qos_profile.durability)}
                for endpoint in self.get_publishers_info_by_topic(topic['name'])]
        write_json(destination / 'publishers.json', publishers)
        available = {('/' + ns.strip('/') + '/' + name).replace('//', '/')
                     for name, ns in self.get_node_names_and_namespaces()}
        all_params = {}
        for target in targets:
            if target not in available:
                result['nodes'][target] = {'error': 'node unavailable'}
                continue
            try:
                values = self.read_parameters(target)
                all_params[target] = values
                filename = target.strip('/').replace('/', '__') + '.yaml'
                write_yaml(destination / filename, {target: {'ros__parameters': values}})
                result['nodes'][target] = {'file': filename}
            except Exception as exc:
                result['nodes'][target] = {'error': str(exc)}
        description = all_params.get('/robot_state_publisher', {}).get('robot_description')
        if description:
            (destination / 'robot.urdf').write_text(description, encoding='utf-8')
            result['robot_model'] = {'file': 'robot.urdf',
                                     'resources': 'Mesh/texture resources are not bundled automatically'}
        map_path = all_params.get('/map_server', {}).get('yaml_filename')
        if map_path:
            try:
                result['map'] = copy_map(map_path, destination / 'map')
            except Exception as exc:
                result['map'] = {'error': str(exc), 'source': map_path}
        launches = []
        for path in Path('/proc').iterdir():
            if not path.name.isdigit():
                continue
            try:
                args = [x.decode() for x in (path / 'cmdline').read_bytes().split(b'\0') if x]
                if len(args) > 3 and args[1].endswith('/ros2') and args[2] == 'launch':
                    launches.append({'pid': int(path.name), 'args': args})
            except (OSError, UnicodeError):
                pass
        result['launches'] = launches
        # Source files supplement live parameters. Hashes still work without a git checkout.
        try:
            from ament_index_python.packages import get_package_share_directory
            import hashlib
            share = Path(get_package_share_directory('limo_bringup'))
            hashes = {}
            for folder in ['param', 'launch']:
                for source in (share / folder).glob('*'):
                    if source.is_file():
                        hashes[str(source.relative_to(share))] = hashlib.sha256(
                            source.read_bytes()).hexdigest()
            result['installed_bringup_sha256'] = hashes
            result['package_versions'] = {}
            for package in ['limo_recording', 'limo_base', 'limo_msgs', 'rclpy',
                            'rosbag2_transport', 'nav2_controller', 'nav2_msgs']:
                try:
                    package_share = Path(get_package_share_directory(package))
                    result['package_versions'][package] = ET.parse(
                        str(package_share / 'package.xml')).getroot().findtext('version')
                except Exception as exc:
                    result['package_versions'][package] = {'error': str(exc)}
            for parent in [share] + list(share.parents):
                if (parent / '.git').exists():
                    result['git_commit'] = subprocess.check_output(
                        ['git', '-C', str(parent), 'rev-parse', 'HEAD'],
                        stderr=subprocess.DEVNULL, timeout=2).decode().strip()
                    result['git_dirty'] = bool(subprocess.check_output(
                        ['git', '-C', str(parent), 'status', '--porcelain'],
                        stderr=subprocess.DEVNULL, timeout=2).strip())
                    break
        except Exception as exc:
            result['source_version_error'] = str(exc)
        write_yaml(destination / 'summary.yaml', result)
        return result

    def read_parameters(self, target):
        req = ListParameters.Request()
        req.depth = 0
        names = self.request(target + '/list_parameters', ListParameters, req).result.names
        req = GetParameters.Request()
        req.names = names
        response = self.request(target + '/get_parameters', GetParameters, req)
        return {name: Parameter.from_parameter_msg(type(
            'Entry', (), {'name': name, 'value': value})()).value
            for name, value in zip(names, response.values)}

    def discover_inputs(self):
        """Inspect costmap inputs before launching the explicit bag whitelist.

        Include configured observation topics even when no publisher is currently
        present, so a source that starts mid-recording can still be discovered.
        """
        result = {'sources': [], 'topics': [], 'warnings': []}
        for node in ['/local_costmap/local_costmap', '/global_costmap/global_costmap']:
            try:
                params = self.read_parameters(node)
                for layer in params.get('plugins', []):
                    if not params.get(layer + '.enabled', True):
                        continue
                    sources = params.get(layer + '.observation_sources', '')
                    if isinstance(sources, str):
                        sources = sources.split()
                    for source in sources:
                        prefix = layer + '.' + source + '.'
                        topic = params.get(prefix + 'topic', '')
                        if not topic:
                            result['warnings'].append(node + '/' + prefix + 'topic missing')
                            continue
                        if not topic.startswith('/'):
                            topic = node.rsplit('/', 1)[0] + '/' + topic
                        available = bool(self.get_publishers_info_by_topic(topic))
                        result['sources'].append({'node': node, 'layer': layer, 'source': source,
                                                  'topic': topic, 'has_publisher': available,
                                                  'data_type': params.get(prefix + 'data_type')})
                        result['topics'].append(topic)
                        if not available:
                            result['warnings'].append('Configured observation input has no publisher: ' + topic)
            except Exception as exc:
                result['warnings'].append(node + ': ' + str(exc))
        result['topics'] = sorted(set(result['topics']))
        return result

    def close(self):
        self.end()
        self.executor_.shutdown(timeout_sec=3)
        self.thread.join(timeout=3)
        self.destroy_node()


def preview_main():
    """Decode a recorded compressed stream for the stock RViz Image display."""
    import argparse
    from cv_bridge import CvBridge
    parser = argparse.ArgumentParser(description='将录制的压缩相机画面解码给 RViz')
    parser.add_argument('--input', default='/limo/recording/camera/compressed')
    parser.add_argument('--output', default='/limo/recording/camera/image_raw')
    args = parser.parse_args()
    rclpy.init()
    node = Node('limo_recording_camera_preview')
    publisher = node.create_publisher(Image, args.output, qos_profile_sensor_data)
    bridge = CvBridge()

    def decode(msg):
        try:
            image = bridge.compressed_imgmsg_to_cv2(msg, desired_encoding='bgr8')
            output = bridge.cv2_to_imgmsg(image, encoding='bgr8')
            output.header = msg.header
            publisher.publish(output)
        except Exception as exc:
            node.get_logger().error(str(exc))

    node.create_subscription(CompressedImage, args.input, decode, qos_profile_sensor_data)
    try:
        rclpy.spin(node)
    except KeyboardInterrupt:
        pass
    finally:
        node.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()
