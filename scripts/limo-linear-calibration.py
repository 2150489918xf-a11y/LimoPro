#!/usr/bin/env python3
"""Finite forward/reverse startup measurements. Default check never publishes.

ROS 2 Foxy, Python 3.8+. A finite --sweep starts only after terminal START.
Equal-time opposite legs reduce drift; they do not guarantee return to start.
Raw odometry speed is wheel-side evidence, not independently verified body speed.
"""

import argparse
import csv
import datetime
from decimal import Decimal
import hashlib
import json
import math
from pathlib import Path
import select
import signal
import statistics
import sys
import time
import uuid


def clean(value):
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, dict):
        return {k: clean(v) for k, v in value.items()}
    if isinstance(value, (tuple, list)):
        return [clean(v) for v in value]
    return value


def med(values):
    return statistics.median(values) if values else None


def wrap(angle):
    return math.atan2(math.sin(angle), math.cos(angle))


def local_position(pose, origin):
    dx, dy = pose['x']-origin['x'], pose['y']-origin['y']
    c, s = math.cos(origin['yaw']), math.sin(origin['yaw'])
    return dx*c+dy*s, -dx*s+dy*c


def rotate(q, v):
    norm = math.sqrt(sum(x*x for x in q))
    if not math.isfinite(norm) or norm < 1e-6:
        raise RuntimeError('无效的静态旋转')
    x, y, z, w = [a/norm for a in q]
    vx, vy, vz = v
    tx, ty, tz = 2*(y*vz-z*vy), 2*(z*vx-x*vz), 2*(x*vy-y*vx)
    return vx+w*tx+y*tz-z*ty, vy+w*ty+z*tx-x*tz, vz+w*tz+x*ty-y*tx


def make_plan(start, end, step, repeats, pulse_seconds):
    lo, hi, inc = [Decimal(str(x)) for x in (start, end, step)]
    if (not all(x.is_finite() for x in (lo, hi, inc)) or
            not Decimal('0.01') <= lo <= hi <= Decimal('0.10') or
            not Decimal('0.005') <= inc <= Decimal('0.09') or
            not 1 <= repeats <= 5 or not math.isfinite(pulse_seconds) or
            not 3.5 <= pulse_seconds <= 4.):
        raise ValueError('范围0.01～0.10 m/s，步长0.005～0.09，重复1～5次，定速3.5～4秒')
    count = (hi-lo)/inc
    if count != count.to_integral_value():
        raise ValueError('结束值必须按步长可到达')
    speeds = [float(lo+i*inc) for i in range(int(count)+1)]
    plan = []
    for repeat in range(1, repeats+1):
        ordered = speeds if repeat % 2 else list(reversed(speeds))
        for speed in ordered:
            pair = len(plan)//2+1
            for sign in (1, -1):
                plan.append({'trial': len(plan)+1, 'pair': pair, 'repeat': repeat,
                             'direction': 'forward' if sign > 0 else 'reverse',
                             'vx': sign*speed, 'pulse_seconds': pulse_seconds})
    return plan


def sector_covered(bearings, center, half_width=math.pi/6):
    values = sorted(wrap(x-center) for x in bearings if abs(wrap(x-center)) <= half_width)
    return bool(len(values) >= 8 and values[0] <= -half_width+.08 and
                values[-1] >= half_width-.08 and
                max(b-a for a,b in zip(values, values[1:])) <= .08)


def scan_geometry(ranges, angle_min, increment, rmin, rmax, transform):
    """Known obstacle points and geometric angular coverage in base coordinates."""
    q, tr = transform['q'], transform['translation']
    bearings, valid_bearings, points = [], [], []
    for i, value in enumerate(ranges):
        a = angle_min+i*increment
        ray = rotate(q, (math.cos(a), math.sin(a), 0.))
        if abs(ray[2]) > .15:
            continue
        bearing = math.atan2(ray[1], ray[0])
        bearings.append(bearing)
        if math.isfinite(value) and rmin <= value <= rmax:
            points.append((tr[0]+value*ray[0], tr[1]+value*ray[1]))
            valid_bearings.append(bearing)
    return {'front_covered': sector_covered(bearings, 0.),
            'rear_covered': sector_covered(bearings, math.pi),
            'front_finite_returns': sum(abs(wrap(x)) <= math.pi/6 for x in valid_bearings),
            'rear_finite_returns': sum(abs(wrap(x-math.pi)) <= math.pi/6 for x in valid_bearings),
            'points': points}


