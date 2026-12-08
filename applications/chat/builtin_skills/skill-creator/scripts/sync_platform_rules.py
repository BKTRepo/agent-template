#!/usr/bin/env python3
"""Render SKILL.md's format table from the validator; --check detects documentation drift."""
from pathlib import Path
import re
import sys
try:
    from .platform_validation import rules_markdown
except ImportError:
    from platform_validation import rules_markdown


def sync(path, check=False):
    path = Path(path)
    original = path.read_text(encoding='utf-8-sig')
    pattern = r'<!-- platform-format:start -->.*?<!-- platform-format:end -->'
    updated = (re.sub(pattern, lambda _: rules_markdown(), original, flags=re.S)
               if re.search(pattern, original, re.S)
               else original.replace('### 4. Skill 目录结构', rules_markdown() + '\n\n### 4. Skill 目录结构', 1))
    if check:
        return updated == original and '<!-- platform-format:start -->' in original
    if updated == original and '<!-- platform-format:start -->' not in original:
        raise ValueError('未找到规则插入位置')
    path.write_text(updated, encoding='utf-8')
    return True


if __name__ == '__main__':
    check = '--check' in sys.argv
    raise SystemExit(0 if sync(Path(__file__).resolve().parents[1] / 'SKILL.md', check) else 1)
