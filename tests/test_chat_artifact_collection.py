import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from openpyxl import Workbook
from tortoise import Tortoise

from applications.chat.services import execution
from applications.user.models.user_model import User


def write_manifest(directory, **types):
    (directory / '_artifacts.json').write_text(json.dumps({
        'artifacts': [{'file_name': name, 'type': kind} for name, kind in types.items()],
    }), encoding='utf-8')


class ChatArtifactMountPermissionTests(unittest.TestCase):
    def test_group_can_read_a_private_shared_artifact_without_world_access(self):
        before = SimpleNamespace(st_uid=0, st_gid=0, st_mode=0o100640, st_dev=42, st_ino=7)
        after = SimpleNamespace(**{**vars(before), 'st_gid': execution.SANDBOX_GID})
        self.assertFalse(execution._sandbox_can_read(before))

        with TemporaryDirectory() as directory:
            source = Path(directory) / 'report.xlsx'
            source.write_bytes(b'report')
            with (
                patch.object(execution.os, 'geteuid', return_value=0),
                patch.object(execution.os, 'fstat', side_effect=[before, after]),
                patch.object(execution.os, 'fchown') as change_group,
                patch.object(execution.os, 'fchmod') as change_mode,
            ):
                self.assertTrue(execution._grant_artifact_group_read(source, before))
            change_group.assert_called_once()
            self.assertEqual(change_group.call_args.args[1:], (-1, execution.SANDBOX_GID))
            change_mode.assert_not_called()

    def test_non_root_archive_ownership_is_not_changed(self):
        info = SimpleNamespace(st_uid=1234)
        with patch.object(execution.os, 'geteuid', return_value=0):
            self.assertFalse(execution._grant_artifact_group_read(Path('/unused'), info))


class ChatArtifactClassificationTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def workbook(self, name, header):
        path = self.root / name
        book = Workbook()
        book.active.append(header)
        book.active.append(['CASE-1', 1, '验证案例'])
        book.save(path)
        book.close()
        return path

    def test_named_logs_are_ordinary_even_when_model_marks_them_as_cases(self):
        for name in ('全量功能测试案例_verify.txt', '测试用例.md', '案例校验.json', 'test-case.csv', '用例.xls'):
            path = self.root / name
            path.write_text('verification output', encoding='utf-8')
            for declared in (None, 'test_case', 'other'):
                with self.subTest(name=name, declared=declared), patch.object(execution, 'read_workbook') as read:
                    self.assertEqual(execution._generated_artifact_kind(path, declared), 'other')
                    read.assert_not_called()

    def test_ordinary_xlsx_is_not_checked_against_case_headers(self):
        path = self.workbook('贷款统计.xlsx', ['业务日期', '金额'])
        for declared in (None, 'test_case', 'other'):
            with self.subTest(declared=declared), patch.object(execution, 'read_workbook') as read:
                self.assertEqual(execution._generated_artifact_kind(path, declared), 'other')
                read.assert_not_called()

    def test_broader_case_names_and_uppercase_extensions_are_checked(self):
        for name in ('信贷测试用例.xlsx', '信贷测试案例.xlsx', '信贷用例.xlsx', '信贷案例.xlsx',
                     'loan_TEST_CASES.XLSX', 'loan-test-case.xlsx'):
            path = self.workbook(name, execution.STANDARD_CASE_HEADER)
            for declared in (None, 'test_case', 'other'):
                with self.subTest(name=name, declared=declared):
                    self.assertEqual(execution._generated_artifact_kind(path, declared), 'test_case')

    def test_case_named_xlsx_with_wrong_headers_is_rejected_regardless_of_manifest(self):
        from applications.conversation.exceptions import ConversationBusinessError
        path = self.workbook('信贷案例.xlsx', ['自定义列', '其他列'])
        for declared in (None, 'test_case', 'other'):
            with self.subTest(declared=declared), self.assertRaises(ConversationBusinessError) as exc:
                execution._generated_artifact_kind(path, declared)
            self.assertIn(path.name, str(exc.exception))


class ChatArtifactCollectionTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.output = Path(temporary.name) / 'output'
        self.output.mkdir()

    def test_collects_root_and_nested_files_with_scoped_manifest_types(self):
        project = self.output / '项目'
        nested = project / '测试'
        nested.mkdir(parents=True)
        (self.output / 'summary.md').touch()
        (project / 'summary.md').touch()
        (nested / 'cases.xlsx').touch()
        (project / 'legacy.xlsx').touch()
        write_manifest(self.output, **{
            'summary.md': 'other', '项目/测试/cases.xlsx': 'test_case', 'legacy.xlsx': 'other',
        })
        write_manifest(project, **{'summary.md': 'other', '测试/cases.xlsx': 'other'})

        self.assertEqual(dict(execution._collect_artifact_files(self.output)), {
            self.output / 'summary.md': 'other',
            project / 'summary.md': 'other',
            nested / 'cases.xlsx': 'test_case',
            project / 'legacy.xlsx': 'other',
        })

    def test_skips_file_and_directory_symlinks(self):
        external = self.output.parent / 'external'
        external.mkdir()
        file = external / 'outside.md'
        file.touch()
        try:
            (self.output / 'linked.md').symlink_to(file)
            (self.output / 'linked-dir').symlink_to(external, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest('Symlink creation unavailable')
        self.assertEqual(execution._collect_artifact_files(self.output), [])

    def test_enforces_one_file_count_limit_across_directories(self):
        project = self.output / 'project'
        project.mkdir()
        for number in range(19):
            (project / f'{number}.md').touch()
        (self.output / 'summary.md').touch()
        self.assertEqual(len(execution._collect_artifact_files(self.output)), 20)
        (project / 'extra.md').touch()
        with self.assertRaises(RuntimeError):
            execution._collect_artifact_files(self.output)

    def test_rejects_oversized_nested_file(self):
        project = self.output / 'project'
        project.mkdir()
        with (project / 'large.xlsx').open('wb') as file:
            file.truncate(20 * 1024 * 1024 + 1)
        with self.assertRaises(RuntimeError):
            execution._collect_artifact_files(self.output)


class ChatGeneratedArtifactTests(unittest.IsolatedAsyncioTestCase):
    async def test_completed_task_saves_nested_workbook_and_markdown(self):
        await Tortoise.init(db_url='sqlite://:memory:', modules={'models': [
            'applications.chat.models.chat_model', 'applications.user.models.user_model',
            'applications.chat.models.creator_model',
        ]})
        self.addAsyncCleanup(Tortoise.close_connections)
        await Tortoise.generate_schemas()
        user = await User.create(username='tester', alias='Tester', email='qa@example.test', password='unused')
        conversation = await execution.ChatConversation.create(user=user)
        message = await execution.ChatMessage.create(
            conversation=conversation, generation=1, role='assistant',
        )
        task = await execution.ChatTask.create(
            conversation=conversation, generation=1, user_message_id=100, assistant_message_id=message.id,
        )

        def write_sandbox_output(name, sandbox, input_dir, output_dir, environment):
            project = output_dir / '项目'
            project.mkdir()
            workbook = Workbook()
            workbook.active.append(execution.STANDARD_CASE_HEADER)
            workbook.active.append(['CASE-1', 1, '验证案例'])
            workbook.save(project / '测试用例.xlsx')
            workbook.close()
            (project / '测试用例.md').write_text('测试说明', encoding='utf-8')
            (project / '测试案例_verify.txt').write_text('headers verified', encoding='utf-8')
            write_manifest(project, **{'测试用例.xlsx': 'test_case', '测试用例.md': 'other'})
            return []

        with TemporaryDirectory() as directory:
            saved = Path(directory) / 'saved'
            stderr = asyncio.StreamReader()
            stderr.feed_eof()
            with (
                patch.object(execution.PROJECT_CONFIG, 'OUTPUT_DATAGRAM_DIR', directory),
                patch.object(execution, 'artifact_root', return_value=saved),
                patch.object(execution, 'build_request', new=AsyncMock(return_value=({'skills': []}, []))),
                patch.object(execution, 'health', return_value=[]),
                patch.object(execution, 'sandbox_model_environment', return_value={
                    'OPENAI_MODEL': 'test', 'OPENAI_BASE_URL': 'http://gateway.test/v1'}),
                patch.object(execution, 'stage_attachments', new=AsyncMock(return_value=[])),
                patch.object(execution, 'history_store', return_value=Mock(read=Mock(return_value=[]))),
                patch.object(execution, 'sandbox_command', side_effect=write_sandbox_output),
                patch.object(execution.SandboxSession, 'exit_code', new=AsyncMock(return_value=0)),
                patch.object(execution.SandboxSession, 'follow', new=AsyncMock(return_value=Mock(
                    pid=100, stderr=stderr, returncode=0, wait=AsyncMock(return_value=0),
                ))),
                patch.object(execution, '_watch_cancel', new=AsyncMock()),
                patch.object(execution, '_read_events', new=AsyncMock(return_value='生成成功')),
                patch.object(execution, '_remove_container', new=AsyncMock(return_value=True)),
                patch.object(execution, 'write_history_events', new=AsyncMock()),
                patch.object(execution, 'schedule_history'),
                patch('applications.conversation.services.artifact_case_groups.prepare_generated_case_groups',
                      new=AsyncMock()) as prepare_groups,
            ):
                await execution.execute_task(task.id)
            await task.refresh_from_db()
            self.assertEqual(task.status, 'success', task.error)
            self.assertEqual((task.actual_model, task.model_route, task.fallback_count, task.fallback_reason),
                             ('test', 'ccr', 0, None))
            await message.refresh_from_db()
            self.assertTrue(message.unread)
            artifacts = {artifact.file_name: artifact for artifact in
                         await execution.ChatArtifact.filter(task_id=task.id)}
            self.assertEqual({name: artifact.artifact_type for name, artifact in artifacts.items()},
                             {'测试用例.xlsx': 'test_case', '测试用例.md': 'other', '测试案例_verify.txt': 'other'})
            self.assertTrue(all((saved / artifact.storage_key).is_file() for artifact in artifacts.values()))
            prepare_groups.assert_awaited_once_with(artifacts['测试用例.xlsx'].id)