def obstacle_guard(scan, direction, speed, supervised_reverse):
    if not scan['front_covered'] or scan['front_finite_returns'] < 5:
        raise RuntimeError('前方扫描覆盖或有效返回不足')
    if direction < 0 and not supervised_reverse:
        if not scan['rear_covered'] or scan['rear_finite_returns'] < 5:
            raise RuntimeError('后方扫描不完整；本车须现场看护并显式启用 --supervised-reverse')
    # Padded body half-size: x=.16, y=.11; monitor observed close flanks too.
    clearance = .25+speed*.3+speed*speed/(2*.3)
    for x,y in scan['points']:
        dx, dy = max(abs(x)-.16, 0.), max(abs(y)-.11, 0.)
        if math.hypot(dx, dy) < .08:
            raise RuntimeError('已观测障碍距记录车体轮廓不足8厘米')
        if direction and abs(y) <= .20 and .16 <= direction*x <= .16+clearance:
            raise RuntimeError('行进方向的已观测障碍进入停车余量')


def feedback_guard(latest, now, ros_ns, base_frame, direction, supervised_reverse):
    for kind, age_limit, header_limit in [('odom',.4,.6), ('imu',.4,.6),
                                          ('status',1.5,2.), ('scan',.5,.7)]:
        row = latest.get(kind)
        if row is None or not 0 <= now-row['mono'] <= age_limit:
            raise RuntimeError(kind+' 反馈缺失或过期')
        age = (ros_ns-row['header_ns'])/1e9
        if row['header_ns'] <= 0 or not -.1 <= age <= header_limit:
            raise RuntimeError(kind+' header 时间不匹配或过期')
    status, odom, imu = latest['status'], latest['odom'], latest['imu']
    if (status['control_mode'] != 1 or status['motion_mode'] not in (0,2) or
            status['error_code'] != 0):
        raise RuntimeError('需要CAN模式1、差速0或麦轮2、底盘无错误码')
    if odom['child_frame'].strip('/') != base_frame:
        raise RuntimeError('原始里程计child_frame不匹配')
    if any(not math.isfinite(odom[k]) for k in ('x','y','yaw','vx','vy','wz')):
        raise RuntimeError('里程计存在无效数据')
    if imu.get('base_wz') is None or not math.isfinite(imu['base_wz']) or imu['gyro_unavailable']:
        raise RuntimeError('IMU角速度或到车体的静态旋转不可用')
    if abs(odom['vx']) > .15 or abs(odom['vy']) > .025:
        raise RuntimeError('非预期的平移速度超限')
    if abs(odom['wz']) > .15 or abs(imu['base_wz']) > .15:
        raise RuntimeError('直线测试出现过大转动')
    if direction and direction*odom['vx'] < -.015:
        raise RuntimeError('反馈移动方向与指令相反')
    if latest['scan'].get('geometry') is None:
        raise RuntimeError('缺少雷达到车体的直接静态旋转和平移')
    obstacle_guard(latest['scan']['geometry'], direction, abs(odom['vx']), supervised_reverse)


def limits_guard(pose, origin, batch_origin, path_length):
    if origin:
        if math.hypot(pose['x']-origin['x'], pose['y']-origin['y']) > .45 or path_length > .50:
            raise RuntimeError('单档位移超过45厘米或累计路程超过50厘米')
    if batch_origin:
        x,y = local_position(pose, batch_origin)
        if abs(x) > .65 or abs(y) > .08:
            raise RuntimeError('整轮测试活动边界超限')
        if abs(wrap(pose['yaw']-batch_origin['yaw'])) > .12:
            raise RuntimeError('整轮偏航超过0.12 rad')


