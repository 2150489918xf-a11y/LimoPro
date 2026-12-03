#!/usr/bin/env python3
"""Finite forward arc trials, with manual reset and a fresh Enter per trial.

Default --check never publishes. --plan is offline. --run requires a live
terminal, START for trial 1, and Enter after every manual reset. No auto return.
"""
import argparse
import csv
import datetime
import hashlib
import json
import math
import os
from pathlib import Path
import select
import signal
import statistics
import sys
import time
import uuid

ENGINE_SHA256 = '885302d586523aec761649c82f2d86af4e739d76815be4174016d60d952d85d8'
ENGINE_PATH = Path(__file__).resolve().with_name('limo-linear-calibration.py')


def load_engine():
    code = ENGINE_PATH.read_bytes()
    if hashlib.sha256(code).hexdigest() != ENGINE_SHA256:
        raise RuntimeError('配套平移采集器版本不匹配；请部署经过验证的配套文件')
    namespace = {'__name__': 'arc_sensor_engine', '__file__': str(ENGINE_PATH), '__package__': None}
    exec(compile(code, str(ENGINE_PATH), 'exec'), namespace)
    return namespace


ENGINE = load_engine()
Base = ENGINE['LinearCalibration']
clean = ENGINE['clean']
wrap = ENGINE['wrap']
local_position = ENGINE['local_position']
wheel_metrics = ENGINE['wheel_metrics']


def make_plan(repeats=3):
    if repeats not in (1, 2, 3):
        raise ValueError('重复次数只允许1、2、3；默认3次共18档')
    plan = []
    for repeat in range(1, repeats + 1):
        speeds = (.02, .03, .05) if repeat % 2 else (.05, .03, .02)
        for speed in speeds:
            for sign in (1, -1):
                plan.append({'trial': len(plan) + 1, 'repeat': repeat,
                             'direction': 'left' if sign > 0 else 'right',
                             'vx': speed, 'wz': sign * .10, 'pulse_seconds': 4.})
    return plan


def obstacle_guard(scan, vx, wz):
    ENGINE['obstacle_guard'](scan, 1, abs(vx), False)
    # Check the observed footprint sweep for 1s under nominal/current motion.
    # This is a bounded sensor guard, not a complete planner or rear perception.
    for i in range(11):
        t = i * .1
        theta = wz * t
        x = vx * t if abs(wz) < 1e-8 else vx * math.sin(theta) / wz
        y = 0. if abs(wz) < 1e-8 else vx * (1 - math.cos(theta)) / wz
        c, s = math.cos(theta), math.sin(theta)
        for px, py in scan['points']:
            dx, dy = px - x, py - y
            bx, by = dx * c + dy * s, -dx * s + dy * c
            distance = math.hypot(max(abs(bx) - .16, 0.), max(abs(by) - .11, 0.))
            if distance < .12:
                raise RuntimeError('已观测障碍进入前进转弯轮廓余量')


def feedback_guard(latest, now, ros_ns, base_frame):
    for kind, limit, header_limit in (('odom', .4, .6), ('imu', .4, .6),
                                      ('status', 1.5, 2.), ('scan', .5, .7)):
        row = latest.get(kind)
        if row is None or not 0 <= now - row['mono'] <= limit:
            raise RuntimeError(kind + ' 反馈缺失或过期')
        age = (ros_ns - row['header_ns']) / 1e9
        if row['header_ns'] <= 0 or not -.1 <= age <= header_limit:
            raise RuntimeError(kind + ' header 时间不匹配或过期')
    odom, imu, status = latest['odom'], latest['imu'], latest['status']
    if status['control_mode'] != 1 or status['motion_mode'] not in (0, 2) or status['error_code'] != 0:
        raise RuntimeError('需要CAN模式1、差速0或麦轮2、底盘无错误码')
    if odom['child_frame'].strip('/') != base_frame:
        raise RuntimeError('原始里程计child_frame不匹配')
    if any(not math.isfinite(odom[k]) for k in ('x', 'y', 'yaw', 'vx', 'vy', 'wz')):
        raise RuntimeError('里程计存在无效数据')
    if imu.get('base_wz') is None or not math.isfinite(imu['base_wz']) or imu['gyro_unavailable']:
        raise RuntimeError('IMU角速度或静态旋转不可用')
    if abs(odom['vx']) > .12 or abs(odom['vy']) > .03 or odom['vx'] < -.015:
        raise RuntimeError('出现超限或非预期平移')
    if abs(odom['wz']) > .30 or abs(imu['base_wz']) > .30:
        raise RuntimeError('低速转弯实测角速度超过0.30 rad/s')
    if latest['scan'].get('geometry') is None:
        raise RuntimeError('缺少雷达到车体的静态变换')


