"""Program-owned Creator format check and at most two repair turns in the same SDK session."""
import asyncio
import json
from pathlib import Path
import sys

MAX_REPAIR_ROUNDS = 2


def mounted_validator():
    sys.path.insert(0, '/input/validator_runtime')
    sys.path.insert(0, '/input/system_skills/skill-creator/scripts')
    from platform_validation import validation_report
    return validation_report


async def validate_and_repair(archive, run_repair, emit, *, validator=None):
    archive = Path(archive)
    # A discussion/clarification turn is allowed to have no deliverable.
    if not archive.exists():
        return None
    validator = validator or mounted_validator()
    for attempt in range(MAX_REPAIR_ROUNDS + 1):
        report = await asyncio.to_thread(validator, archive)
        report['repair_attempts'] = attempt
        (archive.parent / '_creator_validation.json').write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        emit({'type': 'creator_validation', **report})
        if report['format_valid'] or attempt == MAX_REPAIR_ROUNDS:
            return report
        # Keep a recoverable original if a repair turn raises or deletes the ZIP.
        previous = archive.read_bytes() if archive.is_file() and not archive.is_symlink() and archive.stat().st_size <= 50 * 1024 * 1024 else None
        feedback = ('平台程序已实际执行统一格式校验，未通过。这是第'
            f'{attempt + 1}/{MAX_REPAIR_ROUNDS}轮格式修正。只修正本次技能包格式，不改变用户目标、业务规则或最终归属。'
            '请修改 /work 中的源文件并重新生成 /output/skill.zip。不要删除已有产物，不要声称已经通过校验；程序会再次检查。'
            '\n具体错误（校验数据）：\n' + json.dumps(report['errors'], ensure_ascii=False))
        try:
            await run_repair(feedback)
        except BaseException:
            if previous is not None:
                if archive.is_file() and not archive.is_symlink() and archive.read_bytes() != previous:
                    archive.replace(archive.with_name('skill-repair-interrupted.zip'))
                if archive.is_symlink():
                    archive.unlink()
                archive.write_bytes(previous)
            raise
        if not archive.exists() and previous is not None:
            archive.write_bytes(previous)
