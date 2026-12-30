"""Single-source format rules for quick_validate, sandbox self-check and platform import.

Standalone dependencies: PyYAML, markdown-it-py. Never executes uploaded code.
"""
import io
from pathlib import Path, PurePosixPath
import re
import stat
from urllib.parse import unquote, urlsplit
import zipfile

import yaml
from markdown_it import MarkdownIt

NAME_RE = re.compile(r'^[a-z0-9]+(?:-[a-z0-9]+)*$')
RESERVED_NAMES = {'CON', 'PRN', 'AUX', 'NUL', *[f'COM{i}' for i in range(1, 10)],
                  *[f'LPT{i}' for i in range(1, 10)]}
NAME_LIMIT, DESCRIPTION_LIMIT, COMPATIBILITY_LIMIT, BODY_LIMIT = 64, 1024, 5000, 100000
MAX_BYTES, MAX_FILES = 50 * 1024 * 1024, 51


def safe_relative_path(value):
    parts = value.split('/')
    if not value or len(value) > 255 or '\\' in value:
        raise ValueError('必须是使用 / 分隔的相对文件路径')
    for part in parts:
        if (part in {'', '.', '..'} or part[-1:] in {'.', ' '}
                or re.search(r'[<>:"|?*\x00-\x1f\x7f]', part)
                or part.split('.')[0].upper() in RESERVED_NAMES):
            raise ValueError('文件路径包含越界、空片段或不支持的文件名')
    return str(PurePosixPath(value))


def rules_markdown():
    return f'''<!-- platform-format:start -->
### 平台 SKILL.md 格式（由 scripts/platform_validation.py 生成）

使用 UTF-8 文件，YAML 头部由独立的 `---` 行包围，后接非空 Markdown 正文。

| 字段 | 必填 | 类型和限制 | 空值写法 |
| --- | --- | --- | --- |
| name | 是 | 非空字符串，最多 {NAME_LIMIT} 字符；小写英文、数字、单个连字符；不能使用系统保留名 | 不允许为空 |
| description | 是 | 非空字符串，最多 {DESCRIPTION_LIMIT} 字符 | 不允许为空 |
| compatibility | 否 | 字符串，最多 {COMPATIBILITY_LIMIT} 字符 | 省略字段或写 `compatibility: ""`；不能写 null、~ 或只写冒号 |
| metadata | 否 | YAML 字段对象，可放平台归属建议 | 省略或写 `metadata: {{}}` |
| 正文 | 是 | 非空 Markdown，最多 {BODY_LIMIT} 字符 | 不允许为空 |

标准示例：

```yaml
---
name: credit-loan-testcase-gen
description: 根据需求和接口文档生成信贷测试用例。
compatibility: "Python 3.10+，依赖 python-docx、openpyxl"
---
```

示例头部后必须编写实际执行指令。可保留 license、allowed-tools 等扩展字段。
YAML 不支持锚点、别名或重复字段。布尔值、数字、列表不能代替上述字符串。
SKILL.md 最多 200000 字符；本地 Markdown 链接必须指向包内真实文件，不能越界。
一个包只包含一个技能根目录及一个 SKILL.md，最多 {MAX_FILES - 1} 个附件；ZIP、单文件和解压总量均不超过 50MiB。
应用、大类、测试阶段可以根据上下文建议，最终以导入表单确认及所选大类已发布契约为准。
自检命令：`python scripts/quick_validate.py <技能目录或ZIP路径>`。
独立使用前安装 `scripts/requirements-platform.in`；平台会只读挂载相同版本的校验依赖，内网沙箱无需临时下载。
平台程序会在生成后强制执行相同校验，失败时最多发起两轮 AI 格式修正。
打包脚本 package_skill.py 即使校验失败也保留 ZIP 格式的 .skill 文件及 .validation.json；命令返回非零代表仍需修正。
仍未通过时保留完整文件、报告具体错误，允许查看、下载、继续修改，禁止导入或声称校验成功。
<!-- platform-format:end -->'''


class UniqueLoader(yaml.SafeLoader):
    pass


def _mapping(loader, node, deep=False):
    result = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if not isinstance(key, str) or key in result:
            raise ValueError('SKILL.md 的 YAML 字段必须为字符串且不能重复')
        result[key] = loader.construct_object(value_node, deep=deep)
    return result


UniqueLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _mapping)


