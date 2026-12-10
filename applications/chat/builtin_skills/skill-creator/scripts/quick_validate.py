#!/usr/bin/env python3
"""Self-check using the exact format rules used by platform import."""
import sys
from pathlib import Path
runtime = Path(__file__).resolve().parents[3] / 'validator_runtime'
if runtime.is_dir():
    sys.path.insert(0, str(runtime))
try:
    from .platform_validation import validation_report
except ImportError:
    from platform_validation import validation_report


def validate_skill(skill_path):
    report = validation_report(skill_path)
    return report['format_valid'], '\n'.join(report['errors']) or 'Skill is valid!'


if __name__ == '__main__':
    if len(sys.argv) != 2:
        raise SystemExit('Usage: python quick_validate.py <skill_directory_or_zip>')
    valid, message = validate_skill(sys.argv[1])
    print(message)
    sys.exit(0 if valid else 1)
