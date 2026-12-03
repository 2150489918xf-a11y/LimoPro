#!/usr/bin/env python3
"""Fixed low-speed sweep: 0.01-0.05 m/s, three forward/reverse pairs per speed.

Default: read-only precheck. --plan needs no ROS. --run requires a live terminal
and the existing collector's START prompt. No background motion or auto retry.
"""
import argparse
import datetime
import hashlib
import json
from pathlib import Path
import sys
import uuid


ENGINE_NAME = 'limo-linear-calibration.py'
ENGINE_SHA256 = '885302d586523aec761649c82f2d86af4e739d76815be4174016d60d952d85d8'
PROFILE = {'name': 'linear-low-speed-30', 'start_m_s': .01, 'end_m_s': .05,
           'step_m_s': .01, 'repeats_per_direction': 3, 'pulse_seconds': 4.,
           'trials': 30, 'pairs': 15}


def load_engine():
    """Execute verified collector definitions in this process, preserving signals."""
    path = Path(__file__).resolve().with_name(ENGINE_NAME)
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != ENGINE_SHA256:
        raise ValueError('采集器版本不匹配，请同时部署配套采集器和自动测试入口')
    namespace = {'__name__': 'limo_linear_engine', '__file__': str(path), '__package__': None}
    exec(compile(data, str(path), 'exec'), namespace)
    return namespace['main']


def arguments(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--plan', action='store_true', help='离线查看30档计划，无ROS、无文件写入')
    mode.add_argument('--check', action='store_true', help='只读预检查（默认）')
    mode.add_argument('--run', action='store_true', help='预检查、现场START后自动完成30档')
    parser.add_argument('--supervised-reverse', action='store_true',
                        help='现场人员全程看护后方盲区；不关闭已观测障碍检查')
    parser.add_argument('--output', type=Path, help='新建采样目录，禁止使用已存在目录')
    args = parser.parse_args(argv)
    if args.run and not sys.stdin.isatty():
        parser.error('--run 需要现场交互终端，不允许管道或无人值守启动')
    return args


def finish_run(output, code):
    path = output / 'sweep_summary.json'
    if not path.exists():
        print('本轮未完成采集：可能为预检查未通过或启动前退出。数据目录：' + str(output))
        return code or 1
    summary = json.loads(path.read_text(encoding='utf-8'))
    print('\n速度 m/s | 前进通过/计划 | 后退通过/计划')
    groups = {(g['direction'], g['speed_m_s']): g for g in summary['groups']}
    for speed in (.01, .02, .03, .04, .05):
        forward, reverse = groups[('forward', speed)], groups[('reverse', speed)]
        print('  %.3f    |     %d/%d      |     %d/%d' % (
            speed, forward['wheel_screen_pass_trials'], forward['expected_trials'],
            reverse['wheel_screen_pass_trials'], reverse['expected_trials']))
    if not summary['plan_complete']:
        print('整轮中止，停止原因：' + str(summary.get('stop_reason')))
        print('未完成计划不发布最低候选。已采样内容保留在：' + str(output))
        return code or 1
    for key, label in (('forward', '前进'), ('reverse', '后退')):
        candidate = summary['preliminary_wheel_only_candidate_m_s'][key]
        print(label + '轮侧初步候选：' + ('未找到3次全通过的速度' if candidate is None else '%.3f m/s' % candidate))
    print('候选仅限本次已测范围，需要外部车身位移核对；不会自动修改Nav2。')
    print('原始采样与逐档结果：' + str(output))
    return code


def main(argv=None):
    args = arguments(argv)
    output = (args.output or Path.home() / 'limo_calibration' /
              ('linear-auto-' + datetime.datetime.now().strftime('%Y%m%d-%H%M%S') + '-' + uuid.uuid4().hex[:6]))
    output = output.expanduser().resolve()
    if not args.plan and output.exists():
        print('输出目录已经存在，请选择新的目录：' + str(output), file=sys.stderr)
        return 1
    engine_args = ['--plan' if args.plan else '--sweep' if args.run else '--check',
                   '--start', '0.01', '--end', '0.05', '--step', '0.01', '--repeats', '3',
                   '--pulse-seconds', '4', '--output', str(output)]
    if args.supervised_reverse:
        engine_args.append('--supervised-reverse')
    try:
        engine = load_engine()
    except (OSError, ValueError) as error:
        print('启动失败：' + str(error), file=sys.stderr)
        return 1
    code = engine(engine_args)
    if args.plan:
        return code
    if output.exists():
        provenance = {**PROFILE, 'launcher_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                      'engine_sha256': ENGINE_SHA256, 'run_requested': args.run,
                      'supervised_reverse': args.supervised_reverse,
                      'external_body_motion_verified': False, 'nav2_parameters_modified': False}
        (output / 'auto_test_profile.json').write_text(
            json.dumps(provenance, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    if args.run:
        return finish_run(output, code)
    # The original collector prints check failures but returns zero in check mode.
    # Preserve a useful exit status without changing the tested collector.
    log = output / 'samples.jsonl'
    if log.exists():
        for line in reversed(log.read_text(encoding='utf-8').splitlines()):
            row = json.loads(line)
            if row['kind'] == 'preflight':
                return code or int(bool(row['problems']))
    return code or 1


if __name__ == '__main__':
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
        sys.stderr.reconfigure(encoding='utf-8')
    sys.exit(main())