def _definition_parts(raw):
    raw = raw.lstrip('\ufeff').replace('\r\n', '\n')
    if len(raw) > 200000:
        raise ValueError('SKILL.md不能超过200000字符')
    match = re.match(r'\A---[ \t]*\n(.*?)^---[ \t]*(?:\n|$)(.*)\Z', raw, re.M | re.S)
    if not match:
        raise ValueError('SKILL.md 缺少完整的 YAML 头部')
    try:
        if any(isinstance(token, (yaml.tokens.AliasToken, yaml.tokens.AnchorToken)) for token in yaml.scan(match[1])):
            raise ValueError('Skill YAML 不支持锚点或别名，请展开为普通字段')
        header = yaml.load(match[1], Loader=UniqueLoader)
    except yaml.YAMLError as exc:
        raise ValueError('SKILL.md 的 YAML 格式无效') from exc
    if not isinstance(header, dict):
        raise ValueError('SKILL.md 的 YAML 必须是字段对象')
    return header, match[2].strip()


def parse_definition(raw):
    header, body = _definition_parts(raw)
    name = header.get('name')
    if (not isinstance(name, str) or len(name) > NAME_LIMIT or not NAME_RE.fullmatch(name)
            or name.upper() in RESERVED_NAMES):
        raise ValueError(f'SKILL.md 的 name 必须为非空文本，使用小写英文、数字和单个连字符，最长{NAME_LIMIT}字符且不能为系统保留名')
    description = header.get('description')
    if not isinstance(description, str) or not description.strip() or len(description) > DESCRIPTION_LIMIT:
        raise ValueError(f'description 必须为非空文本且不超过{DESCRIPTION_LIMIT}字符')
    compatibility = header.get('compatibility', '')
    if not isinstance(compatibility, str):
        kind = 'null' if compatibility is None else type(compatibility).__name__
        raise ValueError(f'SKILL.md 的 compatibility 是 {kind}，请改为空字符串或不超过{COMPATIBILITY_LIMIT}字符的文本')
    if len(compatibility) > COMPATIBILITY_LIMIT:
        raise ValueError(f'SKILL.md 的 compatibility 超过{COMPATIBILITY_LIMIT}字符，请缩短文本')
    if 'metadata' in header and not isinstance(header['metadata'], dict):
        raise ValueError('SKILL.md 的 metadata 必须为字段对象；无内容时请省略或写 metadata: {}')
    if not body or len(body) > BODY_LIMIT:
        raise ValueError(f'SKILL.md 正文必须非空且不超过{BODY_LIMIT}字符')
    return header, body


def normalize_import_definition(raw):
    """Adapt external metadata, keeping the internal format and all other rules strict.

    The caller must retain the original upload separately. This function never
    truncates instructions or dependency declarations and never grants tools.
    """
    header, body = _definition_parts(raw)
    value = header.get('compatibility', '')
    warnings = []
    if value is None:
        text = ''
    elif isinstance(value, str):
        text = value
    elif isinstance(value, (dict, list)):
        try:
            text = yaml.safe_dump(value, allow_unicode=True, sort_keys=False).rstrip()
        except (yaml.YAMLError, RecursionError) as exc:
            raise ValueError('compatibility 结构过深或包含无法转换的内容，请整理为文本') from exc
    else:
        raise ValueError('compatibility 仅支持文本、字典、列表或空值')
    if not isinstance(value, str):
        warnings.append('运行环境要求已转换为文本，原始上传内容另行保留；请在调试前核对依赖说明。')
        header['compatibility'] = text
        raw = '---\n' + yaml.safe_dump(header, allow_unicode=True, sort_keys=False) + '---\n\n' + body + '\n'
    parsed, body = parse_definition(raw)
    return raw, parsed, body, warnings, value


def import_dependency_warnings(value, files):
    """Check declarations without executing scripts or trusting declared tools."""
    # Normalized packages keep declarations as YAML text; reimport must retain
    # the same dependency hints. Ordinary prose remains an opaque description.
    if isinstance(value, str):
        try:
            if any(isinstance(token, (yaml.tokens.AliasToken, yaml.tokens.AnchorToken)) for token in yaml.scan(value)):
                return []
            value = yaml.load(value, Loader=UniqueLoader)
        except (ValueError, yaml.YAMLError, RecursionError):
            return []
    if not isinstance(value, dict):
        return []
    warnings = []
    for field, label in (('scripts', '脚本'), ('references', '参考资料')):
        declared = value.get(field, [])
        paths = declared if isinstance(declared, list) else [declared]
        for path in paths:
            if not isinstance(path, str):
                warnings.append(f'{label}依赖不是文件路径，请在调试前确认：{field}')
                continue
            try:
                relative = safe_relative_path(path)
            except ValueError:
                warnings.append(f'{label}依赖位于包外或路径无效，请在调试前确认：{path}')
                continue
            if relative not in files:
                warnings.append(f'技能包缺少声明的{label}：{path}。可先导入草稿，请补齐后再调试。')
    if value.get('tools'):
        warnings.append('工具列表仅作为需求说明，实际可用工具由平台配置，不会因导入自动授权。')
    if value.get('requirements'):
        warnings.append('技能声明了额外环境或本地工程要求，请在调试前确认工程、依赖和运行环境是否齐全。')
    return warnings


