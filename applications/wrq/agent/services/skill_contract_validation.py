"""Deterministic validation of explicit schemas, without claiming business tests."""
import json
from .developer_skill_crud import DeveloperError


def validate_declared_schemas(files, contract):
    checked = []
    for filename, key in [('schema_input.json', 'input_schema'), ('schema_output.json', 'output_schema')]:
        expected = contract.get(key)
        if not isinstance(expected, dict) or not expected or filename not in files:
            continue
        try:
            actual = json.loads(files[filename].decode('utf-8-sig'))
        except (ValueError, UnicodeError):
            raise DeveloperError(f'{filename}不是有效JSON，请修改技能包后重新导入', 422) from None
        if actual != expected:
            raise DeveloperError(f'{filename}与所选大类已发布契约不一致，请调整技能包或重新选择大类', 422)
        checked.append(key)
    return {'format_valid': True, 'contract_verified': False,
            'schema_verified': len(checked) == 2, 'checked_schemas': checked}