def rotation_metrics(baseline, pulse, command, start, end):
    baseline = [r for r in baseline if r.get('base_wz') is not None]
    pulse = [r for r in pulse if r.get('base_wz') is not None and start <= r['mono'] < end]
    if len(baseline) < 50 or len(pulse) < 100:
        return {'screen_pass': False, 'reason': 'insufficient_imu_samples'}
    bias = statistics.median(r['base_wz'] for r in baseline)
    mad = statistics.median(abs(r['base_wz'] - bias) for r in baseline)
    detection = max(.01, 4 * 1.4826 * mad)
    sign = 1 if command > 0 else -1
    tolerance = max(.01, .2 * abs(command))
    onset = None
    for i, row in enumerate(pulse):
        window = [r for r in pulse[i:] if r['mono'] - row['mono'] <= .52]
        if len(window) < 25 or window[-1]['mono'] - row['mono'] < .5:
            continue
        if (max(b['mono'] - a['mono'] for a, b in zip(window, window[1:])) <= .1 and
                sum(sign * (r['base_wz'] - bias) > detection for r in window) / len(window) >= .8):
            onset = {'window_start_s': row['mono'] - start, 'confirmed_s': window[-1]['mono'] - start}
            break
    tail = [r for r in pulse if r['mono'] >= end - 1.5]
    if not tail:
        return {'screen_pass': False, 'reason': 'no_tail_samples'}
    errors = [r['base_wz'] - bias - command for r in tail]
    early = [r['base_wz'] - bias for r in tail if r['mono'] < end - .75]
    late = [r['base_wz'] - bias for r in tail if r['mono'] >= end - .75]
    drift = abs(statistics.median(early) - statistics.median(late)) if early and late else None
    fraction = sum(abs(e) <= tolerance for e in errors) / len(errors)
    coverage = (len(tail) >= 80 and tail[-1]['mono'] - tail[0]['mono'] >= 1.2 and
                max(b['mono'] - a['mono'] for a, b in zip(tail, tail[1:])) <= .1)
    detected = sum(sign * (r['base_wz'] - bias) > detection for r in tail) / len(tail) >= .8
    return {'screen_pass': bool(coverage and detected and onset and onset['confirmed_s'] <= 1. and
                               fraction >= .8 and abs(statistics.median(errors)) <= tolerance and
                               drift is not None and drift <= tolerance * .5),
            'baseline_bias_rad_s': bias, 'detection_threshold_rad_s': detection,
            'response_detected': detected, 'onset': onset, 'tail_coverage_ok': coverage,
            'tail_median_rad_s': statistics.median(r['base_wz'] - bias for r in tail),
            'tail_signed_error_rad_s': statistics.median(errors), 'tolerance_rad_s': tolerance,
            'tail_in_band_fraction': fraction, 'tail_half_drift_rad_s': drift,
            'tail_rmse_rad_s': math.sqrt(sum(e * e for e in errors) / len(errors))}


