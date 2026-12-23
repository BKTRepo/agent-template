"""Case workbook adapters; edits preserve the source workbook's layout."""

from hashlib import sha256
from io import BytesIO
from zipfile import ZipFile
from common.archive_security import check_zip_members

from applications.conversation.exceptions import ConversationBusinessError, TestCaseWorkbookFormatError
from openpyxl import Workbook, load_workbook
from pydantic import BaseModel, Field

CASE_SHEET = "测试案例"
STEP_SHEET = "操作步骤"
CASE_HEADER = ("案例编号", "场景分组", "案例名称", "前置条件", "预期结果")
STEP_HEADER = ("案例编号", "步骤编号", "操作内容", "本步骤预期结果")
STANDARD_CASE_HEADER = (
    "案例id", "序号", "案例名称", "描述", "应用系统", "优先级", "正/反", "前置条件", "备注",
    "步骤", "预期值", "创建人", "创建时间", "维护人", "维护时间", "案例目录", "案例类型", "案例标签",
)
STANDARD_CASE_COLUMNS = {"id": 1, "sequence": 2, "name": 3, "description": 4, "preconditions": 8, "steps": 10, "expected": 11, "group": 17}
MAX_ROWS = 5000
MAX_EXPANDED_BYTES = 64 * 1024 * 1024


class CaseStep(BaseModel):
    id: str = Field(min_length=1, max_length=128)
    action: str = Field(max_length=8000)
    expected: str | None = Field(default=None, max_length=8000)


class TestCase(BaseModel):
    id: str = Field(min_length=1, max_length=128)
    group: str = Field(max_length=128)
    name: str = Field(min_length=1, max_length=256)
    description: str | None = None
    preconditions: str = Field(max_length=8000)
    steps: list[CaseStep] = Field(max_length=MAX_ROWS)
    expected: str | None = Field(default=None, max_length=8000)
    sheet_index: int | None = Field(default=None, ge=0)
    sheet_name: str | None = Field(default=None, max_length=31)


def _bytes(book) -> bytes:
    stream = BytesIO()
    book.save(stream)
    return stream.getvalue()


def make_demo_workbook() -> bytes:
    book = Workbook()
    cases = book.active
    cases.title = CASE_SHEET
    cases.append(CASE_HEADER)
    steps = book.create_sheet(STEP_SHEET)
    steps.append(STEP_HEADER)
    samples = [
        ("正常流程", "资料完整，开户成功", "开户成功"),
        ("正常流程", "身份验证通过", "进入开户确认"),
        ("异常流程", "必填项缺失", "提示补填必填项"),
        ("异常流程", "证件号重复", "提示该证件已开户"),
        ("边界场景", "证件有效期当天到期", "按有效期边界规则校验"),
        ("边界场景", "姓名达到长度上限", "接受边界长度"),
    ]
    for index, (group, name, expected) in enumerate(samples, 1):
        key = f"CASE-{index:02}"
        cases.append((key, group, name, "进入信用卡开户页面", expected))
        steps.append((key, "1", "填写当前场景的开户资料", "显示已填写的资料"))
        steps.append((key, "2", "提交开户申请", expected))
    book.create_sheet("说明").append(("这是本地联调样例。",))
    return _bytes(book)


def _read_sheet(book, title, header):
    sheet = book[title]
    if sheet.max_row > MAX_ROWS + 1:
        raise ValueError("too many rows")
    rows = sheet.iter_rows(max_col=len(header), values_only=True)
    if next(rows) != header:
        raise ValueError("invalid header")
    return [(number, values) for number, values in enumerate(rows, 2) if any(value is not None for value in values)]


FLAT_HEADERS = {
    "id": {"用例编号", "案例编号", "case_id", "test_case_id"},
    "name": {"案例名称", "用例名称", "测试用例名称", "用例标题", "标题", "title", "name"},
    "description": {"案例描述", "用例描述", "描述", "description"},
    "preconditions": {"前置条件", "前提条件", "preconditions"},
    "steps": {"步骤", "操作步骤", "测试步骤", "操作内容", "steps"},
    "expected": {"预期结果", "预期", "expected", "expected_result"},
    "group": {"场景分组", "场景类型", "用例类型", "分组", "group"},
}


