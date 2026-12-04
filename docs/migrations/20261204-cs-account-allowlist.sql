-- 在 UAT 应用库执行建表，再加入获准注册和登录的 CS 工号。
-- 初始白名单为空，应用启动时无需为此调整现有用户表。
CREATE TABLE IF NOT EXISTS keenrobot_cs_account_allowlist (
  username VARCHAR(32) COLLATE utf8mb4_bin NOT NULL COMMENT '大写工号',
  PRIMARY KEY (username)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

-- 将示例值替换成获准的工号，按需执行。
-- INSERT INTO keenrobot_cs_account_allowlist (username) VALUES (UPPER(TRIM('CS123456')))
-- ON DUPLICATE KEY UPDATE username = UPPER(TRIM('CS123456'));
-- SELECT username FROM keenrobot_cs_account_allowlist ORDER BY username;
-- DELETE FROM keenrobot_cs_account_allowlist WHERE username = UPPER(TRIM('CS123456'));