class ArcCalibration(Base):
    def __init__(self, *args, **kwargs):
        self.command_wz, self.target_wz = 0., 0.
        self.imu_integral, self.previous_imu = 0., None
        self.last_obstacle_state = None
        super().__init__(*args, **kwargs)
        recorded = self.root / 'recorded-scripts'
        recorded.mkdir()
        for source in (Path(__file__).resolve(), ENGINE_PATH):
            (recorded / source.name).write_bytes(source.read_bytes())

    def record(self, kind, payload):
        if kind == 'session':
            payload = {**payload, 'script_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                       'sensor_engine_sha256': ENGINE_SHA256, 'manual_reset_each_trial': True}
        return super().record(kind, {'command_wz': self.command_wz, **payload})

    def imu(self, msg):
        super().imu(msg)
        row = self.latest['imu']
        if self.origin and row.get('base_wz') is not None:
            if self.previous_imu is not None:
                dt = row['mono'] - self.previous_imu['mono']
                if 0 < dt < .4:
                    self.imu_integral += .5 * (row['base_wz'] + self.previous_imu['base_wz']) * dt
            self.previous_imu = row

    def publish(self, vx):
        wz = self.target_wz if vx and self.phase == 'pulse' else 0.
        msg = self.types['twist']()
        msg.linear.x, msg.angular.z = vx, wz
        self.publisher.publish(msg)
        self.command, self.command_wz, self.last_pub = vx, wz, time.monotonic()
        if vx and self.pulse_start is None:
            self.pulse_start = self.last_pub
        if not vx and self.pulse_start is not None and self.pulse_end is None:
            self.pulse_end = self.last_pub
        self.record('sent_cmd', {'vx': vx, 'vy': 0., 'wz': wz})

    @staticmethod
    def poll_input():
        if not select.select([sys.stdin], [], [], 0)[0]:
            return None
        # Read canonical terminal lines without TextIO's hidden read-ahead buffer.
        return os.read(sys.stdin.fileno(), 4096).decode('utf-8', 'replace')

    @staticmethod
    def discard_input():
        import termios
        termios.tcflush(sys.stdin.fileno(), termios.TCIFLUSH)

    def input_stop(self):
        text = self.poll_input()
        if text is not None and (not text or text.strip().lower() in ('q', 'quit', 'stop', 'exit')):
            self.interrupted = True

    def guard(self):
        if self.interrupted or not self.rclpy.ok(context=self.node.context):
            raise KeyboardInterrupt
        if self.publishers():
            raise RuntimeError('其他速度发布者：' + ', '.join(self.others))
        feedback_guard(self.latest, time.monotonic(), self.node.get_clock().now().nanoseconds, self.args.base_frame)
        status, odom = self.latest['status'], self.latest['odom']
        if self.active_mode and (status['control_mode'], status['motion_mode']) != self.active_mode:
            raise RuntimeError('本档底盘模式发生变化')
        scan = self.latest['scan']['geometry']
        obstacle_state = (self.latest['scan']['mono'], self.command, self.command_wz,
                          self.target_wz, self.origin is not None)
        # Reuse results for the same scan/command. Recomputing the identical
        # sweep for every IMU/odom callback can delay processing fresh feedback.
        if obstacle_state != getattr(self, 'last_obstacle_state', None):
            obstacle_guard(scan, max(abs(self.command), abs(odom['vx'])), self.command_wz)
            if self.target_wz and self.origin:
                obstacle_guard(scan, .05, self.target_wz)
            self.last_obstacle_state = obstacle_state
        if self.origin:
            if math.hypot(odom['x'] - self.origin['x'], odom['y'] - self.origin['y']) > .30 or self.path_length > .35:
                raise RuntimeError('本档位移超过0.30m或轮侧路程超过0.35m')
            if abs(wrap(odom['yaw'] - self.origin['yaw'])) > .60 or abs(self.imu_integral) > .60:
                raise RuntimeError('本档里程计或IMU累计转角超过0.60rad')

    def stationary(self, phase):
        super().stationary(phase)
        imu = [r for r in self.rows if r['kind'] == 'imu' and r['phase'] == phase and r.get('base_wz') is not None]
        odom = [r for r in self.rows if r['kind'] == 'odom' and r['phase'] == phase]
        cutoff = max(imu[-1]['mono'], odom[-1]['mono']) - .8
        imu, odom = [r for r in imu if r['mono'] >= cutoff], [r for r in odom if r['mono'] >= cutoff]
        if (max(abs(r['vx']) for r in odom) > .005 or max(abs(r['wz']) for r in odom) > .02 or
                sum(abs(r['base_wz']) <= .02 for r in imu) / len(imu) < .9):
            raise RuntimeError('平移或转向尚未停稳，停止本次采集')

    def release_control(self):
        if self.publisher is not None:
            self.node.destroy_publisher(self.publisher)
            self.publisher = None
        self.command, self.command_wz, self.target_wz = 0., 0., 0.
        self.origin, self.active_mode, self.previous_imu = None, None, None
        self.active = False

    def check(self):
        self.segment('observe', 4., enforce=False)
        problems = []
        try:
            self.guard()
        except RuntimeError as error:
            problems.append(str(error))
        geometry = (self.latest.get('scan') or {}).get('geometry') or {}
        report = {'check_only': not self.args.run, 'published_commands': False,
                  'other_cmd_publishers': self.publishers(refresh=True), 'feedback_received': sorted(self.latest),
                  'front_sector_covered': geometry.get('front_covered'),
                  'rear_sector_covered': geometry.get('rear_covered'), 'problems': problems,
                  'manual_reset_each_trial': True, 'output': str(self.root)}
        self.record('preflight', report)
        self.log.flush()
        print(json.dumps(report, ensure_ascii=False, indent=2), flush=True)
        return not problems

    def wait_for_operator(self, item, first=False):
        assert self.publisher is None and self.origin is None
        self.trial, self.phase = 0, 'manual_reset'
        self.rows = []
        self.record('reset_wait', {'next_trial': item['trial'], 'next_command': item,
                                   'speed_publisher_present': False, 'requires': 'START' if first else 'fresh_enter'})
        self.log.flush()
        self.discard_input()
        prompt = ('首次启动请输入 START 回车' if first else '请手动复位位置和朝向，恢复CAN模式并松开遥控；按回车继续')
        print('\n下一档 %d：vx=%.3f m/s，wz=%+.2f rad/s。%s；q退出。' %
              (item['trial'], item['vx'], item['wz'], prompt), flush=True)
        while self.rclpy.ok(context=self.node.context) and not self.interrupted:
            self.ex.spin_once(timeout_sec=.05)
            text = self.poll_input()
            if text is None:
                continue
            if not text or text.strip().lower() in ('q', 'quit', 'stop', 'exit'):
                self.interrupted = True
                return False
            accepted = text.strip() == 'START' if first else text in ('\n', '\r\n')
            if not accepted:
                print('请输入 START。' if first else '只接受一次新的回车，或q退出。', flush=True)
                continue
            # A reset may change mode or leave another cmd publisher alive. Do not arm yet.
            try:
                self.publishers(refresh=True)
                self.guard()
            except RuntimeError as error:
                self.record('reset_rejected', {'next_trial': item['trial'], 'reason': str(error)})
                print('仍在等待，尚未创建速度发布者：' + str(error), flush=True)
                self.discard_input()
                continue
            self.discard_input()
            self.record('reset_ack', {'next_trial': item['trial'], 'operator_confirmed': True})
            return True
        return False

    def one_arc(self, item):
        self.trial, self.phase, self.rows = item['trial'], 'baseline', []
        self.pulse_start, self.pulse_end = None, None
        self.target_wz = item['wz']
        self.imu_integral, self.previous_imu, self.path_length = 0., None, 0.
        self.active = True
        reason = None
        pose = None
        self.record('planned_trial', item)
        try:
            # Observe baseline before creating any publisher: manual movement must finish.
            self.segment('baseline', 3.)
            self.stationary('baseline')
            self.guard()
            self.origin = dict(self.latest['odom'])
            self.previous_xy = (self.origin['x'], self.origin['y'])
            status = self.latest['status']
            self.active_mode = (status['control_mode'], status['motion_mode'])
            self.publisher = self.node.create_publisher(self.types['twist'], self.args.cmd_topic, 1)
            self.segment('countdown', 3.)
            self.segment('pulse', 4., item['vx'])
        except KeyboardInterrupt:
            reason = 'operator_interrupt'
        except Exception as error:
            reason = str(error)
        finally:
            self.stop()
        if self.publisher is not None and not self.interrupted:
            try:
                self.segment('settle', 2.)
                self.stationary('settle')
            except KeyboardInterrupt:
                reason = reason or 'operator_interrupt'
            except Exception as error:
                reason = reason or str(error)
        if self.origin:
            pose = local_position(self.latest['odom'], self.origin)
        baseline = [r for r in self.rows if r['phase'] == 'baseline']
        pulse = [r for r in self.rows if r['phase'] == 'pulse']
        if self.pulse_start is not None and self.pulse_end is not None:
            linear = wheel_metrics([r for r in baseline if r['kind'] == 'odom'],
                                   [r for r in pulse if r['kind'] == 'odom'], item['vx'], self.pulse_start, self.pulse_end)
            angular = rotation_metrics([r for r in baseline if r['kind'] == 'imu'],
                                       [r for r in pulse if r['kind'] == 'imu'], item['wz'], self.pulse_start, self.pulse_end)
        else:
            linear, angular = {'wheel_screen_pass': False}, {'screen_pass': False}
        result = {**item, 'outcome': 'aborted' if reason else 'completed', 'reason': reason,
                  'pulse_start_monotonic_s': self.pulse_start, 'pulse_end_monotonic_s': self.pulse_end,
                  'linear_metrics': linear, 'imu_rotation_metrics': angular,
                  'joint_screen_pass': bool(not reason and linear.get('wheel_screen_pass') and angular.get('screen_pass')),
                  'net_trial_x_odom_m': pose[0] if pose else None, 'net_trial_y_odom_m': pose[1] if pose else None,
                  'trial_odom_path_m': self.path_length, 'trial_imu_integral_rad': self.imu_integral,
                  'independent_body_velocity_verified': False}
        # Send zero once more before handing control back. Never send zeros during manual reset.
        self.stop()
        self.release_control()
        self.results.append(result)
        self.record('trial_result', result)
        self.save_results()
        print(json.dumps(clean(result), ensure_ascii=False, indent=2), flush=True)
        return result

    def save_results(self):
        (self.root / 'trials.json').write_text(json.dumps(clean(self.results), ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        fields = ['trial', 'repeat', 'direction', 'vx', 'wz', 'outcome', 'reason', 'joint_screen_pass',
                  'linear_tail_median_m_s', 'imu_tail_median_rad_s', 'trial_odom_path_m', 'trial_imu_integral_rad']
        with (self.root / 'trials.csv').open('w', encoding='utf-8-sig', newline='') as stream:
            writer = csv.DictWriter(stream, fieldnames=fields)
            writer.writeheader()
            for row in self.results:
                writer.writerow({**{key: row.get(key) for key in fields},
                    'linear_tail_median_m_s': row['linear_metrics'].get('tail_vx_median_corrected'),
                    'imu_tail_median_rad_s': row['imu_rotation_metrics'].get('tail_median_rad_s')})
        self.log.flush()

    def save_summary(self, plan, reason):
        groups = []
        for vx in (.02, .03, .05):
            for direction in ('left', 'right'):
                expected = [p for p in plan if p['vx'] == vx and p['direction'] == direction]
                selected = [r for r in self.results if r['vx'] == vx and r['direction'] == direction]
                groups.append({'vx_m_s': vx, 'direction': direction, 'wz_rad_s': .1 if direction == 'left' else -.1,
                    'expected_trials': len(expected), 'recorded_trials': len(selected),
                    'completed_trials': sum(r['outcome'] == 'completed' for r in selected),
                    'joint_screen_pass_trials': sum(r['joint_screen_pass'] for r in selected)})
        complete = not reason and len(self.results) == len(plan) and all(r['outcome'] == 'completed' for r in self.results)
        summary = {'plan_complete': bool(complete), 'stop_reason': reason, 'groups': groups,
                   'manual_reset_each_trial': True, 'nav2_parameters_modified': False,
                   'independent_body_velocity_verified': False, 'screen_is_preliminary': True}
        (self.root / 'sweep_summary.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        with (self.root / 'sweep_summary.csv').open('w', encoding='utf-8-sig', newline='') as stream:
            writer = csv.DictWriter(stream, fieldnames=list(groups[0]))
            writer.writeheader(); writer.writerows(groups)
        self.record('sweep_result', summary)
        self.log.flush()
        return complete

    def run_plan(self, plan):
        (self.root / 'sweep_plan.json').write_text(json.dumps({'trials': plan, 'reset_each_trial': True,
            'pulse_seconds': 4., 'baseline_seconds': 3., 'countdown_seconds': 3.,
            'limits': {'max_displacement_m': .30, 'max_odom_path_m': .35, 'max_yaw_rad': .60},
            'automatic_return': False}, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        reason = None
        try:
            for item in plan:
                if not self.wait_for_operator(item, first=item['trial'] == 1):
                    reason = 'operator_exit_during_manual_reset'
                    break
                result = self.one_arc(item)
                # Persist a partial summary before entering an indefinite operator wait.
                self.save_summary(plan, 'awaiting_manual_reset' if item != plan[-1] else None)
                if result['outcome'] != 'completed':
                    reason = result['reason']
                    break
        except KeyboardInterrupt:
            reason = 'operator_interrupt'
        except Exception as error:
            reason = str(error)
        finally:
            self.stop()
            self.release_control()
            complete = self.save_summary(plan, reason)
            print('采集结束：%s，已记录%d/%d档。%s' % (str(self.root), len(self.results), len(plan),
                  '计划完整。' if complete else '未完成，已保留部分数据。'), flush=True)
        return 0 if complete else 1


def arguments(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--plan', action='store_true')
    mode.add_argument('--check', action='store_true')
    mode.add_argument('--run', action='store_true')
    parser.add_argument('--repeats', type=int, choices=(1, 2, 3), default=3)
    parser.add_argument('--output', type=Path, default=Path.home() / 'limo_calibration' /
                        ('arc-' + datetime.datetime.now().strftime('%Y%m%d-%H%M%S') + '-' + uuid.uuid4().hex[:6]))
    parser.add_argument('--cmd-topic', default='/cmd_vel')
    parser.add_argument('--odom-topic', default='/odom/raw')
    parser.add_argument('--base-frame', default='base_link')
    args = parser.parse_args(argv)
    args.sweep, args.supervised_reverse, args.pulse_seconds = args.run, False, 4.
    if args.run and (os.name != 'posix' or not sys.stdin.isatty()):
        parser.error('--run需要Linux交互终端，禁止管道启动')
    return args


def main(argv=None):
    args = arguments(argv)
    plan = make_plan(args.repeats)
    if args.plan:
        print(json.dumps({'trials': plan, 'count': len(plan), 'manual_reset_each_trial': True,
            'published_commands': False, 'ros_node_created': False,
            'estimated_sampling_seconds_excluding_manual_wait': len(plan) * (3 + 3 + 4 + 1.2 + 2)}, ensure_ascii=False, indent=2))
        return 0
    import rclpy
    from rclpy.context import Context
    from rclpy.executors import SingleThreadedExecutor
    from geometry_msgs.msg import Twist
    from nav_msgs.msg import Odometry
    from sensor_msgs.msg import Imu, LaserScan
    from tf2_msgs.msg import TFMessage
    from limo_msgs.msg import LimoStatus
    ctx = Context(); rclpy.init(context=ctx)
    node = rclpy.create_node('limo_arc_calibration_' + uuid.uuid4().hex[:8], context=ctx)
    executor = SingleThreadedExecutor(context=ctx); executor.add_node(node)
    session, handlers = None, {}
    try:
        session = ArcCalibration(args, node, executor, rclpy, {'twist': Twist, 'odom': Odometry,
            'imu': Imu, 'scan': LaserScan, 'tf': TFMessage, 'status': LimoStatus})
        def interrupt(signum, frame): session.interrupted = True
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            handlers[sig] = signal.signal(sig, interrupt)
        ready = session.check()
        if not ready:
            return 1
        return session.run_plan(plan) if args.run else 0
    except KeyboardInterrupt:
        return 130
    finally:
        if session:
            try:
                session.stop()
            finally:
                session.release_control(); session.log.close()
        executor.remove_node(node); executor.shutdown(); node.destroy_node()
        if ctx.ok(): rclpy.shutdown(context=ctx)
        for sig, handler in handlers.items(): signal.signal(sig, handler)


if __name__ == '__main__':
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8'); sys.stderr.reconfigure(encoding='utf-8')
    sys.exit(main())
