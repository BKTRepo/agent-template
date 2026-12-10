"""Parse Skill frontmatter and keep imported definitions editable without losing metadata."""
import re
import yaml
from .developer_skill_crud import DeveloperError


def parse_definition(raw):
    from common.skill_validation import parse_definition as parse
    try:
        return parse(raw)
    except ValueError as exc:
        raise DeveloperError(str(exc)) from exc


def sync_definition(raw, data, technical_name, *, version=None):
    header, _ = parse_definition(raw)
    header.update(name=technical_name, description=data.description, compatibility=data.compatibility or "")
    metadata = header.get("metadata")
    metadata = dict(metadata) if isinstance(metadata, dict) else {}
    metadata.update(version=version or "-", display_name=data.name, skill_class_id=data.class_id, application_paso=data.effective_application_paso)
    header["metadata"] = metadata
    # 资源区由构建器重新生成，编辑正文时也剔除旧的自动生成区。
    body = re.sub(r"<!-- platform-resources:start -->.*?<!-- platform-resources:end -->", "", data.instructions, flags=re.S).strip()
    return "---\n" + yaml.safe_dump(header, allow_unicode=True, sort_keys=False) + "---\n\n" + body + "\n"