def wheel_metrics(baseline, pulse, vx, start, end):
    if len(baseline) < 20 or len(pulse) < 40:
        return {'wheel_screen_pass': False, 'reason': 'insufficient_samples'}
    bias = med([r['vx'] for r in baseline])
    mad = med([abs(r['vx']-bias) for r in baseline])
    detection = max(.005, 4*1.4826*mad)
    direction = 1 if vx > 0 else -1
    pulse = [r for r in pulse if start <= r['mono'] < end]
    tail = [r for r in pulse if r['mono'] >= end-1.5]
    errors = [r['vx']-bias-vx for r in tail]
    if not errors:
        return {'wheel_screen_pass': False, 'reason': 'no_tail_samples'}
    tolerance = max(.005, .2*abs(vx))
    onset = None
    for i,row in enumerate(pulse):
        window = [r for r in pulse[i:] if r['mono']-row['mono'] <= .32]
        if len(window)<8 or window[-1]['mono']-window[0]['mono']<.25:
            continue
        if (max(b['mono']-a['mono'] for a,b in zip(window,window[1:])) <= .1 and
                sum(direction*(r['vx']-bias)>detection for r in window)/len(window) >= .8):
            onset = {'window_start_s':row['mono']-start,
                     'confirmed_s':window[-1]['mono']-start}
            break
    within = sum(abs(e)<=tolerance for e in errors)/len(errors)
    early = [r['vx']-bias for r in tail if r['mono']<end-.75]
    late = [r['vx']-bias for r in tail if r['mono']>=end-.75]
    drift = abs(med(late)-med(early)) if early and late else None
    coverage = (len(tail)>=40 and tail[-1]['mono']-tail[0]['mono']>=1.2 and
                max(b['mono']-a['mono'] for a,b in zip(tail,tail[1:]))<=.1)
    detected = sum(direction*(r['vx']-bias)>detection for r in tail)/len(tail)>=.8
    return {'baseline_vx_bias':bias, 'detection_threshold_m_s':detection,
            'wheel_response_detected':detected, 'onset':onset,
            'tail_vx_median_corrected':med([r['vx']-bias for r in tail]),
            'tail_signed_error_m_s':med(errors), 'tail_relative_bias':abs(med(errors))/abs(vx),
            'tail_rmse_m_s':math.sqrt(sum(e*e for e in errors)/len(errors)),
            'tail_std_m_s':statistics.pstdev([r['vx']-bias for r in tail]),
            'tail_in_band_fraction':within, 'tolerance_m_s':tolerance,
            'tail_half_drift_m_s':drift, 'tail_coverage_ok':coverage,
            'wheel_screen_pass':bool(coverage and detected and onset and onset['confirmed_s']<=1. and
                                     within>=.8 and abs(med(errors))<=tolerance and drift<=tolerance*.5),
            'independent_body_velocity_verified':False}