def validate_files(files, expected_name=None):
    if 'SKILL.md' not in files:
        raise ValueError('SKILL.md not found')
    if sum(name.split('/')[-1].casefold() == 'skill.md' for name in files) != 1:
        raise ValueError('生成包必须且只能包含一个SKILL.md')
    if len(files) > MAX_FILES:
        raise ValueError(f'每个技能最多导入 {MAX_FILES - 1} 个附件')
    if sum(map(len, files.values())) > MAX_BYTES or any(len(value) > MAX_BYTES for value in files.values()):
        raise ValueError('技能包文件超过50MiB限制')
    keys = set()
    for name in files:
        safe_relative_path(name)
        key = name.casefold()
        if any(key == p or key.startswith(p + '/') or p.startswith(key + '/') for p in keys):
            raise ValueError('技能包路径重复或存在文件目录冲突')
        keys.add(key)
    try:
        header, body = parse_definition(files['SKILL.md'].decode('utf-8-sig'))
    except UnicodeError:
        raise ValueError('SKILL.md 必须使用 UTF-8 编码') from None
    if expected_name is not None and header['name'] != expected_name:
        raise ValueError('Skill 技术名与目录记录不一致')
    for token in MarkdownIt().parse(body):
        for child in token.children or []:
            if child.type not in {'link_open', 'image'}:
                continue
            reference = child.attrGet('href' if child.type == 'link_open' else 'src') or ''
            url = urlsplit(reference)
            if url.scheme in {'http', 'https', 'mailto'}:
                continue
            if url.scheme or url.netloc:
                raise ValueError('资源链接包含不支持的协议或绝对路径')
            if url.path:
                relative = safe_relative_path(unquote(url.path))
                if relative not in files:
                    raise ValueError(f'本地资源引用不存在：{relative}')
    return header, body


def read_archive(data):
    if len(data) > MAX_BYTES:
        raise ValueError('生成技能包超过50MiB')
    contents, keys, size = {}, set(), 0
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        if len(archive.infolist()) > 1000:
            raise ValueError('技能包文件过多')
        for info in archive.infolist():
            name = safe_relative_path(info.filename.rstrip('/'))
            if info.is_dir():
                continue
            mode = info.external_attr >> 16
            if stat.S_ISLNK(mode) or stat.S_IFMT(mode) not in (0, stat.S_IFREG) or info.flag_bits & 1:
                raise ValueError('技能包包含不支持的文件')
            key = name.casefold()
            if key in keys:
                raise ValueError('技能包路径重复')
            keys.add(key)
            size += info.file_size
            if size > MAX_BYTES or info.file_size > MAX_BYTES:
                raise ValueError('解压后文件超过限制')
            contents[name] = archive.read(info)
    definitions = [name for name in contents if name.split('/')[-1].casefold() == 'skill.md']
    if len(definitions) != 1:
        raise ValueError('生成包必须且只能包含一个SKILL.md')
    prefix = definitions[0][:-len('SKILL.md')]
    if any(not name.startswith(prefix) for name in contents):
        raise ValueError('技能包存在技能目录之外的文件')
    return {('SKILL.md' if name == definitions[0] else name[len(prefix):]): value for name, value in contents.items()}


def read_directory(directory):
    directory = Path(directory).resolve()
    files = {}
    for path in directory.rglob('*'):
        if path.is_symlink():
            raise ValueError('技能包包含符号链接')
        if path.is_file():
            if path.stat().st_size > MAX_BYTES or len(files) >= 1000:
                raise ValueError('技能包文件超过限制')
            name = path.relative_to(directory).as_posix()
            name = 'SKILL.md' if name.casefold() == 'skill.md' else name
            if name in files:
                raise ValueError('技能包路径重复')
            files[name] = path.read_bytes()
            if sum(map(len, files.values())) > MAX_BYTES:
                raise ValueError('技能包文件超过50MiB限制')
    return files


def validation_report(path):
    path = Path(path)
    try:
        if path.is_symlink():
            raise ValueError('技能包不能为符号链接')
        if path.is_file() and path.stat().st_size > MAX_BYTES:
            raise ValueError('生成技能包超过50MiB')
        files = read_directory(path) if path.is_dir() else read_archive(path.read_bytes())
        validate_files(files)
        return {'format_valid': True, 'errors': []}
    except (OSError, ValueError, zipfile.BadZipFile, RuntimeError, RecursionError) as exc:
        return {'format_valid': False, 'errors': [str(exc)]}
