"""Regression checks for scanner findings; isolated files, no live databases/models."""
import importlib
import importlib.util
import asyncio
from contextlib import closing
from io import BytesIO
import os
import json
import re
import secrets
import threading
from functools import partial
from http.client import HTTPConnection
from http.server import HTTPServer
from pathlib import Path
import stat
import ssl
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch
from types import ModuleType, SimpleNamespace
from zipfile import ZipFile, ZipInfo

from common.archive_security import check_zip_members
from common.shell_utils import ShellUtils
from services.bootstrap_credentials import admin_credentials
from applications.conversation.exceptions import ConversationBusinessError
from applications.conversation.services.artifact_ooxml import check_package, xml_root
from applications.conversation.services.artifact_workbook import read_workbook
from applications.knowledge_base.processing.markdown_conversion import validate_document

ROOT = Path(__file__).resolve().parents[1]
CREATOR = ROOT / 'applications/chat/builtin_skills/skill-creator'
utils = importlib.import_module('applications.chat.builtin_skills.skill-creator.scripts.utils')


def zip_bytes(entries):
    stream = BytesIO()
    with ZipFile(stream, 'w') as archive:
        for name, data in entries:
            archive.writestr(name, data)
    return stream.getvalue()


class ArchiveSecurityTests(unittest.TestCase):
    def test_rejects_cross_platform_traversal_and_duplicate_parts(self):
        for name in ['../outside.txt', '/outside.txt', 'C:/outside.txt', 'a\\..\\b', 'a/../b', 'a//b', 'file:stream']:
            with self.subTest(name=name), ZipFile(BytesIO(zip_bytes([(name, b'bad')]))) as archive:
                with self.assertRaises(ValueError):
                    check_zip_members(archive)
        with ZipFile(BytesIO(zip_bytes([('A.xml', b'a'), ('a.xml', b'b')]))) as archive:
            with self.assertRaises(ValueError):
                check_zip_members(archive)

    def test_rejects_symlink_and_expansion_limits(self):
        link = ZipInfo('linked.xml')
        link.create_system = 3
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        with ZipFile(BytesIO(zip_bytes([(link, b'/outside')]))) as archive:
            with self.assertRaises(ValueError):
                check_zip_members(archive)
        with ZipFile(BytesIO(zip_bytes([('data.xml', b'123456')]))) as archive:
            with self.assertRaises(ValueError):
                check_zip_members(archive, max_bytes=5)
        with ZipFile(BytesIO(zip_bytes([('a', b''), ('b', b'')]))) as archive:
            with self.assertRaises(ValueError):
                check_zip_members(archive, max_members=1)

    def test_office_entry_points_reject_unsafe_packages(self):
        data = zip_bytes([('[Content_Types].xml', b'xml'), ('xl/workbook.xml', b'xml'), ('../escape', b'bad')])
        for method in (check_package, read_workbook):
            with self.subTest(method=method.__name__), self.assertRaises(ConversationBusinessError):
                method(data)
        with self.assertRaises(ValueError):
            validate_document(data, 'book.xlsx')

    def test_real_workbook_still_reads(self):
        from openpyxl import Workbook
        from applications.conversation.services.artifact_spreadsheet import sheet_metadata
        stream = BytesIO()
        book = Workbook()
        book.active.append(['name', 'value'])
        book.active.append(['sample', 42])
        book.save(stream)
        book.close()
        data = stream.getvalue()
        check_package(data)
        validate_document(data, 'sample.xlsx')
        self.assertTrue(sheet_metadata(data))

    def test_xml_entities_are_not_expanded(self):
        root = xml_root(b'<!DOCTYPE x [<!ENTITY xxe SYSTEM "file:///not-to-be-read">]><x>&xxe;</x>')
        self.assertIsNone(root.text)


