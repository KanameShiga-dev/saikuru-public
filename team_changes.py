"""Change scope of one WBS reservation. Never import or execute uploaded code."""
import hashlib
import re

from team_vm_assets import validate_files
from team_attachments import screen_sensitive

ROUTE = re.compile(r"""@\w+(?:\.\w+)*\.(get|post|put|patch|delete|route)\s*\(\s*['"]([^'"]+)['"]""", re.I)
WRITE = re.compile(r'\b(?:update|insert\s+(?:or\s+\w+\s+)?into|delete\s+from|replace\s+into|(?:create|drop|alter|truncate)\s+table(?:\s+if\s+(?:not\s+)?exists)?)\s+["\[]?([a-z_]\w*(?:\.[a-z_]\w*)?)', re.I)


def api_key(path):
    path = re.sub(r'\{[^/{}]+\}|<[^/<>]+>|:[\w]+', '{}', path)
    if not re.fullmatch(r'/[a-zA-Z0-9_/{}.-]{0,127}', path):
        raise ValueError('APIは /orders/{id} のようなパスで指定してください。')
    return 'API ' + (path.rstrip('/') or '/')


def scope(body, files):
    base = body.get('base')
    if base is not None:
        if body['operation'] != 'run':
            raise ValueError('基準ファイルはPython予約だけで指定できます。')
        validate_files(base)
    claims = {}
    if body['operation'] == 'run':
        base = base or {}
        for name in sorted(files.keys() | base.keys()):
            if base.get(name) == files.get(name):
                continue
            key = 'ファイル ' + name.lower()
            if key in claims:
                raise ValueError('大文字小文字だけが異なるファイル名は使用できません。')
            claims[key] = hashlib.sha256(files[name].encode()).hexdigest() if name in files else 'deleted'
            if name.endswith('.py'):
                for source in (base.get(name,''), files.get(name,'')):
                    for _, path in ROUTE.findall(source):
                        claims[api_key(path)] = None
                    for table in WRITE.findall(source):
                        claims['DB ' + table.lower()] = None
    for field in ('apis','tables'):
        values = body.get(field, [])
        if not isinstance(values, list) or len(values) > 32:
            raise ValueError('APIとテーブルはそれぞれ32件以内で指定してください。')
        for value in values:
            if not isinstance(value,str) or len(value)>128:
                raise ValueError('変更先を確認してください。')
            screen_sensitive(field,value)
            if field == 'apis':
                claims[api_key(value)] = None
            elif re.fullmatch(r'[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)?',value):
                claims['DB ' + value.lower()] = None
            else:
                raise ValueError('DBはテーブル名またはスキーマ.テーブル名で指定してください。')
    return claims


def overlap(left, right):
    return sorted(k for k in left.keys() & right.keys()
                  if left[k] is None or left[k] != right[k])
