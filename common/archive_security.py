"""Validate ZIP member names and resource limits before any Office parser reads them."""
from pathlib import PurePosixPath, PureWindowsPath
import stat


def check_zip_members(archive, max_bytes=64 * 1024 * 1024, max_members=10000):
    members = archive.infolist()
    if len(members) > max_members:
        raise ValueError('压缩包文件数量超过限制')
    names, total = set(), 0
    for member in members:
        if member.orig_filename != member.filename:
            raise ValueError('压缩包包含截断的路径')
        name = member.filename.rstrip('/')
        if (not name or '\\' in name or '\x00' in name or ':' in name
                or PurePosixPath(name).is_absolute() or PureWindowsPath(name).drive
                or any(part in {'', '.', '..'} for part in name.split('/'))):
            raise ValueError('压缩包包含不安全的路径')
        mode = member.external_attr >> 16
        if stat.S_ISLNK(mode) or stat.S_IFMT(mode) not in (0, stat.S_IFREG, stat.S_IFDIR) or member.flag_bits & 1:
            raise ValueError('压缩包包含不支持的文件类型')
        key = name.casefold()
        if key in names:
            raise ValueError('压缩包存在重复路径')
        names.add(key)
        total += member.file_size
        if total > max_bytes or member.file_size < 0:
            raise ValueError('压缩包解压后超过处理上限')
    return members