class LinearCalibration:
    def __init__(self, args, node, executor, rclpy, types):
        self.args, self.node, self.ex, self.rclpy, self.types = args, node, executor, rclpy, types
        self.root = args.output.expanduser().resolve()
        self.root.mkdir(parents=True, exist_ok=False)
        self.log = (self.root/'samples.jsonl').open('w', encoding='utf-8', buffering=65536)
        self.latest, self.transforms = {}, {}
        self.publisher = None
        self.interrupted = False
        self.phase, self.trial, self.command = 'observe', 0, 0.
        self.direction = 0
        self.active_mode = None
        self.origin, self.batch_origin = None, None
        self.path_length, self.previous_xy = 0., None
        self.rows, self.results = [], []
        self.pulse_start, self.pulse_end = None, None
        self.next_graph_check, self.others = 0., []
        self.last_pub = None
        self.active = False
        self.record('session', {'mode':'sweep' if args.sweep else 'check',
                               'script_sha256':hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                               'settings':{k:str(v) if isinstance(v,Path) else v for k,v in vars(args).items()}})
        from rclpy.qos import QoSProfile, ReliabilityPolicy, DurabilityPolicy
        sensor = QoSProfile(depth=100, reliability=ReliabilityPolicy.BEST_EFFORT)
        static = QoSProfile(depth=100, reliability=ReliabilityPolicy.RELIABLE,
                            durability=DurabilityPolicy.TRANSIENT_LOCAL)
        self.subs = [node.create_subscription(types['odom'],args.odom_topic,self.odom,sensor),
                     node.create_subscription(types['odom'],'/odom',self.filtered_odom,sensor),
                     node.create_subscription(types['imu'],'/imu',self.imu,sensor),
                     node.create_subscription(types['status'],'/limo_status',self.status,sensor),
                     node.create_subscription(types['scan'],'/scan',self.scan,sensor),
                     node.create_subscription(types['tf'],'/tf_static',self.tf,static),
                     node.create_subscription(types['twist'],args.cmd_topic,self.observed,sensor)]

    def record(self, kind, payload):
        row = {'kind':kind,'trial':self.trial,'phase':self.phase,'mono':time.monotonic(),
               'wall_ns':time.time_ns(),'ros_now_ns':self.node.get_clock().now().nanoseconds,
               'command_vx':self.command,**payload}
        self.log.write(json.dumps(clean(row),ensure_ascii=False,allow_nan=False)+'\n')
        if self.trial and self.phase not in ('idle','observe','arming'):
            self.rows.append(row)
        return row

    @staticmethod
    def stamp(msg):
        return msg.header.stamp.sec*1000000000+msg.header.stamp.nanosec

    def odom_values(self, msg):
        p,q,v = msg.pose.pose.position,msg.pose.pose.orientation,msg.twist.twist
        return {'header_ns':self.stamp(msg),'frame':msg.header.frame_id,'child_frame':msg.child_frame_id,
                'x':p.x,'y':p.y,'yaw':math.atan2(2*(q.w*q.z+q.x*q.y),1-2*(q.y*q.y+q.z*q.z)),
                'vx':v.linear.x,'vy':v.linear.y,'wz':v.angular.z}

    def odom(self, msg):
        row = self.record('odom',self.odom_values(msg))
        if self.origin and self.previous_xy:
            self.path_length += math.hypot(row['x']-self.previous_xy[0],row['y']-self.previous_xy[1])
        self.previous_xy = (row['x'],row['y'])
        self.latest['odom'] = row

    def filtered_odom(self,msg):
        self.record('filtered_odom',self.odom_values(msg))

    def imu(self,msg):
        v,a = msg.angular_velocity,msg.linear_acceleration
        frame = msg.header.frame_id.strip('/')
        transform = {'q':[0.,0.,0.,1.]} if frame==self.args.base_frame else self.transforms.get(frame)
        wz = rotate(transform['q'],(v.x,v.y,v.z))[2] if transform else None
        self.latest['imu'] = self.record('imu',{'header_ns':self.stamp(msg),'frame':frame,
            'gyro':[v.x,v.y,v.z],'accel':[a.x,a.y,a.z],'base_wz':wz,
            'gyro_unavailable':bool(msg.angular_velocity_covariance[0]==-1)})

    def status(self,msg):
        self.latest['status'] = self.record('status',{'header_ns':self.stamp(msg),
            'control_mode':msg.control_mode,'motion_mode':msg.motion_mode,'error_code':msg.error_code,
            'battery_voltage':msg.battery_voltage})

    def scan(self,msg):
        frame = msg.header.frame_id.strip('/')
        transform = self.transforms.get(frame)
        if frame==self.args.base_frame:
            transform = {'q':[0.,0.,0.,1.],'translation':[0.,0.,0.]}
        geometry = scan_geometry(msg.ranges,msg.angle_min,msg.angle_increment,msg.range_min,
                                 msg.range_max,transform) if transform else None
        row = self.record('scan',{'header_ns':self.stamp(msg),'frame':frame,
            'angle_min':msg.angle_min,'increment':msg.angle_increment,
            'range_min':msg.range_min,'range_max':msg.range_max,'ranges':list(msg.ranges)})
        self.latest['scan'] = {**row,'geometry':geometry}

    def tf(self,msg):
        for tf in msg.transforms:
            if tf.header.frame_id.strip('/')!=self.args.base_frame:
                continue
            tr,q = tf.transform.translation,tf.transform.rotation
            values = {'q':[q.x,q.y,q.z,q.w],'translation':[tr.x,tr.y,tr.z]}
            if all(math.isfinite(x) for x in values['q']+values['translation']):
                self.transforms[tf.child_frame_id.strip('/')] = values
                self.record('static_transform',{'parent':tf.header.frame_id,'child':tf.child_frame_id,**values})

    def observed(self,msg):
        self.record('observed_cmd',{'vx':msg.linear.x,'vy':msg.linear.y,'wz':msg.angular.z})

    def publishers(self, refresh=False):
        if refresh or time.monotonic()>=self.next_graph_check:
            self.next_graph_check = time.monotonic()+.2
            self.others = sorted(set(x.node_namespace.rstrip('/')+'/'+x.node_name
                for x in self.node.get_publishers_info_by_topic(self.args.cmd_topic)
                if not (x.node_name==self.node.get_name() and x.node_namespace==self.node.get_namespace())))
        return self.others

    def guard(self):
        if self.interrupted or not self.rclpy.ok(context=self.node.context):
            raise KeyboardInterrupt
        if self.publishers():
            raise RuntimeError('其他速度发布者：'+', '.join(self.others))
        feedback_guard(self.latest,time.monotonic(),self.node.get_clock().now().nanoseconds,
                       self.args.base_frame,self.direction,self.args.supervised_reverse)
        s = self.latest['status']
        if self.active_mode and (s['control_mode'],s['motion_mode'])!=self.active_mode:
            raise RuntimeError('测试中底盘模式发生变化')
        limits_guard(self.latest['odom'],self.origin,self.batch_origin,self.path_length)

    def input_stop(self):
        if select.select([sys.stdin],[],[],0)[0]:
            text = sys.stdin.readline()
            if not text or text.strip().lower() in ('q','quit','stop','exit'):
                self.interrupted = True

    def publish(self,vx):
        msg = self.types['twist']()
        msg.linear.x = vx
        self.publisher.publish(msg)
        self.command, self.last_pub = vx, time.monotonic()
        if vx and self.pulse_start is None:
            self.pulse_start = self.last_pub
        if not vx and self.pulse_start is not None and self.pulse_end is None:
            self.pulse_end = self.last_pub
        self.record('sent_cmd',{'vx':vx,'vy':0.,'wz':0.})

    def stop(self):
        if self.publisher is None:
            return
        self.phase = 'stopping'
        deadline, next_pub = time.monotonic()+.6, 0.
        while time.monotonic()<deadline and self.rclpy.ok(context=self.node.context):
            try:
                if time.monotonic()>=next_pub:
                    self.publish(0.)
                    next_pub = time.monotonic()+.05
                self.ex.spin_once(timeout_sec=.01)
            except Exception as exc:
                print('停车期间异常：'+str(exc),file=sys.stderr)
                # Prevent a failed log write from turning the zero burst into a busy loop.
                next_pub = time.monotonic()+.05
        self.command = 0.
        self.log.flush()

    def segment(self,name,seconds,vx=0.,enforce=True):
        self.phase = name
        self.record('phase',{'name':name,'seconds':seconds})
        start, next_pub = time.monotonic(), time.monotonic()
        while time.monotonic()-start<seconds:
            self.ex.spin_once(timeout_sec=.01)
            if self.active:
                self.input_stop()
            if self.interrupted:
                raise KeyboardInterrupt
            if enforce:
                self.guard()
            now = time.monotonic()
            if self.publisher is not None and now>=next_pub:
                if self.last_pub is not None and now-self.last_pub>.25 and vx:
                    raise RuntimeError('非零指令发送中断超过250ms')
                self.publish(vx)
                next_pub = now+.05
        self.log.flush()

    def stationary(self,phase):
        odom = [r for r in self.rows if r['kind']=='odom' and r['phase']==phase]
        imu = [r for r in self.rows if r['kind']=='imu' and r['phase']==phase and r.get('base_wz') is not None]
        if len(odom)<30 or len(imu)<50:
            raise RuntimeError('停稳检查采样不足')
        cutoff = max(odom[-1]['mono'],imu[-1]['mono'])-.8
        odom,imu = [r for r in odom if r['mono']>=cutoff],[r for r in imu if r['mono']>=cutoff]
        if (len(odom)<25 or len(imu)<45 or
                max(abs(r['vx']) for r in odom)>.012 or
                max(abs(r['vy']) for r in odom)>.01 or
                abs(med([r['base_wz'] for r in imu]))>.02):
            raise RuntimeError('尚未停稳，不进入下一段/不换向')

    def one_trial(self,item):
        self.direction = 1 if item['vx']>0 else -1
        self.guard()
        self.trial = item['trial']
        self.rows = []
        self.pulse_start, self.pulse_end = None, None
        self.origin = dict(self.latest['odom'])
        self.previous_xy = (self.origin['x'],self.origin['y'])
        self.path_length = 0.
        s = self.latest['status']
        self.active_mode = (s['control_mode'],s['motion_mode'])
        reason = None
        self.record('planned_trial',item)
        try:
            self.segment('baseline',3.)
            self.stationary('baseline')
            self.segment('pulse',self.args.pulse_seconds,item['vx'])
        except KeyboardInterrupt:
            reason = 'operator_interrupt'
        except Exception as exc:
            reason = str(exc)
        finally:
            self.stop()
        if not self.interrupted:
            try:
                self.direction = 0
                self.segment('settle',2.)
                self.stationary('settle')
            except KeyboardInterrupt:
                reason = reason or 'operator_interrupt'
            except Exception as exc:
                reason = reason or str(exc)
        b = [r for r in self.rows if r['kind']=='odom' and r['phase']=='baseline']
        p = [r for r in self.rows if r['kind']=='odom' and r['phase']=='pulse']
        metrics = wheel_metrics(b,p,item['vx'],self.pulse_start,self.pulse_end) if self.pulse_start is not None and self.pulse_end is not None else {'wheel_screen_pass':False,'reason':'no_pulse'}
        displacement = local_position(self.latest['odom'],self.origin)
        result = {**item,'outcome':'aborted' if reason else 'completed','reason':reason,
                  'pulse_start_monotonic_s':self.pulse_start,'pulse_end_monotonic_s':self.pulse_end,
                  'net_trial_x_m':displacement[0],'net_trial_y_m':displacement[1],
                  'path_length_m':self.path_length,'wheel_metrics':metrics,
                  'independent_body_velocity_verified':False}
        self.results.append(result)
        self.record('trial_result',result)
        self.save_results()
        self.origin, self.active_mode = None, None
        self.direction, self.phase = 0, 'idle'
        print(json.dumps(clean(result),ensure_ascii=False,indent=2),flush=True)
        return result

    def save_results(self):
        (self.root/'trials.json').write_text(json.dumps(clean(self.results),ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
        with (self.root/'trials.csv').open('w',encoding='utf-8-sig',newline='') as f:
            fields = ['trial','pair','repeat','direction','vx','outcome','reason','net_trial_x_m',
                      'net_trial_y_m','wheel_screen_pass','tail_vx_median_corrected','tail_signed_error_m_s',
                      'tail_rmse_m_s','tail_in_band_fraction','response_confirmed_s']
            w = csv.DictWriter(f,fieldnames=fields)
            w.writeheader()
            for r in self.results:
                m = r['wheel_metrics']
                w.writerow({**{k:r[k] for k in fields[:9]},
                            **{k:m.get(k) for k in fields[9:-1]},
                            'response_confirmed_s':(m.get('onset') or {}).get('confirmed_s')})
        self.log.flush()

    def check(self):
        self.segment('observe',4.,enforce=False)
        problems = []
        try:
            self.guard()
            if self.args.sweep:
                obstacle_guard(self.latest['scan']['geometry'],-1,0.,self.args.supervised_reverse)
        except RuntimeError as exc:
            problems.append(str(exc))
        scan = (self.latest.get('scan') or {}).get('geometry') or {}
        report = {'check_only':not self.args.sweep,'published_commands':False,
                  'other_cmd_publishers':self.publishers(refresh=True),'feedback_received':sorted(self.latest),
                  'front_sector_covered':scan.get('front_covered'),'rear_sector_covered':scan.get('rear_covered'),
                  'supervised_reverse':self.args.supervised_reverse,'problems':problems,'output':str(self.root)}
        self.record('preflight',report)
        self.log.flush()
        print(json.dumps(report,ensure_ascii=False,indent=2),flush=True)
        return not problems

    def sweep(self,plan):
        preparation = {'trials':plan,'estimated_seconds':5+len(plan)*(3+self.args.pulse_seconds+.6+2),
                       'equal_time_pairs_do_not_guarantee_position_return':True,
                       'limits':{'leg_displacement_m':.45,'leg_path_length_m':.50,'batch_x_m':.65,
                                 'batch_y_m':.08,'batch_yaw_rad':.12,'pair_residual_m':.08,
                                 'total_residual_after_pair_m':.12}}
        (self.root/'sweep_plan.json').write_text(json.dumps(preparation,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
        print('共%d档，约%.1f分钟。每档停稳再测，同档前进后退成对；不保证回原位。' % (len(plan),preparation['estimated_seconds']/60),flush=True)
        if self.args.supervised_reverse:
            print('现场看护后退已启用；扫描盲区内的障碍不会被自动检测。',flush=True)
        print('确认前后至少各1米空旷并现场可接管，输入 START 回车；q退出。',flush=True)
        self.phase = 'arming'
        while not self.interrupted:
            self.ex.spin_once(timeout_sec=.05)
            if not select.select([sys.stdin],[],[],0)[0]:
                continue
            text = sys.stdin.readline()
            if not text or text.strip().lower() in ('q','quit','exit'):
                return
            if text.strip()=='START':
                break
        if self.interrupted:
            return
        self.guard()
        self.batch_origin = dict(self.latest['odom'])
        self.publisher = self.node.create_publisher(self.types['twist'],self.args.cmd_topic,1)
        self.active = True
        reason = None
        pair_origin = None
        try:
            self.segment('countdown',5.)
            for item in plan:
                self.input_stop()
                self.guard()
                if item['direction']=='forward':
                    pair_origin = dict(self.latest['odom'])
                print('试验 %d/%d：%s %+.3f m/s' % (item['trial'],len(plan),item['direction'],item['vx']),flush=True)
                r = self.one_trial(item)
                if r['outcome']=='aborted':
                    reason = r['reason']
                    break
                if item['direction']=='reverse':
                    p = self.latest['odom']
                    pair_error = math.hypot(p['x']-pair_origin['x'],p['y']-pair_origin['y'])
                    total_error = math.hypot(p['x']-self.batch_origin['x'],p['y']-self.batch_origin['y'])
                    self.record('pair_result',{'pair':item['pair'],'pair_residual_m':pair_error,'total_residual_m':total_error})
                    if pair_error>.08 or total_error>.12:
                        raise RuntimeError('往返残余偏移超限，停车等待人工复位，不自动追赶原点')
        except KeyboardInterrupt:
            reason = 'operator_interrupt'
        except Exception as exc:
            reason = str(exc)
        finally:
            self.stop()
            self.active = False
            self.save_summary(plan,reason)
            print('已结束整轮：'+str(self.root),flush=True)

    def save_summary(self,plan,reason):
        complete = len(self.results)==len(plan) and reason is None and all(r['outcome']=='completed' for r in self.results)
        groups = []
        for direction in ('forward','reverse'):
            for speed in sorted({abs(p['vx']) for p in plan}):
                selected = [r for r in self.results if r['direction']==direction and abs(abs(r['vx'])-speed)<1e-8]
                expected = sum(p['direction']==direction and abs(abs(p['vx'])-speed)<1e-8 for p in plan)
                groups.append({'direction':direction,'speed_m_s':speed,'expected_trials':expected,
                    'completed_trials':len(selected),
                    'wheel_screen_pass_trials':sum(r['outcome']=='completed' and r['wheel_metrics'].get('wheel_screen_pass',False) for r in selected)})
        candidate = {}
        for direction in ('forward','reverse'):
            speeds = [g['speed_m_s'] for g in groups if g['direction']==direction and
                      g['expected_trials']>=3 and g['completed_trials']==g['expected_trials']==g['wheel_screen_pass_trials']]
            candidate[direction] = min(speeds) if speeds and complete else None
        result = {'plan_complete':complete,'stop_reason':reason,'groups':groups,
                  'preliminary_wheel_only_candidate_m_s':candidate,
                  'independent_body_velocity_verified':False,'nav2_parameters_modified':False,
                  'requires_external_distance_or_video_validation':True,
                  'no_automatic_return_to_exact_start':True}
        (self.root/'sweep_summary.json').write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
        with (self.root/'sweep_summary.csv').open('w',encoding='utf-8-sig',newline='') as f:
            w = csv.DictWriter(f,fieldnames=list(groups[0]));w.writeheader();w.writerows(groups)
        self.record('sweep_result',result)
        self.log.flush()


def arguments(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    mode = p.add_mutually_exclusive_group()
    mode.add_argument('--check',action='store_true')
    mode.add_argument('--plan',action='store_true',help='Offline preview; no ROS, files or motion')
    mode.add_argument('--sweep',action='store_true',help='Finite paired trials, terminal START required')
    p.add_argument('--start',type=float,default=.01)
    p.add_argument('--end',type=float,default=.10)
    p.add_argument('--step',type=float,default=.01)
    p.add_argument('--repeats',type=int,default=3)
    p.add_argument('--pulse-seconds',type=float,default=4.)
    p.add_argument('--supervised-reverse',action='store_true',help='Operator watches cleared rear blind area')
    p.add_argument('--output',type=Path,default=Path.home()/'limo_calibration'/
                   ('linear-'+datetime.datetime.now().strftime('%Y%m%d-%H%M%S')+'-'+uuid.uuid4().hex[:6]))
    p.add_argument('--cmd-topic',default='/cmd_vel')
    p.add_argument('--odom-topic',default='/odom/raw')
    p.add_argument('--base-frame',default='base_link')
    a = p.parse_args(argv)
    try:
        make_plan(a.start,a.end,a.step,a.repeats,a.pulse_seconds)
    except ValueError as exc:
        p.error(str(exc))
    if a.sweep and not sys.stdin.isatty():
        p.error('--sweep requires a live terminal; piped arming is disabled')
    return a


def main(argv=None):
    args = arguments(argv)
    plan = make_plan(args.start,args.end,args.step,args.repeats,args.pulse_seconds)
    if args.plan:
        print(json.dumps({'trials':plan,'count':len(plan),
                          'estimated_seconds':5+len(plan)*(3+args.pulse_seconds+.6+2),
                          'published_commands':False,'ros_node_created':False},ensure_ascii=False,indent=2))
        return 0
    import rclpy
    from rclpy.context import Context
    from rclpy.executors import SingleThreadedExecutor
    from geometry_msgs.msg import Twist
    from nav_msgs.msg import Odometry
    from sensor_msgs.msg import Imu, LaserScan
    from tf2_msgs.msg import TFMessage
    from limo_msgs.msg import LimoStatus
    ctx = Context();rclpy.init(context=ctx)
    node = rclpy.create_node('limo_linear_calibration_'+uuid.uuid4().hex[:8],context=ctx)
    ex = SingleThreadedExecutor(context=ctx);ex.add_node(node)
    session, handlers = None, {}
    try:
        session = LinearCalibration(args,node,ex,rclpy,{'twist':Twist,'odom':Odometry,
            'imu':Imu,'scan':LaserScan,'tf':TFMessage,'status':LimoStatus})
        def interrupt(signum,frame):session.interrupted=True
        for sig in (signal.SIGINT,signal.SIGTERM,signal.SIGHUP):
            handlers[sig]=signal.signal(sig,interrupt)
        ready = session.check()
        if args.sweep:
            if not ready:
                print('预检查失败；未创建速度发布者。')
                return 1
            session.sweep(plan)
        return 0
    except KeyboardInterrupt:
        return 130
    finally:
        if session:
            try:session.stop()
            finally:session.log.close()
        ex.remove_node(node);ex.shutdown();node.destroy_node()
        if ctx.ok():rclpy.shutdown(context=ctx)
        for sig,handler in handlers.items():signal.signal(sig,handler)


if __name__=='__main__':
    sys.exit(main())
