"""Durable Creator storage, independent of conversation generations and cleanup."""
import hashlib
import json
import os
from pathlib import Path
import uuid
from fastapi import HTTPException
from configure import PROJECT_CONFIG
from applications.wrq.agent.services.skill_package_builder import safe_relative_path

BUILTIN_ROOT = Path(__file__).resolve().parents[1] / 'builtin_skills' / 'skill-creator'


def creator_root():
    root = Path(PROJECT_CONFIG.OUTPUT_DATAGRAM_DIR).resolve() / 'skill_creator'
    root.mkdir(parents=True, exist_ok=True)
    return root


def stored_path(key):
    safe_relative_path(key)
    root = creator_root()
    path = root.joinpath(*key.split('/'))
    if path.is_symlink() or not path.resolve().is_relative_to(root):
        raise HTTPException(400, '文件路径无效')
    return path


def put_file(key, data):
    target = stored_path(key)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(target.name + '.' + uuid.uuid4().hex + '.tmp')
    try:
        temporary.write_bytes(data)
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
    return hashlib.sha256(data).hexdigest()


def read_file(key, digest=None):
    path = stored_path(key)
    if not path.is_file():
        raise HTTPException(410, '文件已缺失，请重新生成')
    data = path.read_bytes()
    if digest and hashlib.sha256(data).hexdigest() != digest:
        raise HTTPException(409, '文件校验失败，请重新生成')
    return data


def builtin_info():
    digest = hashlib.sha256()
    for path in sorted(BUILTIN_ROOT.rglob('*')):
        if path.is_file() and not path.is_symlink() and '__pycache__' not in path.parts:
            digest.update(path.relative_to(BUILTIN_ROOT).as_posix().encode())
            digest.update(path.read_bytes())
    return {'id': 'skill-creator', 'name': 'Skill Creator', 'version': digest.hexdigest(),
            'scorecard': json.loads((BUILTIN_ROOT / 'references/banking_scorecard.json').read_text(encoding='utf-8-sig'))}


def json_bytes(value):
    return json.dumps(value, ensure_ascii=False, indent=2).encode('utf-8')
