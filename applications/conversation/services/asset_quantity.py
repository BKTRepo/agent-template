"""Count current file content, so edits and archived copies cannot leave stale counters."""
from functools import lru_cache
from io import BytesIO
from zipfile import ZipFile
from common.archive_security import check_zip_members

from openpyxl import load_workbook

from applications.conversation.exceptions import ConversationBusinessError, TestCaseWorkbookFormatError
from .artifact_mock import read_original, file_write_lock
from .artifact_workbook import read_workbook, MAX_EXPANDED_BYTES

OPEN_XML_SUFFIXES = frozenset({'.xlsx', '.xlsm', '.xltx', '.xltm'})
EXCEL_SUFFIXES = OPEN_XML_SUFFIXES | {'.xls', '.xlsb'}


def _data_rows(rows):
    populated = (row for row in rows if any(value is not None and str(value).strip() for value in row))
    next(populated, None)  # The first nonblank row is the header.
    return sum(1 for _ in populated)


def _binary_workbook_rows(content, suffix):
    if suffix == '.xls':
        from xlrd import open_workbook

        book = open_workbook(file_contents=content, on_demand=True)
        try:
            return sum(_data_rows(sheet.row_values(index) for index in range(sheet.nrows)) for sheet in book.sheets())
        finally:
            book.release_resources()

    from pyxlsb import open_workbook

    with open_workbook(BytesIO(content)) as book:
        count = 0
        for index in range(1, len(book.sheets) + 1):
            with book.get_sheet(index) as sheet:
                count += _data_rows((cell.v for cell in row) for row in sheet.rows(sparse=True))
        return count


@lru_cache(maxsize=1024)
def _excel_quantity(path, revision):
    suffix = path.suffix.lower()
    with file_write_lock(path):
        content = read_original(path)
    if suffix == '.xlsb':
        with ZipFile(BytesIO(content)) as archive:
            check_zip_members(archive, MAX_EXPANDED_BYTES)
            if sum(item.file_size for item in archive.infolist()) > MAX_EXPANDED_BYTES:
                raise ConversationBusinessError('工作簿解压后超过统计上限')
    if suffix in OPEN_XML_SUFFIXES:
        with ZipFile(BytesIO(content)) as archive:
            check_zip_members(archive, MAX_EXPANDED_BYTES)
        try:
            book, cases, _, _ = read_workbook(content)
            book.close()
            return len(cases)
        except TestCaseWorkbookFormatError:
            pass
        book = load_workbook(BytesIO(content), read_only=True, data_only=False)
        try:
            return sum(_data_rows(sheet.iter_rows(values_only=True)) for sheet in book.worksheets)
        finally:
            book.close()
    return _binary_workbook_rows(content, suffix)


def file_quantity(path):
    if path.suffix.lower() not in EXCEL_SUFFIXES:
        return 1, '份'
    info = path.stat()
    return _excel_quantity(path, (info.st_ino, info.st_mtime_ns, info.st_size)), '条'


def content_quantity(files, resolve):
    totals = {}
    for file in files:
        count, unit = file_quantity(resolve(file.storage_key))
        totals[unit] = totals.get(unit, 0) + count
    return '、'.join(f'{count}{unit}' for unit, count in totals.items()) or '0份'
