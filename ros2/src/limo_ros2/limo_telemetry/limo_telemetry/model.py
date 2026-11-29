"""Telemetry freshness and velocity derivative, independent of ROS and Qt."""

from dataclasses import dataclass
import html
import math


@dataclass
class Sample:
    values: tuple
    received_at: float


@dataclass
class Reading:
    label: str
    value: str
    unit: str = ''
    state: str = 'ok'


DEFAULT_ROWS = (
    'feedback_speed', 'command_speed', 'feedback_yaw_rate',
    'command_yaw_rate', 'acceleration', 'battery_voltage', 'error_code',
)


class TelemetryModel:
    def __init__(self, odom_timeout=1.0, command_timeout=1.0,
                 status_timeout=2.0, acceleration_tau=0.3,
                 acceleration_max_gap=0.5):
        for value in (odom_timeout, command_timeout, status_timeout,
                      acceleration_max_gap):
            if not math.isfinite(value) or value <= 0:
                raise ValueError('Timeouts and acceleration_max_gap must be positive')
        if not math.isfinite(acceleration_tau) or acceleration_tau < 0:
            raise ValueError('acceleration_tau must be nonnegative')
        self.odom_timeout = odom_timeout
        self.command_timeout = command_timeout
        self.status_timeout = status_timeout
        self.acceleration_tau = acceleration_tau
        self.acceleration_max_gap = acceleration_max_gap
        self.odom = None
        self.command = None
        self.status = None
        self.acceleration = None
        self._derivative_reference = None

    def update_odometry(self, vx, vy, wz, stamp, received_at):
        if not all(math.isfinite(x) for x in (vx, vy, wz, stamp, received_at)):
            return
        self.odom = Sample((vx, vy, wz), received_at)
        previous = self._derivative_reference
        if previous is None:
            self._derivative_reference = (vx, stamp, received_at)
            self.acceleration = None
            return
        previous_vx, previous_stamp, previous_received = previous
        dt = stamp - previous_stamp
        if dt < 0 or dt > self.acceleration_max_gap or (
                received_at - previous_received > self.acceleration_max_gap):
            self.acceleration = None
            self._derivative_reference = (vx, stamp, received_at)
        elif dt >= 0.001:
            raw = (vx - previous_vx) / dt
            alpha = dt / (self.acceleration_tau + dt)
            self.acceleration = raw if self.acceleration is None else (
                self.acceleration + alpha * (raw - self.acceleration))
            self._derivative_reference = (vx, stamp, received_at)
        # Duplicate or extremely close timestamps do not produce a derivative.

    def update_command(self, vx, wz, received_at):
        if all(math.isfinite(x) for x in (vx, wz, received_at)):
            self.command = Sample((vx, wz), received_at)

    def update_status(self, voltage, error_code, received_at):
        if all(math.isfinite(x) for x in (voltage, received_at)):
            self.status = Sample((voltage, int(error_code)), received_at)

    @staticmethod
    def _state(sample, now, timeout):
        if sample is None:
            return 'waiting'
        if not 0 <= now - sample.received_at <= timeout:
            return 'stale'
        return 'ok'

    def readings(self, now):
        odom_state = self._state(self.odom, now, self.odom_timeout)
        command_state = self._state(self.command, now, self.command_timeout)
        status_state = self._state(self.status, now, self.status_timeout)

        def numeric(label, sample, index, state, unit, signed=True):
            if state != 'ok':
                text = '等待数据' if state == 'waiting' else '数据过期'
                return Reading(label, text, state=state)
            text = format(sample.values[index], '+.3f' if signed else '.2f')
            return Reading(label, text, unit)

        result = {
            'feedback_speed': numeric('反馈前进速度', self.odom, 0, odom_state, 'm/s'),
            'feedback_yaw_rate': numeric('反馈角速度', self.odom, 2, odom_state, 'rad/s'),
            'command_speed': numeric('指令前进速度', self.command, 0, command_state, 'm/s'),
            'command_yaw_rate': numeric('指令角速度', self.command, 1, command_state, 'rad/s'),
            'battery_voltage': numeric('电池电压', self.status, 0, status_state, 'V', False),
        }
        for key in ('command_speed', 'command_yaw_rate'):
            if command_state != 'ok':
                result[key] = Reading(result[key].label, '无近期指令', state='idle')
        if odom_state != 'ok':
            result['acceleration'] = Reading(
                '前向加减速率', '等待数据' if odom_state == 'waiting' else '数据过期',
                state=odom_state)
        elif self.acceleration is None:
            result['acceleration'] = Reading('前向加减速率', '计算中', state='waiting')
        else:
            result['acceleration'] = Reading(
                '前向加减速率', format(self.acceleration, '+.3f'), 'm/s²')
        if status_state == 'ok':
            error_code = self.status.values[1]
            result['error_code'] = Reading(
                '底盘错误码', '0x{:04X}'.format(error_code),
                state='error' if error_code else 'ok')
        else:
            result['error_code'] = Reading(
                '底盘错误码', '等待数据' if status_state == 'waiting' else '数据过期',
                state=status_state)
        return result


def render_text(model, now, rows=DEFAULT_ROWS, title='LIMO 运行状态'):
    """Qt rich text. Labels and values remain meaningful without color."""
    readings = model.readings(now)
    colors = {'ok': '#edf4fa', 'waiting': '#c2cad2', 'idle': '#c2cad2',
              'stale': '#ffca80', 'error': '#ff9898'}
    lines = ['<b>{}</b><br/>'.format(html.escape(title)),
             '<table width="100%" cellspacing="3">']
    for key in rows:
        reading = readings[key]
        value = html.escape(reading.value)
        if reading.unit:
            value += ' <span style="color: #c2cad2;">{}</span>'.format(
                html.escape(reading.unit))
        lines.append(
            '<tr><td>{}</td><td align="right"><span style="color: {};">'
            '{}</span></td></tr>'.format(
                html.escape(reading.label), colors[reading.state], value))
    lines.append('</table>')
    if 'acceleration' in rows:
        lines.append('<span style="color: #c2cad2;">加减速率：里程计速度差分估算</span>')
    return ''.join(lines)