class CredentialAndCommandTests(unittest.TestCase):
    def test_mysql_tls_verifies_server_without_private_ca(self):
        from configure import PROJECT_CONFIG
        config = PROJECT_CONFIG.model_copy(deep=True)
        with tempfile.TemporaryDirectory() as directory:
            config.DATABASE_SSL_ENABLED = True
            config.DATABASE_SSL_CA = ''
            config.OUTPUT_LOGS_DIR = config.OUTPUT_UPLOAD_DIR = config.OUTPUT_DATAGRAM_DIR = directory
            config.assemble_connection_urls()
            settings = config.DATABASE_CONNECTIONS['default']['credentials']['ssl']
            self.assertEqual(settings.verify_mode, ssl.CERT_REQUIRED)
            self.assertTrue(settings.check_hostname)
            from applications.wrq.database import wrq_connections
            copied = wrq_connections(config.DATABASE_CONNECTIONS)
            self.assertIs(copied['default']['credentials']['ssl'], settings)
            self.assertIs(config.model_copy(deep=True).DATABASE_CONNECTIONS['default']['credentials']['ssl'], settings)
            # Verify the actual connector preserves hostname checks, not just
            # the input config. No connection or network request is made.
            import asyncmy
            async def driver_context():
                connector = asyncmy.Connection(host='localhost', ssl=settings)
                return connector._create_ssl_ctx(settings)
            actual = asyncio.run(driver_context())
            self.assertIs(actual, settings)
            self.assertTrue(actual.check_hostname)

    def test_bootstrap_requires_operator_secret(self):
        with patch.dict(os.environ, {}, clear=True), self.assertRaises(RuntimeError):
            admin_credentials()
        with patch.dict(os.environ, {'PLATFORM_ADMIN_PASSWORD': 'short'}, clear=True), self.assertRaises(RuntimeError):
            admin_credentials()
        generated_password = secrets.token_urlsafe(24)
        with patch.dict(os.environ, {'PLATFORM_ADMIN_USERNAME': 'operator', 'PLATFORM_ADMIN_PASSWORD': generated_password}, clear=True):
            self.assertEqual(admin_credentials(), ('operator', generated_password))

    def test_shell_metacharacters_remain_literal_arguments(self):
        marker = 'literal & echo not-a-shell-command; $(ignored)'
        result = ShellUtils.execute_command([sys.executable, '-c', 'import sys;print(sys.argv[1])', marker])
        self.assertEqual(result.strip(), marker)

    def test_rejects_batch_execution_and_process_injection(self):
        with self.assertRaises(ValueError):
            ShellUtils.execute_command(['unsafe.cmd', 'arg'])
        for app, pid in [('worker.exe & other', None), (None, '3 & other'), ('*.exe', None)]:
            with self.subTest(app=app, pid=pid), self.assertRaises(ValueError):
                ShellUtils.kill_application(app=app, pid=pid)
        for port in ['80 | command', -1, 65536, True]:
            with self.subTest(port=port), self.assertRaises(ValueError):
                ShellUtils.find_process_by_port(port)

    def test_netstat_filter_does_not_match_other_ports(self):
        with patch.object(ShellUtils, 'execute_command', return_value='TCP  host:80  remote:1  1\nTCP  host:8080  remote:2  2') as call:
            self.assertEqual(ShellUtils.find_process_by_port(80), 'TCP  host:80  remote:1  1')
            call.assert_called_once_with(['netstat', '-ano'])


