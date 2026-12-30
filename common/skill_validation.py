"""Use the exact standalone rules shipped with the built-in Skill Creator."""
from importlib import import_module

_rules = import_module('applications.chat.builtin_skills.skill-creator.scripts.platform_validation')
parse_definition = _rules.parse_definition
validate_files = _rules.validate_files
read_archive = _rules.read_archive
read_directory = _rules.read_directory
validation_report = _rules.validation_report
rules_markdown = _rules.rules_markdown
safe_relative_path = _rules.safe_relative_path
NAME_RE = _rules.NAME_RE
RESERVED_NAMES = _rules.RESERVED_NAMES
COMPATIBILITY_LIMIT = _rules.COMPATIBILITY_LIMIT
normalize_import_definition = _rules.normalize_import_definition
import_dependency_warnings = _rules.import_dependency_warnings
