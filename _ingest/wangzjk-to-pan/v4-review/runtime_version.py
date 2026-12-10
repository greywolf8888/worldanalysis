"""Capture loaded Python code and its exact installed file once at startup."""
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
from types import CodeType


def code_digest(code):
    def value(item):
        if isinstance(item, CodeType):
            return {'code': item.co_code.hex(), 'consts': [value(c) for c in item.co_consts],
                    'names': item.co_names, 'vars': item.co_varnames, 'free': item.co_freevars,
                    'cells': item.co_cellvars, 'args': (item.co_argcount, item.co_posonlyargcount,
                                                     item.co_kwonlyargcount, item.co_flags)}
        if isinstance(item, tuple):
            return [value(c) for c in item]
        return repr(item)
    return sha256(json.dumps(value(code), sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def compiled_symbol(code, name):
    for part in name.split('.'):
        code, = [item for item in code.co_consts if isinstance(item, CodeType) and item.co_name == part]
    return code


def capture(modules):
    observed = []
    for namespace, names in modules:
        path = Path(namespace['__file__']).resolve(strict=True)
        raw = path.read_bytes()
        if len(raw) > 1_000_000:
            raise ValueError('运行模块超出版本核对范围')
        compiled = compile(raw, str(path), 'exec')
        symbols = []
        for name in names:
            obj = namespace[name.split('.')[0]]
            for part in name.split('.')[1:]: obj = getattr(obj, part)
            loaded = code_digest(obj.__code__)
            disk = code_digest(compiled_symbol(compiled, name))
            symbols.append({'name': name, 'loaded_code_sha256': loaded, 'installed_code_sha256': disk,
                            'matches_installed_at_start': loaded == disk})
        observed.append({'path': str(path), 'installed_sha256': sha256(raw).hexdigest(), 'symbols': symbols})
    return {'pid': os.getpid(), 'python': sys.executable, 'python_version': sys.version.split()[0],
            'modules': observed, 'basis': 'loaded_code_and_installed_bytes_at_start'}
