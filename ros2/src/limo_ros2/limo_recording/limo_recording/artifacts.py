"""Portable experiment attachments; no ROS initialization or network access."""

from datetime import datetime
import hashlib
import importlib
import json
from pathlib import Path
import platform
import re
import time


def write_json(path, value):
    path = Path(path)
    temporary = path.with_name(path.name + '.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False),
                         encoding='utf-8')
    temporary.replace(path)


def sha256_file(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def environment():
    return {'device': platform.node(), 'system': platform.platform(),
            'machine': platform.machine(), 'python': platform.python_version(),
            'wall_time_ns': time.time_ns(), 'monotonic_ns': time.monotonic_ns(),
            'timezone': datetime.now().astimezone().isoformat(),
            'time_basis': 'bag receive time and original message stamps are distinct'}


def write_manifest(folder):
    """Run only after closing writers. The manifest excludes itself and temp files."""
    folder = Path(folder).resolve()
    files = []
    for path in sorted(folder.rglob('*')):
        if path.is_symlink():
            raise ValueError('Refusing to archive symlink: ' + str(path))
        if not path.is_file() or path.name.endswith('.tmp') or path == folder / 'manifest.json':
            continue
        files.append({'path': path.relative_to(folder).as_posix(),
                      'bytes': path.stat().st_size, 'sha256': sha256_file(path)})
    report = {'version': 1, 'algorithm': 'sha256', 'files': files,
              'excludes': ['manifest.json', '*.tmp'],
              'note': 'Rebuild after modifying attachments; not a cloud upload receipt'}
    write_json(folder / 'manifest.json', report)
    return report


def resolve_message(name):
    """Foxy keeps nested Action classes in the generated private Python module."""
    from rosidl_runtime_py.utilities import get_message
    try:
        return get_message(name)
    except (AttributeError, ImportError):
        package, namespace, class_name = name.split('/')
        if namespace != 'action' or '_' not in class_name:
            raise
        action_name = class_name.split('_', 1)[0]
        snake = re.sub(r'(.)([A-Z][a-z]+)', r'\1_\2', action_name)
        snake = re.sub(r'([a-z0-9])([A-Z])', r'\1_\2', snake).lower()
        return getattr(importlib.import_module(package + '.action._' + snake), class_name)


def export_schemas(type_names, get_message):
    """Export the installed Foxy serialization fields, including generated Actions.

    Keep the format used by the proven offline MCAP adapter. Constants/comments
    are not reconstructed; errors are explicit and incomplete schemas never pass.
    """
    types, errors, visiting = {}, {}, set()

    def field_type(slot):
        kind = type(slot).__name__
        if hasattr(slot, 'namespaces'):
            name = '/'.join(list(slot.namespaces) + [slot.name])
            visit(name)
            return name
        if hasattr(slot, 'value_type'):
            item = field_type(slot.value_type)
            if kind == 'Array':
                return item + '[' + str(slot.size) + ']'
            if hasattr(slot, 'maximum_size'):
                return item + '[<=' + str(slot.maximum_size) + ']'
            return item + '[]'
        if 'String' in kind:
            name = 'wstring' if 'WString' in kind else 'string'
            return name + ('<=' + str(slot.maximum_size)
                           if hasattr(slot, 'maximum_size') else '')
        name = slot.typename
        return {'boolean': 'bool', 'octet': 'uint8', 'double': 'float64',
                'float': 'float32'}.get(name, name)

    def visit(name):
        if name in types or name in visiting or name in errors:
            return
        visiting.add(name)
        try:
            cls = get_message(name)
            fields = list(cls.get_fields_and_field_types())
            if len(fields) != len(cls.SLOT_TYPES):
                raise ValueError('Field/type count mismatch')
            types[name] = ''.join(field_type(slot) + ' ' + field + '\n'
                                  for field, slot in zip(fields, cls.SLOT_TYPES))
        except Exception as exc:
            errors[name] = str(exc)
        finally:
            visiting.remove(name)

    for name in sorted(set(type_names)):
        visit(name)
    return {'source': 'Installed Foxy message class SLOT_TYPES; serialization fields only, '
                      'not constants/comments', 'types': types, 'errors': errors,
            'complete': not errors}
