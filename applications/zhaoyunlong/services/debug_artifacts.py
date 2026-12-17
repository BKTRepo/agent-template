"""在线调试交付文件规则。此模块也会被复制到只读 /input，仅使用标准库。"""
import os
import stat
from dataclasses import dataclass, field
from pathlib import Path, PureWindowsPath

RESULT_SUFFIXES = frozenset({'.txt', '.md', '.json', '.csv', '.xlsx', '.docx', '.pdf'})
MAX_FILES = 20
MAX_FILE_BYTES = 20 * 1024 * 1024
MAX_TOTAL_BYTES = 100 * 1024 * 1024


@dataclass
class OutputScan:
    files: list[tuple[Path, int]] = field(default_factory=list)
    rejected: list[tuple[Path, int, str]] = field(default_factory=list)
    rejected_count: int = 0
    error: str = ''

    def reject(self, path, size, reason):
        self.rejected_count += 1
        if len(self.rejected) < MAX_FILES:
            self.rejected.append((path, size, reason))

    def missing_detail(self):
        reasons = '、'.join(sorted({reason for _, _, reason in self.rejected}))
        return f'已过滤 {self.rejected_count} 项（{reasons}）' if reasons else '/output 中未找到文件'

    def validation_error(self):
        if self.error or self.files:
            return self.error
        formats = '、'.join(sorted(RESULT_SUFFIXES))
        return f'Skill 执行结束但未生成最终文件；{self.missing_detail()}；支持格式：{formats}'


def scan_output(root: Path) -> OutputScan:
    """拒绝链接和特殊文件。数量和大小超限时整批报错，避免静默漏交。"""
    scan = OutputScan()
    total = 0

    def unreadable(error):
        raise error

    for directory, dirs, names in os.walk(root, onerror=unreadable, followlinks=False):
        parent = Path(directory)
        children = []
        for name in sorted(dirs):
            path = parent / name
            if path.is_symlink():
                scan.reject(path, 0, '符号链接')
            elif name.startswith('.'):
                scan.reject(path, 0, '隐藏目录')
            else:
                children.append(name)
        dirs[:] = children
        for name in sorted(names):
            path = parent / name
            info = path.lstat()
            size = info.st_size
            if not stat.S_ISREG(info.st_mode):
                scan.reject(path, size, '符号链接' if stat.S_ISLNK(info.st_mode) else '非普通文件')
            elif name.startswith(('.', '~$')) or name.casefold() in {'metadata.json', '_artifacts.json'}:
                scan.reject(path, size, '隐藏文件、临时文件或保留文件')
            elif PureWindowsPath(name).name != name or not name.isprintable() or ':' in name:
                scan.reject(path, size, '文件名不合法')
            elif path.suffix.lower() not in RESULT_SUFFIXES:
                scan.reject(path, size, '格式不支持')
            elif not size:
                scan.reject(path, size, '空文件')
            else:
                scan.files.append((path, size))
                total += size
                if len(scan.files) > MAX_FILES:
                    scan.error = f'模型生成的结果文件超过 {MAX_FILES} 个'
                elif size > MAX_FILE_BYTES:
                    scan.error = f'Skill 生成的结果文件超过 20 MB：{name}'
                elif total > MAX_TOTAL_BYTES:
                    scan.error = 'Skill 生成的结果文件总大小超过 100 MB'
                if scan.error:
                    return scan
    return scan


def download_names(files):
    """扁平归档，优先保留原名，编号避开其他原名及大小写冲突。"""
    reserved = {path.name.casefold() for path, _ in files}
    used = set()
    for path, size in files:
        name = path.name
        number = 1
        while name.casefold() in used:
            number += 1
            suffix = f'_{number}{path.suffix}'
            stem = path.stem.encode('utf-8')[:255 - len(suffix.encode('utf-8'))].decode('utf-8', errors='ignore')
            candidate = stem + suffix
            if candidate.casefold() not in reserved:
                name = candidate
        used.add(name.casefold())
        yield path, size, name
