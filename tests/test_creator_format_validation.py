"""Single-source format validation and bounded repair, no network/model/Docker required."""
import asyncio
from importlib import import_module
import io
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import zipfile

from common.skill_validation import parse_definition, validate_files, validation_report, rules_markdown
from applications.chat.sandbox.creator_validation import validate_and_repair

RAW = '---\nname: credit-loan-testcase-gen\ndescription: 根据需求生成信贷测试用例。\ncompatibility: ""\n---\n# 执行\n读取需求并生成用例。\n'
BAD = RAW.replace('compatibility: ""', 'compatibility: null')


def archive(raw):
    out = io.BytesIO()
    with zipfile.ZipFile(out, 'w') as package:
        package.writestr('credit-loan-testcase-gen/SKILL.md', raw.encode())
    return out.getvalue()


class FormatTests(unittest.TestCase):
    def test_null_empty_and_types_agree_in_self_check_and_platform(self):
        quick = import_module('applications.chat.builtin_skills.skill-creator.scripts.quick_validate')
        from applications.chat.services.creator_service import inspect_package
        cases = [(RAW, True), (RAW.replace('compatibility: ""\n', ''), True), (BAD, False),
                 (RAW.replace('compatibility: ""', 'compatibility:'), False),
                 (RAW.replace('compatibility: ""', 'compatibility: false'), False),
                 (RAW.replace('compatibility: ""', 'compatibility: []'), False),
                 (RAW.replace('compatibility: ""', 'compatibility: 0'), False),
                 (RAW.replace('compatibility: ""', 'compatibility: ' + 'x' * 5000), True),
                 (RAW.replace('compatibility: ""', 'compatibility: ' + 'x' * 5001), False)]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'skill.zip'
            for raw, valid in cases:
                with self.subTest(raw=raw[:100]):
                    path.write_bytes(archive(raw))
                    self.assertEqual(quick.validate_skill(path)[0], valid)
                    metadata, _, _ = inspect_package(path.read_bytes(), allow_invalid=True)
                    self.assertEqual(not metadata['format_errors'], valid)
                    if valid:
                        parse_definition(raw)
                        inspect_package(path.read_bytes())
                    else:
                        with self.assertRaises(ValueError):
                            parse_definition(raw)
                        with self.assertRaises(ValueError):
                            inspect_package(path.read_bytes())

    def test_required_types_lengths_and_duplicate_yaml_fields(self):
        for raw in (RAW.replace('name: credit-loan-testcase-gen\n', ''),
                    RAW.replace('description: 根据需求生成信贷测试用例。', 'description: null'),
                    RAW.replace('name: credit-loan-testcase-gen', 'name: true'),
                    RAW.replace('name: credit-loan-testcase-gen', 'name: bad--name'),
                    RAW.replace('name: credit-loan-testcase-gen', 'name: ' + 'a' * 65),
                    RAW.replace('compatibility: ""', 'metadata: null'),
                    RAW.replace('compatibility: ""', 'compatibility: ""\ncompatibility: null'),
                    RAW.split('# 执行')[0]):
            with self.subTest(raw=raw[:100]), self.assertRaises(ValueError):
                parse_definition(raw)
        self.assertEqual(parse_definition('\ufeff' + RAW.replace('\n', '\r\n'))[0]['compatibility'], '')

    def test_local_links_must_exist_and_cannot_escape(self):
        with self.assertRaisesRegex(ValueError, '不存在'):
            validate_files({'SKILL.md': (RAW + '\n[资料](references/rules.md)').encode()})
        validate_files({'SKILL.md': (RAW + '\n[资料](references/rules.md)').encode(), 'references/rules.md': b'data'})
        with self.assertRaises(ValueError):
            validate_files({'SKILL.md': (RAW + '\n[资料](../secret)').encode()})

    def test_packager_preserves_invalid_archive_and_includes_initial_evals(self):
        from contextlib import redirect_stdout
        packager = import_module('applications.chat.builtin_skills.skill-creator.scripts.package_skill')
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()):
            skill = Path(tmp) / 'credit-loan-testcase-gen'
            skill.mkdir()
            (skill / 'SKILL.md').write_text(BAD, encoding='utf-8')
            (skill / 'evals').mkdir()
            (skill / 'evals/evals.json').write_text('{}', encoding='utf-8')
            path = packager.package_skill(skill, Path(tmp) / 'output')
            self.assertTrue(path.is_file())
            self.assertFalse(validation_report(path)['format_valid'])
            self.assertIn('compatibility', path.with_suffix('.validation.json').read_text(encoding='utf-8'))
            with zipfile.ZipFile(path) as package:
                self.assertIn('credit-loan-testcase-gen/evals/evals.json', package.namelist())

    def test_builder_reads_the_same_rules_and_attachment_limit(self):
        from common.skill_resource_limits import MAX_SKILL_UPLOAD_FILES
        from common import skill_validation
        from applications.wrq.agent.services.skill_package_builder import SkillPackageBuilder, SkillPackageError
        self.assertEqual(skill_validation._rules.MAX_FILES, MAX_SKILL_UPLOAD_FILES + 1)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            builder = SkillPackageBuilder(root)
            (root / 'SKILL.md').write_text(BAD, encoding='utf-8')
            with self.assertRaises(SkillPackageError) as exc:
                builder._validate_directory(root, 'credit-loan-testcase-gen')
            self.assertIn('compatibility', exc.exception.report.errors[0].reason)
            (root / 'SKILL.md').write_text(RAW, encoding='utf-8')
            builder._validate_directory(root, 'credit-loan-testcase-gen')

    def test_skill_filename_normalization_matches_platform_import(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'skill.zip'
            with zipfile.ZipFile(path, 'w') as package:
                package.writestr('root/skill.md', RAW)
            self.assertTrue(validation_report(path)['format_valid'])
            with zipfile.ZipFile(path, 'a') as package:
                package.writestr('root/nested/skill.md', RAW)
            self.assertFalse(validation_report(path)['format_valid'])

    def test_docs_and_offline_sandbox_use_platform_rules_without_image_rebuild(self):
        from applications.chat.services.creator_service import stage_creator
        from applications.chat.services.creator_storage import BUILTIN_ROOT, builtin_info
        self.assertIn(rules_markdown(), (BUILTIN_ROOT / 'SKILL.md').read_text(encoding='utf-8'))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            stage_creator({'mode': 'create', 'creator_version': builtin_info()['version']}, root)
            package = root / 'bad.zip'
            package.write_bytes(archive(BAD))
            script = root / 'system_skills/skill-creator/scripts/quick_validate.py'
            # -S excludes all installed site-packages, as in an older offline sandbox.
            result = subprocess.run([sys.executable, '-S', str(script), str(package)], capture_output=True, timeout=30)
            self.assertEqual(result.returncode, 1)
            self.assertIn(b'compatibility', result.stdout)
            self.assertNotIn(b'ModuleNotFoundError', result.stderr)


class RepairTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / 'skill.zip'
        self.events, self.prompts = [], []

    async def asyncTearDown(self):
        self.tmp.cleanup()

    async def run_check(self, repair):
        return await validate_and_repair(self.path, repair, self.events.append, validator=validation_report)

    async def test_valid_package_never_invokes_repair(self):
        self.path.write_bytes(archive(RAW))
        async def repair(prompt):
            self.fail('valid packages must not invoke AI repair')
        result = await self.run_check(repair)
        self.assertTrue(result['format_valid'])
        self.assertEqual(result['repair_attempts'], 0)

    async def test_program_passes_real_error_and_rechecks_corrected_zip(self):
        self.path.write_bytes(archive(BAD))
        async def repair(prompt):
            self.prompts.append(prompt)
            self.assertIn('compatibility', prompt)
            self.assertIn('null', prompt)
            self.path.write_bytes(archive(RAW))
        result = await self.run_check(repair)
        self.assertTrue(result['format_valid'])
        self.assertEqual(result['repair_attempts'], 1)
        self.assertEqual(len(self.events), 2)

    async def test_two_repairs_are_the_limit_and_failed_files_remain(self):
        data = archive(BAD)
        self.path.write_bytes(data)
        async def repair(prompt):
            self.prompts.append(prompt)
        result = await self.run_check(repair)
        self.assertFalse(result['format_valid'])
        self.assertEqual(result['repair_attempts'], 2)
        self.assertEqual(len(self.prompts), 2)
        self.assertEqual(len(self.events), 3)
        self.assertEqual(self.path.read_bytes(), data)

    async def test_deleted_zip_is_restored_after_each_repair(self):
        data = archive(BAD)
        self.path.write_bytes(data)
        async def repair(prompt):
            self.path.unlink()
        result = await self.run_check(repair)
        self.assertFalse(result['format_valid'])
        self.assertEqual(self.path.read_bytes(), data)

    async def test_runtime_error_preserves_original_and_partial_repair(self):
        data = archive(BAD)
        self.path.write_bytes(data)
        async def repair(prompt):
            self.path.write_bytes(b'partial ZIP')
            raise RuntimeError('sandbox interrupted')
        with self.assertRaisesRegex(RuntimeError, 'interrupted'):
            await self.run_check(repair)
        self.assertEqual(self.path.read_bytes(), data)
        self.assertEqual(self.path.with_name('skill-repair-interrupted.zip').read_bytes(), b'partial ZIP')

    async def test_discussion_without_zip_does_not_trigger_repair(self):
        async def repair(prompt):
            self.fail('no package')
        self.assertIsNone(await self.run_check(repair))