class CreatorSecurityTests(unittest.TestCase):
    def test_packaging_inside_source_excludes_previous_output(self):
        module = importlib.import_module('applications.chat.builtin_skills.skill-creator.scripts.package_skill')
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'sample-skill'
            source.mkdir()
            (source / 'SKILL.md').write_text('---\nname: sample-skill\ndescription: Test\n---\n\n# Instructions\nDo the task.\n', encoding='utf-8')
            first = module.package_skill(source, source)
            self.assertIsNotNone(first)
            second = module.package_skill(source, source)
            self.assertEqual(first, second)
            with ZipFile(second) as archive:
                self.assertEqual(archive.namelist(), ['sample-skill/SKILL.md'])
            self.assertTrue(json.loads(second.with_suffix('.validation.json').read_text(encoding='utf-8'))['format_valid'])

    def test_previous_large_output_does_not_invalidate_new_package(self):
        module = importlib.import_module('applications.chat.builtin_skills.skill-creator.scripts.package_skill')
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'sample-skill'
            source.mkdir()
            (source / 'SKILL.md').write_text('---\nname: sample-skill\ndescription: Test\n---\n\n# Instructions\nDo the task.\n', encoding='utf-8')
            # A prior archive is an output, not an input attachment.
            with (source / 'sample-skill.skill').open('wb') as previous:
                previous.truncate(51 * 1024 * 1024)
            result = module.package_skill(source, source)
            self.assertIsNotNone(result)
            self.assertTrue(json.loads(result.with_suffix('.validation.json').read_text(encoding='utf-8'))['format_valid'])

    def test_skill_names_cannot_escape_command_directory(self):
        for name in ['../outside', '/tmp/out', 'C:\\out', 'name\nother', 'UPPER', 'a' * 65, '']:
            with self.subTest(name=name), self.assertRaises(ValueError):
                utils.validate_skill_name(name)
        self.assertEqual(utils.validate_skill_name('credit-loan-tests'), 'credit-loan-tests')

    def test_platform_archive_validation_rejects_unsafe_member(self):
        from common.skill_validation import read_archive
        for name in ['../outside.txt', 'C:/outside.txt', 'a\\b']:
            data = zip_bytes([('SKILL.md', b'definition'), (name.replace('\\', '/'), b'bad')])
            if '\\' in name:
                data = data.replace(name.replace('\\', '/').encode(), name.encode())
            with self.subTest(name=name), self.assertRaises(ValueError):
                read_archive(data)

    def test_review_json_cannot_break_out_of_script(self):
        spec = importlib.util.spec_from_file_location('security_review', CREATOR / 'eval-viewer/generate_review.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        attack = '</script><script>alert(1)</script>'
        html = module.generate_html([], attack, {})
        self.assertNotIn(attack, html)
        self.assertIn('\\u003c/script\\u003e', html)
        embedded = re.search(r'const EMBEDDED_DATA = (.*);', html)
        self.assertEqual(json.loads(embedded.group(1))['skill_name'], attack)

    def test_local_review_feedback_keeps_working_and_rejects_foreign_origin(self):
        spec = importlib.util.spec_from_file_location('security_review_http', CREATOR / 'eval-viewer/generate_review.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            feedback = root / 'feedback.json'
            server = HTTPServer(('127.0.0.1', 0), partial(module.ReviewHandler, root, 'sample', feedback, {}, None))
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            connection = HTTPConnection('127.0.0.1', server.server_port, timeout=5)
            try:
                data = json.dumps({'reviews': {'sample': '审核意见'}}).encode()
                origin = f'http://127.0.0.1:{server.server_port}'
                connection.request('POST', '/api/feedback', data, headers={'Origin': origin, 'Content-Type': 'application/json'})
                response = connection.getresponse()
                self.assertEqual(response.status, 200)
                response.read()
                self.assertEqual(json.loads(feedback.read_text()), json.loads(data))
                connection.request('POST', '/api/feedback', data, headers={'Origin': 'https://foreign.invalid'})
                response = connection.getresponse()
                self.assertEqual(response.status, 403)
                response.read()
                connection.request('GET', '/', headers={'Host': 'foreign.invalid'})
                response = connection.getresponse()
                self.assertEqual(response.status, 403)
                response.read()
                connection.request('GET', '/')
                response = connection.getresponse()
                self.assertEqual(response.status, 200)
                response.read()
            finally:
                connection.close()
                server.shutdown()
                server.server_close()
                worker.join(timeout=5)

    def test_normal_debug_download_preserves_filename_and_content(self):
        spec = importlib.util.spec_from_file_location('security_debug_download', ROOT / 'applications/zhaoyunlong/sandbox/call_online_debug.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        response = BytesIO(b'generated content')
        response.headers = {'Content-Type': 'application/octet-stream'}
        with tempfile.TemporaryDirectory() as directory, patch.object(module, 'urlopen', return_value=response):
            files = module._download_documents(base_url='http://localhost', token='local-test', run_id='run-123',
                completed_run={'documents': [{'filename': '测试产物.txt', 'download_url': '/realtime-test-case-gen/download'}]}, output_dir=Path(directory))
            self.assertEqual(files[0].name, 'run-123_测试产物.txt')
            self.assertEqual(files[0].read_bytes(), b'generated content')

    def test_download_rejects_run_id_before_network(self):
        spec = importlib.util.spec_from_file_location('security_debug', ROOT / 'applications/zhaoyunlong/sandbox/call_online_debug.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        with tempfile.TemporaryDirectory() as directory, patch.object(module, 'urlopen') as request:
            with self.assertRaises(ValueError):
                module._download_documents(base_url='http://localhost', token='local-test', run_id='../escape',
                    completed_run={'documents': [{'filename': 'out.txt', 'download_url': '/download'}]}, output_dir=Path(directory))
            request.assert_not_called()


class LocalMigrationSecurityTests(unittest.TestCase):
    def test_fixed_ddl_remains_idempotent_on_explicit_local_database(self):
        import sqlite3
        from examples.local_knowledge_migration import migrate_local_jobs
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'local.sqlite3'
            with closing(sqlite3.connect(path)) as connection, connection:
                connection.execute('CREATE TABLE keenrobot_documents (id INTEGER, status TEXT, is_deleted INTEGER)')
                connection.execute('INSERT INTO keenrobot_documents VALUES (?, ?, ?)', (1, 'failed', 1))
            migrate_local_jobs(path)
            migrate_local_jobs(path)
            with closing(sqlite3.connect(path)) as connection:
                self.assertEqual(connection.execute('SELECT status, deletion_retryable FROM keenrobot_documents').fetchone(), ('delete_failed', 0))


class ExistingAccountCompatibilityTests(unittest.IsolatedAsyncioTestCase):
    async def test_application_startup_with_existing_users_needs_no_initial_password(self):
        from applications.user.services import init_data
        query = Mock()
        query.count = AsyncMock(return_value=3)
        with patch.dict(os.environ, {}, clear=True), patch.object(init_data.User, 'filter', return_value=query), \
                patch.object(init_data.User, 'create', new=AsyncMock()) as create, \
                patch.object(init_data, 'admin_credentials') as credentials:
            await init_data.init_database_user()
            credentials.assert_not_called()
            create.assert_not_awaited()

    async def test_admin_script_does_not_reset_existing_password_without_explicit_flag(self):
        spec = importlib.util.spec_from_file_location('security_init_admin', ROOT / 'services/scripts/init_admin.py')
        module = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {'_bootstrap': ModuleType('_bootstrap')}):
            spec.loader.exec_module(module)
        existing_hash = secrets.token_hex(32)
        account = SimpleNamespace(password=existing_hash, is_active=True, is_superuser=True, save=AsyncMock())
        with patch.dict(os.environ, {'PLATFORM_ADMIN_PASSWORD': secrets.token_urlsafe(24)}, clear=True), \
                patch.object(module.Tortoise, 'init', new=AsyncMock()), \
                patch.object(module.Tortoise, 'close_connections', new=AsyncMock()) as close, \
                patch.object(module.User, 'get_or_none', new=AsyncMock(return_value=account)):
            await module.init_admin()
            self.assertEqual(account.password, existing_hash)
            account.save.assert_not_awaited()
            close.assert_awaited_once()
