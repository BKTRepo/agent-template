"""External metadata adaptation preserves content while canonical validation stays strict."""
import unittest
import yaml
from pydantic import ValidationError
from common.skill_validation import (COMPATIBILITY_LIMIT, normalize_import_definition,
                                     parse_definition, import_dependency_warnings)
from applications.wrq.agent.schemas.agent_schema import DeveloperSkillForm, SkillPolishFields
from applications.wrq.agent.schemas.skill_package_schema import SkillPackageSource, SkillDeveloperForm


def definition(value):
    return '---\nname: external-skill\ndescription: External skill\ncompatibility: ' + value + '\n---\n# Steps\nKeep these instructions.\n'


class CompatibilityTests(unittest.TestCase):
    def test_structured_values_preserve_nested_information(self):
        for value in ('{tools: "Read, Bash", scripts: [scripts/a.py], requirements: {python: "3.12", network: false}}',
                      '[Python, {libraries: [openpyxl, pandas]}]'):
            raw = definition(value)
            normalized, header, body, warnings, original = normalize_import_definition(raw)
            self.assertEqual(yaml.safe_load(header['compatibility']), original)
            self.assertEqual(parse_definition(normalized)[0]['compatibility'], header['compatibility'])
            self.assertEqual(body, '# Steps\nKeep these instructions.')
            self.assertTrue(warnings)
            with self.assertRaises(ValueError):
                parse_definition(raw)

    def test_optional_values_and_existing_strings(self):
        raw = definition('"Python 3"')
        normalized, header, _, warnings, _ = normalize_import_definition(raw)
        self.assertEqual(normalized, raw)
        self.assertEqual(header['compatibility'], 'Python 3')
        self.assertEqual(warnings, [])
        self.assertEqual(normalize_import_definition(definition('null'))[1]['compatibility'], '')
        missing = definition('""').replace('compatibility: ""\n', '')
        self.assertNotIn('compatibility', normalize_import_definition(missing)[1])

    def test_all_internal_contracts_share_5000_character_limit(self):
        self.assertEqual(COMPATIBILITY_LIMIT, 5000)
        for size in (501, 5000):
            text = '字' * size
            parse_definition(definition(text))
            for model in (SkillPolishFields, SkillPackageSource, SkillDeveloperForm):
                self.assertEqual(model(compatibility=text).compatibility, text)
            form = DeveloperSkillForm(name='Demo', class_id=1, description='D', instructions='I',
                                      resource_usage='R', compatibility=text)
            self.assertEqual(form.compatibility, text)
        for model in (SkillPolishFields, SkillPackageSource, SkillDeveloperForm):
            with self.assertRaises(ValidationError):
                model(compatibility='字' * 5001)
        with self.assertRaises(ValueError):
            normalize_import_definition(definition('字' * 5001))

    def test_other_validation_is_not_weakened(self):
        for raw in (definition('true'), definition('12'), definition('""').replace('description: External skill', 'description: null'),
                    definition('{}').replace('name: external-skill', 'name: ../../bad'),
                    definition('{x: &a foo, y: *a}'), definition('{x: one, x: two}')):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                normalize_import_definition(raw)

    def test_missing_files_and_external_requirements_are_explicit(self):
        warnings = import_dependency_warnings({'tools': ['Bash'], 'scripts': ['scripts/a.py', '../external.py'],
            'references': ['Reference/guide.md'], 'requirements': '本地完整工程'}, {'scripts/a.py'})
        self.assertTrue(any('Reference/guide.md' in item for item in warnings))
        self.assertTrue(any('../external.py' in item for item in warnings))
        self.assertFalse(any('缺少' in item and 'scripts/a.py' in item for item in warnings))
        self.assertTrue(any('不会因导入自动授权' in item for item in warnings))
        normalized = yaml.safe_dump({'scripts': ['scripts/missing.py'], 'requirements': '本地工程'}, allow_unicode=True)
        self.assertEqual(import_dependency_warnings(normalized, set()),
                         import_dependency_warnings(yaml.safe_load(normalized), set()))
