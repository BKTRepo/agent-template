"""浮窗只提供固定的文档操作，工具参数不能指定解释器、命令或插件。"""
from itertools import islice
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

from agents import function_tool


def chat_workspace_tools(work_dir, *, creator=False, input_dir=Path('/input'), output_dir=Path('/output')):
    from keenrobot_sandbox_agents import workspace_tools

    inputs = [input_dir / name for name in ('attachments', 'previous-attachments', 'previous-artifacts')]
    if creator:
        inputs.extend(input_dir / name for name in ('system_skills/skill-creator', 'creator_context.json', 'previous-skill.zip'))
    def grant_skill(skill_id):
        key = str(skill_id)
        if not key.isascii() or not key.isdecimal():
            raise ValueError('技能编号无效')
        root = input_dir / 'skills' / key
        if root not in inputs:
            inputs.append(root)
        return str(root)

    # Runtime temporary files and the working directory itself are never model-visible.
    scratch = work_dir / 'files'
    scratch.mkdir(mode=0o700, exist_ok=True)
    tools = workspace_tools(scratch, input_roots=inputs, output_dir=output_dir,
                            document_tools=document_tools)
    allowed = {'Read', 'Glob', 'Grep', 'Write', 'Edit', 'ReadDocument', 'WriteSpreadsheet', 'WriteDocument'}
    if creator:
        allowed.add('PackSkill')
    return [tool for tool in tools if tool.name in allowed], grant_skill


def document_tools(read_path, write_path):
    def archive_limit(source):
        with ZipFile(source) as archive:
            entries = archive.infolist()
            if len(entries) > 5000 or sum(entry.file_size for entry in entries) > 64 * 1024 * 1024:
                raise ValueError('文档解压后超出读取限制')

    @function_tool(name_override='ReadDocument', strict_mode=False)
    def read_document(path: str, section: str = '', offset: int = 1, limit: int = 100) -> str:
        """读取 XLSX 表格行、DOCX 段落或 ZIP 内的文本。section 指工作表或 ZIP 成员名，省略时列出工作表或成员。"""
        if not 1 <= offset <= 100000 or not 1 <= limit <= 500:
            raise ValueError('读取范围无效')
        source = read_path(path)
        archive_limit(source)
        start = offset - 1
        if source.suffix.lower() == '.xlsx':
            from openpyxl import load_workbook
            book = load_workbook(source, read_only=True, data_only=True, keep_links=False)
            try:
                if not section:
                    return '\n'.join(book.sheetnames)[:32000]
                rows = book[section].iter_rows(min_row=offset, max_row=start + limit, max_col=128, values_only=True)
                return '\n'.join('\t'.join('' if v is None else str(v) for v in row).rstrip() for row in rows)[:32000]
            finally:
                book.close()
        if source.suffix.lower() == '.docx':
            from docx import Document
            document = Document(source)
            def lines():
                yield from (p.text for p in document.paragraphs)
                for table in document.tables:
                    for row in table.rows:
                        yield '\t'.join(cell.text for cell in row.cells)
            return '\n'.join(islice(lines(), start, start + limit))[:32000]
        if source.suffix.lower() == '.zip':
            with ZipFile(source) as archive:
                if not section:
                    return '\n'.join(archive.namelist()[start:start + limit])[:32000]
                with archive.open(section) as member:
                    data = member.read(1024 * 1024 + 1)
                if len(data) > 1024 * 1024:
                    raise ValueError('ZIP 文本成员过大')
                return '\n'.join(data.decode('utf-8-sig').splitlines()[start:start + limit])[:32000]
        raise ValueError('支持 XLSX、DOCX 和 ZIP')

    @function_tool(name_override='WriteSpreadsheet', strict_mode=False)
    def write_spreadsheet(path: str, sheet: str, rows: list[list[str]]) -> str:
        """新建 XLSX 或在已有工作表末尾追加文本行。可分批写入，多次使用同一路径和表名。"""
        from openpyxl import Workbook, load_workbook
        target = write_path(path)
        if target.suffix.lower() != '.xlsx' or not rows or len(rows) > 2000 or any(len(row) > 128 for row in rows):
            raise ValueError('须指定 XLSX，每批最多 2000 行、128 列')
        target.parent.mkdir(parents=True, exist_ok=True)
        book = load_workbook(target, keep_links=False) if target.exists() else Workbook()
        try:
            if not target.exists():
                book.active.title = sheet
            table = book[sheet] if sheet in book.sheetnames else book.create_sheet(sheet)
            from openpyxl.cell import Cell
            for row in rows:
                cells = [Cell(table, value=value) for value in row]
                for cell in cells:
                    cell.data_type = 's'
                table.append(cells)
            with TemporaryDirectory(dir=target.parent) as staging:
                staged = Path(staging) / 'result.xlsx'
                book.save(staged)
                staged.replace(target)
        finally:
            book.close()
        return str(target)

    @function_tool(name_override='WriteDocument', strict_mode=False)
    def write_document(path: str, paragraphs: list[str]) -> str:
        """将段落写入 DOCX 或 PDF 文档。"""
        target = write_path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.suffix.lower() == '.docx':
            from docx import Document
            document = Document()
            for text in paragraphs:
                document.add_paragraph(text)
            document.save(target)
        elif target.suffix.lower() == '.pdf':
            import pymupdf
            from html import escape
            markup = ''.join('<p>' + escape(text) + '</p>' for text in paragraphs)
            with pymupdf.DocumentWriter(str(target)) as writer:
                area = pymupdf.paper_rect('a4')
                body = area + (36, 36, -36, -36)
                story = pymupdf.Story(html=markup)
                more = True
                while more:
                    device = writer.begin_page(area)
                    more, _ = story.place(body)
                    story.draw(device)
                    writer.end_page()
        else:
            raise ValueError('支持 DOCX 或 PDF')
        return str(target)

    @function_tool(name_override='PackSkill', strict_mode=False)
    def pack_skill(directory: str, path: str) -> str:
        """将本任务写好的技能目录打包为单根 ZIP，保留 SKILL.md 和资源的相对路径。"""
        root, target = write_path(directory), write_path(path)
        if target.suffix.lower() != '.zip' or target.is_relative_to(root) or not (root / 'SKILL.md').is_file():
            raise ValueError('请选择包含 SKILL.md 的目录和目录外的 ZIP 输出路径')
        target.parent.mkdir(parents=True, exist_ok=True)
        with ZipFile(target, 'w', ZIP_DEFLATED) as archive:
            for item in sorted(root.rglob('*')):
                if item.is_symlink():
                    raise ValueError('技能包不能包含符号链接')
                if item.is_file():
                    archive.write(read_path(str(item)), str(item.relative_to(root.parent)))
        return str(target)

    return [read_document, write_spreadsheet, write_document, pack_skill]