def _read_flat(book, *, standard_only=False):
    layouts = {}
    for sheet_index, sheet in enumerate(book.worksheets):
        for header_row in sheet.iter_rows(max_row=min(sheet.max_row, 20)):
            header = tuple(str(cell.value or "").strip() for cell in header_row)
            if header[:len(STANDARD_CASE_HEADER)] == STANDARD_CASE_HEADER:
                columns = STANDARD_CASE_COLUMNS
            elif standard_only:
                continue
            else:
                columns = {}
                for field, aliases in FLAT_HEADERS.items():
                    hits = [index for index, name in enumerate(header, 1) if name in aliases]
                    if len(hits) == 1:
                        columns[field] = hits[0]
                if not {"id", "name", "preconditions", "steps", "expected"}.issubset(columns):
                    continue
            if sheet.max_row > MAX_ROWS + 20:
                raise ValueError("too many rows")
            layouts[sheet.title] = (sheet_index, header_row[0].row, columns)
            break
    if not layouts:
        raise ValueError("unsupported case workbook")

    cases, case_rows, step_rows = {}, {}, {}
    for sheet_name, (sheet_index, header_number, columns) in layouts.items():
        sheet = book[sheet_name]
        sheet_ids = set()
        for number in range(header_number + 1, sheet.max_row + 1):
            def value(field):
                return str(sheet.cell(number, columns[field]).value if sheet.cell(number, columns[field]).value is not None else "") if field in columns else ""
            key = value("id").strip()
            if not key:
                if not value("name").strip():
                    continue
                sequence = value("sequence").strip()
                if not sequence or sheet.cell(number, columns["sequence"]).data_type == "f":
                    raise ValueError("missing case id or sequence")
                # New-case exports leave the database ID blank. Keep their sequence as a stable editor ID.
                key = f"sequence:{sequence}"
            if key in sheet_ids or sheet.cell(number, columns['id']).data_type == 'f':
                raise ValueError("invalid case id")
            sheet_ids.add(key)
            if len(layouts) > 1:
                key = f"sheet:{sheet_index}:{sha256(key.encode('utf-8')).hexdigest()}"
            steps = [CaseStep(id=str(i), action=line) for i, line in
                     enumerate((line for line in value("steps").splitlines() if line.strip()), 1)]
            cases[key] = TestCase(id=key, name=value("name"), description=value("description"), group=value("group"),
                preconditions=value("preconditions"), expected=value("expected"), steps=steps,
                sheet_index=sheet_index, sheet_name=sheet_name)
            if len(cases) > MAX_ROWS:
                raise ValueError("too many cases")
            case_rows[key] = (sheet_name, number)
            step_rows.update({(key, step.id): number for step in steps})
    book._artifact_flat_layout = {name: columns for name, (_, _, columns) in layouts.items()}
    return book, cases, case_rows, step_rows


