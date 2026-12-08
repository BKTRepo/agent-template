ALTER TABLE keenrobot_skill_versions
    ADD COLUMN change_source VARCHAR(32) NULL
        COMMENT '修订来源：platform/local_import/skill_creator；NULL为历史未记录',
    ADD COLUMN package_file_count INT UNSIGNED NULL
        COMMENT '本版构建包文件总数，包含SKILL.md，不包含目录';
