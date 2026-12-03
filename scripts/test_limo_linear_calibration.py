"""Offline tests of paired motion limits and wheel-only calibration semantics."""
import importlib.util
import io
import json
import math
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

spec=importlib.util.spec_from_file_location('linear_calibration',Path(__file__).with_name('limo-linear-calibration.py'))
cal=importlib.util.module_from_spec(spec);spec.loader.exec_module(cal)


def scan(front=True,rear=True):
    return {'front_covered':front,'rear_covered':rear,'front_finite_returns':20,
            'rear_finite_returns':20 if rear else 0,'points':[(3.,0.),(-3.,0.)]}


def feedback():
    common={'mono':10.,'header_ns':10000000000}
    return {'odom':{**common,'child_frame':'base_link','x':0.,'y':0.,'yaw':0.,'vx':0.,'vy':0.,'wz':0.},
            'imu':{**common,'base_wz':0.,'gyro_unavailable':False},
            'scan':{**common,'geometry':scan()},
            'status':{**common,'control_mode':1,'motion_mode':0,'error_code':0}}


class LinearTests(unittest.TestCase):
    def test_default_plan_is_60_equal_time_opposite_legs(self):
        plan=cal.make_plan(.01,.10,.01,3,4.)
        self.assertEqual(len(plan),60)
        for a,b in zip(plan[::2],plan[1::2]):
            self.assertGreater(a['vx'],0);self.assertEqual(a['vx'],-b['vx'])
            self.assertEqual(a['pulse_seconds'],b['pulse_seconds'])
            self.assertEqual(a['pair'],b['pair'])
        for speed in [.01,.02,.03,.04,.05,.06,.07,.08,.09,.10]:
            for sign in (1,-1):
                self.assertEqual(sum(abs(r['vx']-sign*speed)<1e-9 for r in plan),3)

    def test_invalid_or_unbounded_plans_are_rejected(self):
        for values in [(.0,.1,.01,3,4.),(.01,.11,.01,3,4.),(.01,.1,.02,3,4.),
                       (.01,.1,.01,6,4.),(.01,.1,.01,3,8.),(math.nan,.1,.01,3,4.)]:
            with self.subTest(values=values),self.assertRaises(ValueError):cal.make_plan(*values)

    def test_plan_mode_needs_no_ros_or_motion_and_sweep_cannot_read_pipes(self):
        with patch('sys.stdout',io.StringIO()) as output:
            self.assertEqual(cal.main(['--plan']),0)
        result=json.loads(output.getvalue())
        self.assertEqual(result['count'],60)
        self.assertFalse(result['published_commands']);self.assertFalse(result['ros_node_created'])
        with patch.object(cal.sys.stdin,'isatty',return_value=False),patch('sys.stderr',io.StringIO()),self.assertRaises(SystemExit):
            cal.arguments(['--sweep','--supervised-reverse'])

    def test_220_degree_scan_has_rear_blind_area(self):
        geometry=cal.scan_geometry([3.]*247,-math.radians(110),math.radians(220)/246,.03,64.,
                                  {'q':[0.,0.,0.,1.],'translation':[.18,0.,0.]})
        self.assertTrue(geometry['front_covered']);self.assertFalse(geometry['rear_covered'])
        cal.obstacle_guard(geometry,1,.05,False)
        with self.assertRaises(RuntimeError):cal.obstacle_guard(geometry,-1,.05,False)
        cal.obstacle_guard(geometry,-1,.05,True)

    def test_reverse_acknowledgement_never_disables_known_obstacle_checks(self):
        geometry=scan(rear=False);geometry['points']=[(-.3,0.)]
        with self.assertRaises(RuntimeError):cal.obstacle_guard(geometry,-1,.05,True)
        geometry['points']=[(0.,.15)]
        with self.assertRaises(RuntimeError):cal.obstacle_guard(geometry,1,.05,True)
        with self.assertRaises(RuntimeError):cal.obstacle_guard(scan(front=False),1,.05,True)

    def test_feedback_freshness_mode_wrong_direction_and_faults(self):
        cal.feedback_guard(feedback(),10.1,10100000000,'base_link',1,False)
        cases=[('odom','mono',9.),('imu','header_ns',8000000000),('scan','mono',8.),
               ('status','motion_mode',1),('status','error_code',1),('status','control_mode',3),
               ('odom','vx',-.03),('odom','vy',.1),('imu','base_wz',None),('odom','yaw',math.nan)]
        for kind,key,value in cases:
            f=feedback();f[kind][key]=value
            with self.subTest(kind=kind,key=key),self.assertRaises(RuntimeError):
                cal.feedback_guard(f,10.1,10100000000,'base_link',1,False)

    def test_imu_covariance_comparison_is_converted_to_json_boolean(self):
        class ForeignScalar:
            def __eq__(self,other):return object()
        s=cal.LinearCalibration.__new__(cal.LinearCalibration)
        s.args=SimpleNamespace(base_frame='base_link');s.latest={};s.transforms={}
        s.stamp=Mock(return_value=10)
        s.record=lambda kind,values:values
        vec=SimpleNamespace(x=0.,y=0.,z=0.)
        msg=SimpleNamespace(angular_velocity=vec,linear_acceleration=vec,
                            header=SimpleNamespace(frame_id='base_link'),
                            angular_velocity_covariance=[ForeignScalar()])
        s.imu(msg)
        self.assertIs(s.latest['imu']['gyro_unavailable'],True)
        json.dumps(s.latest['imu'])

    def test_distance_path_yaw_and_batch_boundaries_are_enforced(self):
        origin={'x':0.,'y':0.,'yaw':0.}
        cal.limits_guard({'x':.3,'y':0.,'yaw':0.},origin,origin,.3)
        for pose,path in [({'x':.46,'y':0.,'yaw':0.},.46),
                          ({'x':0.,'y':0.,'yaw':0.},.51),
                          ({'x':.01,'y':.09,'yaw':0.},.1),
                          ({'x':.01,'y':0.,'yaw':.13},.1)]:
            with self.assertRaises(RuntimeError):cal.limits_guard(pose,origin,origin,path)
        self.assertAlmostEqual(cal.local_position({'x':0.,'y':.2}, {'x':0.,'y':0.,'yaw':math.pi/2})[0],.2)

    def test_wheel_response_does_not_claim_independent_body_motion(self):
        b=[{'mono':-3+i*.02,'vx':0.} for i in range(150)]
        p=[{'mono':i*.02,'vx':.05 if i>=10 else 0.} for i in range(200)]
        result=cal.wheel_metrics(b,p,.05,0.,4.)
        self.assertTrue(result['wheel_response_detected'])
        self.assertTrue(result['wheel_screen_pass'])
        self.assertFalse(result['independent_body_velocity_verified'])
        for row in p:row['vx']*=-1
        self.assertTrue(cal.wheel_metrics(b,p,-.05,0.,4.)['wheel_screen_pass'])

    def test_slow_start_and_no_response_do_not_pass(self):
        b=[{'mono':-3+i*.02,'vx':0.} for i in range(150)]
        p=[{'mono':i*.02,'vx':.05 if i>=100 else 0.} for i in range(200)]
        result=cal.wheel_metrics(b,p,.05,0.,4.)
        self.assertFalse(result['wheel_screen_pass'])
        for row in p:row['vx']=0.
        self.assertFalse(cal.wheel_metrics(b,p,.05,0.,4.)['wheel_response_detected'])

    def test_check_mode_never_creates_a_motion_publisher(self):
        s=cal.LinearCalibration.__new__(cal.LinearCalibration)
        s.args=Mock(sweep=False,supervised_reverse=False);s.root=Path('/check')
        s.segment,s.guard,s.publishers=Mock(),Mock(),Mock(return_value=[])
        s.latest=feedback();s.record,s.log,s.node=Mock(),Mock(),Mock()
        with patch('sys.stdout',io.StringIO()):self.assertTrue(s.check())
        s.node.create_publisher.assert_not_called()

    def test_trial_exception_causes_zero_stop_and_marks_aborted(self):
        s=cal.LinearCalibration.__new__(cal.LinearCalibration)
        s.guard,s.record,s.stop,s.save_results=Mock(),Mock(),Mock(),Mock()
        s.latest=feedback();s.args=Mock(pulse_seconds=4.)
        s.interrupted=True;s.results=[];s.stationary=Mock()
        s.segment=Mock(side_effect=RuntimeError('sensor missing'))
        with patch('sys.stdout',io.StringIO()):r=s.one_trial({'trial':1,'vx':.05,'direction':'forward','pair':1,'repeat':1})
        s.stop.assert_called_once();self.assertEqual(r['outcome'],'aborted')
        self.assertEqual(r['reason'],'sensor missing')
        self.assertIsNone(r['pulse_start_monotonic_s'])

    def test_stop_publishes_zero_burst_when_interrupted(self):
        s=cal.LinearCalibration.__new__(cal.LinearCalibration)
        s.publisher,s.node,s.rclpy,s.log,s.ex=Mock(),Mock(),Mock(),Mock(),Mock()
        s.rclpy.ok.return_value=True;s.interrupted=True
        clock=[0.];sent=[]
        s.publish=lambda vx:sent.append(vx)
        def spin(timeout_sec):clock[0]+=timeout_sec
        s.ex.spin_once.side_effect=spin
        with patch.object(cal.time,'monotonic',side_effect=lambda:clock[0]):s.stop()
        self.assertGreaterEqual(len(sent),10);self.assertLessEqual(len(sent),13)
        self.assertEqual(set(sent),{0.})

    def test_completed_wheel_screen_summary_still_requires_external_validation(self):
        s=cal.LinearCalibration.__new__(cal.LinearCalibration)
        plan=cal.make_plan(.05,.05,.01,3,4.)
        s.results=[{**p,'outcome':'completed','wheel_metrics':{'wheel_screen_pass':True}} for p in plan]
        s.record,s.log=Mock(),Mock()
        with tempfile.TemporaryDirectory() as folder:
            s.root=Path(folder);s.save_summary(plan,None)
            r=json.loads((s.root/'sweep_summary.json').read_text(encoding='utf-8'))
            self.assertTrue(r['plan_complete']);self.assertEqual(r['preliminary_wheel_only_candidate_m_s']['forward'],.05)
            self.assertFalse(r['independent_body_velocity_verified'])
            s.save_summary(plan,'drift')
            r=json.loads((s.root/'sweep_summary.json').read_text(encoding='utf-8'))
            self.assertIsNone(r['preliminary_wheel_only_candidate_m_s']['forward'])


if __name__=='__main__':unittest.main()