def read_workbook(content: bytes, *, standard_only=False):
    book = None
    try:
        with ZipFile(BytesIO(content)) as archive:
            check_zip_members(archive, MAX_EXPANDED_BYTES)
            if sum(entry.file_size for entry in archive.infolist()) > MAX_EXPANDED_BYTES:
                raise ConversationBusinessError("工作簿解压后超过处理上限")
        book = load_workbook(BytesIO(content), keep_links=False)
        if standard_only:
            return _read_flat(book, standard_only=True)
        if (CASE_SHEET not in book.sheetnames or STEP_SHEET not in book.sheetnames or
                tuple(cell.value for cell in book[CASE_SHEET][1][:len(CASE_HEADER)]) != CASE_HEADER):
            return _read_flat(book)
        cases = {}
        case_rows = {}
        for row, (key, group, name, preconditions, expected) in _read_sheet(book, CASE_SHEET, CASE_HEADER):
            case = TestCase(id=key, group=group or "", name=name, preconditions=preconditions or "",
                            expected=expected or "", steps=[], sheet_index=book.sheetnames.index(CASE_SHEET),
                            sheet_name=CASE_SHEET)
            if key in cases:
                raise ValueError("duplicate case id")
            cases[key] = case
            case_rows[key] = row
        step_rows = {}
        for row, (case_id, key, action, expected) in _read_sheet(book, STEP_SHEET, STEP_HEADER):
            step = CaseStep(id=key, action=action or "", expected=expected or "")
            if (case_id, key) in step_rows:
                raise ValueError("duplicate step id")
            step_rows[case_id, key] = row
            cases[case_id].steps.append(step)
    except ConversationBusinessError:
        if book is not None:
            book.close()
        raise
    except Exception as exc:
        if book is not None:
            book.close()
        columns = "、".join(STANDARD_CASE_HEADER)
        raise TestCaseWorkbookFormatError(f"测试用例 Excel 无法读取，请按标准模板核对表头及案例数据。表头顺序为 {columns}") from exc
    return book, cases, case_rows, step_rows


def workbook_detail(artifact, content: bytes) -> dict:
    book, cases, _, _ = read_workbook(content)
    book.close()
    return {
        "artifact_id": artifact.id, "name": artifact.name, "file_type": "xlsx",
        "is_test_case": True, "base_hash": sha256(content).hexdigest(),
        "cases": [case.model_dump() for case in cases.values()],
    }


def _write_text(sheet, row: int, column: int, value: str) -> None:
    cell = sheet.cell(row, column)
    if (cell.value or "") != value:
        cell.value = value
        cell.data_type = "s"


def update_workbook(content: bytes, updated: list[TestCase]) -> bytes:
    book, cases, case_rows, step_rows = read_workbook(content)
    try:
        kept_cases = {}
        kept_steps = {}
        for case in updated:
            if (case.id not in cases or case.id in kept_cases or
                    case.group != cases[case.id].group or not case.name.strip()):
                raise ConversationBusinessError("案例编号、分组或名称无效")
            kept_cases[case.id] = case
            for step in case.steps:
                key = (case.id, step.id)
                if key not in step_rows or key in kept_steps:
                    raise ConversationBusinessError("步骤编号无效")
                kept_steps[key] = step
        flat = getattr(book, '_artifact_flat_layout', None)
        if flat:
            for key, case in kept_cases.items():
                sheet_name, row = case_rows[key]
                sheet = book[sheet_name]
                columns = flat[sheet_name]
                for field in ('name', 'description', 'preconditions', 'expected', 'steps'):
                    if field == 'description' and case.description is None:
                        continue
                    if field in columns:
                        text = '\n'.join(step.action for step in case.steps) if field == 'steps' else getattr(case, field) or ''
                        _write_text(sheet, row, columns[field], text)
            for sheet_name in flat:
                removed_rows = [row for key, (name, row) in case_rows.items() if name == sheet_name and key not in kept_cases]
                for row in sorted(removed_rows, reverse=True):
                    book[sheet_name].delete_rows(row)
            return _bytes(book)
        case_sheet = book[CASE_SHEET]
        step_sheet = book[STEP_SHEET]
        for key, case in kept_cases.items():
            row = case_rows[key]
            _write_text(case_sheet, row, 3, case.name)
            _write_text(case_sheet, row, 4, case.preconditions)
            _write_text(case_sheet, row, 5, case.expected or "")
        for key, step in kept_steps.items():
            row = step_rows[key]
            _write_text(step_sheet, row, 3, step.action)
            _write_text(step_sheet, row, 4, step.expected or "")
        for row in sorted((row for key, row in case_rows.items() if key not in kept_cases), reverse=True):
            case_sheet.delete_rows(row)
        for row in sorted((row for key, row in step_rows.items() if key not in kept_steps), reverse=True):
            step_sheet.delete_rows(row)
        return _bytes(book)
    finally:
        book.close()
