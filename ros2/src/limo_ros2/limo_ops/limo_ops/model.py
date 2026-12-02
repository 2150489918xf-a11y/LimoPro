"""Single-owner navigation state, independent of ROS and browser lifetime."""

from collections import OrderedDict
from copy import deepcopy
import json
import math
import time
import uuid


TERMINAL = {'succeeded', 'canceled', 'aborted', 'rejected'}


def valid_pose(value):
    if not isinstance(value, dict) or value.get('frame_id') != 'map':
        raise ValueError('frame_id must be map')
    result = {'frame_id': 'map'}
    for group, names in [('position', ['x', 'y', 'z']), ('orientation', ['x', 'y', 'z', 'w'])]:
        fields = value.get(group)
        if not isinstance(fields, dict) or set(fields) != set(names):
            raise ValueError('Invalid ' + group)
        numbers = [fields[n] for n in names]
        try:
            invalid = any(isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x)
                          for x in numbers)
        except OverflowError:
            invalid = True
        if invalid:
            raise ValueError('Pose values must be finite numbers')
        result[group] = dict(zip(names, map(float, numbers)))
    q, p = result['orientation'], result['position']
    norm = sum(v*v for v in q.values())
    if abs(norm - 1.0) > .01 or abs(p['z']) > .1 or abs(q['x']) > .001 or abs(q['y']) > .001:
        raise ValueError('Expected planar pose and unit quaternion')
    return result


class Tasks:
    def __init__(self, emit, ready, map_id, capacity=256, wall_time_ns=time.time_ns):
        self.emit = emit
        self.ready = ready
        self.map_id = map_id
        self.capacity = capacity
        self.clock = wall_time_ns
        self.tasks = OrderedDict()
        self.active_id = None
        self.sequence = 0
        self.current = None

    def event(self, code, task=None, detail=None):
        self.sequence += 1
        value = {'schema_version': 1, 'sequence': self.sequence, 'time_ns': self.clock(),
                 'event': code, 'map_id': self.map_id,
                 'task': deepcopy(task) if task else None, 'detail': detail or {}}
        self.current = value
        self.emit(value)
        return value

    def submit(self, pose, request_id, source):
        if not isinstance(request_id, str) or not request_id or len(request_id) > 128:
            raise ValueError('request_id must contain 1-128 characters')
        pose = valid_pose(pose)
        fingerprint = json.dumps(pose, sort_keys=True, allow_nan=False)
        if request_id in self.tasks:
            task = self.tasks[request_id]
            if task['fingerprint'] != fingerprint:
                raise ValueError('request_id already refers to another pose')
            return task, False
        while len(self.tasks) >= self.capacity:
            oldest = next((key for key, value in self.tasks.items() if value['state'] in TERMINAL), None)
            if oldest is None:
                raise RuntimeError('Task history full with unresolved operation')
            self.tasks.pop(oldest)
        task = {'request_id': request_id, 'task_id': uuid.uuid4().hex,
                'action_uuid': None, 'source': source, 'pose': pose,
                'fingerprint': fingerprint, 'state': 'received', 'map_id': self.map_id,
                'received_time_ns': self.clock(), 'cancel_requested': False,
                'result_status': None}
        self.tasks[request_id] = task
        self.event('received', task)
        ready, reason = self.ready()
        if self.active_id or not ready:
            task['state'] = 'rejected'
            self.event('rejected', task, {'reason': 'busy' if self.active_id else reason})
            return task, False
        task['state'] = 'sending'
        self.active_id = task['task_id']
        self.event('sending', task)
        return task, True

    def get(self, task_id):
        return next((t for t in self.tasks.values() if t['task_id'] == task_id), None)

    def accepted(self, task_id, action_uuid):
        task = self.get(task_id)
        if not task or task['state'] in TERMINAL:
            return False
        task['action_uuid'] = action_uuid
        task['state'] = 'canceling' if task['cancel_requested'] else 'executing'
        self.event('accepted', task)
        return task['cancel_requested']

    def rejected(self, task_id, reason):
        task = self.get(task_id)
        if task and task['state'] not in TERMINAL:
            task['state'] = 'rejected'
            self.active_id = None
            self.event('rejected', task, {'reason': reason})

    def uncertain(self, task_id, reason):
        task = self.get(task_id)
        if task and task['state'] not in TERMINAL:
            task['state'] = 'unknown'
            self.event('unknown', task, {'reason': reason})
            # Retain ownership: a lost response is not proof the goal was not sent.

    def cancel(self, task_id):
        task = self.get(task_id)
        if not task or task_id != self.active_id or task['state'] in TERMINAL:
            self.event('cancel_rejected', detail={'task_id': task_id, 'reason': 'not_active_owner'})
            return False
        if task['cancel_requested']:
            return False
        task['cancel_requested'] = True
        if task['action_uuid']:
            task['state'] = 'canceling'
        self.event('cancel_requested', task)
        return bool(task['action_uuid'])

    def cancel_response(self, task_id, accepted):
        task = self.get(task_id)
        if not task or task['state'] in TERMINAL:
            return
        if accepted:
            task['state'] = 'canceling'
            self.event('cancel_acknowledged', task)
        else:
            task['cancel_requested'] = False
            task['state'] = 'executing'
            self.event('cancel_rejected', task, {'reason': 'server_rejected_cancel'})

    def feedback(self, task_id, fields):
        task = self.get(task_id)
        if task and task['state'] not in TERMINAL:
            self.event('feedback', task, fields)

    def finish(self, task_id, status):
        task = self.get(task_id)
        if not task or task['state'] in TERMINAL:
            return
        state = {4: 'succeeded', 5: 'canceled', 6: 'aborted'}.get(status)
        if state is None:
            self.uncertain(task_id, 'unexpected_result_status:' + str(status))
            return
        task['state'] = state
        task['result_status'] = status
        self.active_id = None
        self.event(state, task)

    def snapshot(self):
        return {'schema_version': 1, 'map_id': self.map_id, 'active_task_id': self.active_id,
                'active_task': deepcopy(self.get(self.active_id)) if self.active_id else None,
                'latest_event': deepcopy(self.current),
                'idempotence_window': self.capacity, 'restart_recovery': 'not_implemented'}
