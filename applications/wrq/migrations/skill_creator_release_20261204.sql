-- Skill Creator release migration, 2026-12-04, creation-only scope.
-- Select the target business database before executing the complete script.
-- Creates only chat_user_questions and skill_creator_packages.
-- Adds two chat_conversations fields and seven chat_tasks fields if absent.
-- No evaluation/optimization models, tables or automatic deletion migration.
SELECT DATABASE() AS target_database, VERSION() AS database_version;

CREATE TABLE IF NOT EXISTS `chat_user_questions` (
    `id` VARCHAR(32) NOT NULL PRIMARY KEY,
    `task_id` BIGINT NOT NULL,
    `user_id` BIGINT NOT NULL,
    `tool_use_id` VARCHAR(128) NOT NULL,
    `questions` JSON NOT NULL,
    `answers` JSON,
    `attachment_refs` JSON,
    `status` VARCHAR(16) NOT NULL DEFAULT 'pending',
    `execution_epoch` INT NOT NULL DEFAULT 0,
    `created_at` DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    `submitted_at` DATETIME(6),
    `delivered_at` DATETIME(6),
    `expires_at` DATETIME(6) NOT NULL,
    UNIQUE KEY `uid_chat_user_q_task_id_6a67b6` (`task_id`, `tool_use_id`),
    KEY `idx_chat_user_q_task_id_7bc8b5` (`task_id`),
    KEY `idx_chat_user_q_user_id_65c97e` (`user_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
CREATE TABLE IF NOT EXISTS `skill_creator_packages` (
    `id` VARCHAR(32) NOT NULL PRIMARY KEY,
    `owner_user_id` BIGINT NOT NULL,
    `source_task_id` BIGINT NOT NULL,
    `purpose` VARCHAR(16) NOT NULL DEFAULT 'create',
    `storage_key` VARCHAR(512) NOT NULL,
    `sha256` VARCHAR(64) NOT NULL,
    `manifest` JSON NOT NULL,
    `parsed_metadata` JSON NOT NULL,
    `suggested_context` JSON,
    `validation_result` JSON,
    `import_batch_id` VARCHAR(32),
    `import_item_id` VARCHAR(32),
    `imported_skill_id` INT,
    `imported_version_id` INT,
    `status` VARCHAR(16) NOT NULL DEFAULT 'ready',
    `created_at` DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    UNIQUE KEY `uid_skill_creat_source__a7a3c1` (`source_task_id`, `sha256`),
    KEY `idx_skill_creat_owner_u_5adcc6` (`owner_user_id`),
    KEY `idx_skill_creat_source__09ef90` (`source_task_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- Add only missing chat fields.
SET @creator_ddl = (
  SELECT IF(COUNT(*) = 0,
    'SELECT ''chat_conversations already up to date'' AS migration_status',
    CONCAT('ALTER TABLE `chat_conversations` ',
      GROUP_CONCAT(CONCAT('ADD COLUMN `', d.column_name, '` ', d.definition) ORDER BY d.seq SEPARATOR ', ')))
  FROM (
    SELECT 1 AS seq, 'system_skills' AS column_name, 'JSON NULL' AS definition
    UNION ALL SELECT 2, 'workflow_context', 'JSON NULL'
  ) AS d
  LEFT JOIN information_schema.COLUMNS AS c
    ON c.TABLE_SCHEMA = DATABASE() AND c.TABLE_NAME = 'chat_conversations' AND c.COLUMN_NAME = d.column_name
  WHERE c.COLUMN_NAME IS NULL
);
PREPARE creator_stmt FROM @creator_ddl;
EXECUTE creator_stmt;
DEALLOCATE PREPARE creator_stmt;

SET @creator_ddl = (
  SELECT IF(COUNT(*) = 0,
    'SELECT ''chat_tasks already up to date'' AS migration_status',
    CONCAT('ALTER TABLE `chat_tasks` ',
      GROUP_CONCAT(CONCAT('ADD COLUMN `', d.column_name, '` ', d.definition) ORDER BY d.seq SEPARATOR ', ')))
  FROM (
    SELECT 1 AS seq, 'task_type' AS column_name, 'VARCHAR(24) NOT NULL DEFAULT ''chat''' AS definition
    UNION ALL SELECT 2, 'runtime_context', 'JSON NULL'
    UNION ALL SELECT 3, 'sdk_session_id', 'VARCHAR(128) NULL'
    UNION ALL SELECT 4, 'workspace_key', 'VARCHAR(512) NULL'
    UNION ALL SELECT 5, 'waiting_since', 'DATETIME(6) NULL'
    UNION ALL SELECT 6, 'waiting_duration_ms', 'BIGINT NOT NULL DEFAULT 0'
    UNION ALL SELECT 7, 'execution_epoch', 'INT NOT NULL DEFAULT 0'
  ) AS d
  LEFT JOIN information_schema.COLUMNS AS c
    ON c.TABLE_SCHEMA = DATABASE() AND c.TABLE_NAME = 'chat_tasks' AND c.COLUMN_NAME = d.column_name
  WHERE c.COLUMN_NAME IS NULL
);
PREPARE creator_stmt FROM @creator_ddl;
EXECUTE creator_stmt;
DEALLOCATE PREPARE creator_stmt;

-- Verify: two new tables and nine chat fields.
SELECT TABLE_NAME FROM information_schema.TABLES
WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME IN ('chat_user_questions','skill_creator_packages')
ORDER BY TABLE_NAME;
SELECT TABLE_NAME, COLUMN_NAME, COLUMN_TYPE, IS_NULLABLE, COLUMN_DEFAULT
FROM information_schema.COLUMNS
WHERE TABLE_SCHEMA = DATABASE() AND (
 (TABLE_NAME = 'chat_conversations' AND COLUMN_NAME IN ('system_skills','workflow_context'))
 OR (TABLE_NAME = 'chat_tasks' AND COLUMN_NAME IN ('task_type','runtime_context','sdk_session_id','workspace_key','waiting_since','waiting_duration_ms','execution_epoch'))
) ORDER BY TABLE_NAME, ORDINAL_POSITION;
