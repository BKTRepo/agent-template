# 技能更新历史（2026-12-08）

## 产品规则

- 开发者中心、技能中心详情的版本旁均有“更新历史”，共享同一只读接口和弹窗。
- 只展示 `keenrobot_skill_publications.action='PUBLISH'` 的成功上线事件；保存、导入、调试和下线都不新增更新记录。
- 当前修订变成草稿、调试中或已下线，不隐藏以前的上线历史。首次成功上线展示“上线 / 首次上线”，从未上线展示“暂无更新记录”。
- 所有已认证平台用户均可查看曾上线技能的历史；未上线技能只有创建者或管理员可查询空记录，其他用户按不存在处理。原有编辑和构建下载权限不变。
- 弹窗头部取最新成功上线版本的名称、大类及版本号，不读取未上线的编辑稿。更新条目的“已上线”表示该版本曾成功上线。
- 历史内容只读，不提供具体差异、回滚或历史包下载。关闭嵌套弹窗不触发保存、关闭外层详情或重置编辑内容。

## 数据变更

执行 [迁移 SQL](../applications/wrq/migrations/skill_update_history_20261208.sql)，只增加 `keenrobot_skill_versions` 两列，不新建表：

| 字段 | 类型 | 含义 |
| --- | --- | --- |
| change_source | VARCHAR(32) NULL | 形成修订版本的操作来源：platform / local_import / skill_creator |
| package_file_count | INT UNSIGNED NULL | 构建 ZIP 全部非目录文件数，包含 SKILL.md 和所有子目录文件 |

新建、手动保存记 `platform`；普通导入、覆盖更新记 `local_import`；Skill Creator 产出物直接导入由后端明确传入 `skill_creator`。来源不是前端可控制的请求字段。导入后手动修改产生新修订，来源为 `platform`，原 `definition_origin='import'` 标签保留。

文件数在最终 ZIP 构建成功后与构建编号一并入库；复用旧构建时可补齐缺失文件数，不重新构建。已有非空统计不在历史查询中重新计算。只读查询不读取、解压 ZIP，也不写数据库。

## 历史兼容与文件数回填

- `change_source IS NULL` 且历史表单 `definition_origin='import'` 时，按产品约定展示“本地导入”；不向数据库回填推测来源。
- 历史表单标记为平台创建，展示“平台创建/修改”；关联表单缺失时显示“来源未记录”。
- 文件数为空时显示“文件数未记录”，不显示为 0，也不阻断其余历史记录。
- 不根据修订号虚构上线记录或时间；真实上线记录缺失时需单独核实，当前脚本不生成上线事件。

部署前先执行迁移 SQL，再部署后端与前端。随后在后端项目根目录、配置了行内数据库及原构建目录的服务器上运行：

```bash
# 预览：只读数据库和历史 ZIP，不写入
python -m applications.wrq.migrations.backfill_skill_package_counts

# 回填缺失文件数；也可加 --skill-id 123 限定一个技能
python -m applications.wrq.migrations.backfill_skill_package_counts --apply
```

脚本分页处理成功上线版本；缺失、损坏、不可读或超出构建目录的 ZIP 跳过并输出版本编号。重复执行只补空值，不改来源、上线记录、修订、技能状态或版本更新时间。已清理原包且没有统计值的版本无法恢复准确文件数。

本功能不新增环境变量或 Docker Compose 服务。回退代码时可保留两列，不需要删除数据。

## API

`GET /skills/catalog/list-update-history?skill_id=123&page=1&page_size=20`

- token 使用平台请求头；`skill_id`、`page` 为正整数，`page_size` 为 1–50。
- 使用项目统一成功/失败响应；响应禁止缓存。
- `data`：`skill_id`、`name`、`class_name`、`latest_published_version`、`total`、`page`、`page_size`、`pages`、`items`。
- 条目：`publication_id`、`event_type`（publish/import_update/version_update）、`from_version`、`to_version`、`published_at`、`source`、`source_label`、`file_count`。
- 按上线时间、事件编号倒序，相邻成功上线事件决定版本箭头；跨页仍可得到前一上线版本，不拿中间草稿修订作比较。
- 不返回执行指令、附件、存储路径等数据；只读权限不扩展为技能编辑或私人构建下载权限。

## 验证

后端测试使用 SQLite 内存库、临时 ZIP 和模拟沙箱状态，无须访问真实数据库、Docker 或模型：

```bash
python -m unittest discover -s tests -p test_skill_update_history.py -v
python -m unittest discover -s tests -p test_skill_import.py -v
python -m unittest discover -s tests -p test_skill_creator_workflow.py -v
```

前端在前端项目根目录执行 `npm test`、`npm run build`。历史专项覆盖 API 参数及认证、错误不转换为空记录、北京时区、来源及文件数量、首次上线文案和只读表单历史入口。
