-- 仅用于已执行过旧版四表迁移的环境，新环境无需执行。
-- 确认备份，并停止仍依赖旧表的后端进程后，再手动执行。
-- 以下语句永久删除这两张旧表及其中数据；不会删除技能、澄清记录或技能包。
SELECT DATABASE() AS target_database;

DROP TABLE IF EXISTS `skill_optimization_records`;
DROP TABLE IF EXISTS `skill_evaluation_reports`;
