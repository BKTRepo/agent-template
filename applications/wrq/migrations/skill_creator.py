"""Explicit Creator migration. Default: inspect/print pending DDL; --apply executes it."""
import argparse
import asyncio
import sys
from pathlib import Path
from applications.wrq.migrations.review_20261024 import connect

ADDITIONS = {
    'chat_conversations': {'system_skills': 'JSON NULL', 'workflow_context': 'JSON NULL'},
    'chat_tasks': {
        'task_type': "VARCHAR(24) NOT NULL DEFAULT 'chat'", 'runtime_context': 'JSON NULL',
        'sdk_session_id': 'VARCHAR(128) NULL', 'workspace_key': 'VARCHAR(512) NULL',
        'waiting_since': 'DATETIME(6) NULL', 'waiting_duration_ms': 'BIGINT NOT NULL DEFAULT 0',
        'execution_epoch': 'INT NOT NULL DEFAULT 0',
    },
}


async def migrate(apply=False):
    connection = await connect()
    try:
        async with connection.cursor() as cursor:
            statements = [sql.strip() for sql in Path(__file__).with_name('skill_creator_tables.sql').read_text(encoding='utf-8').split(';') if sql.strip()]
            for table, fields in ADDITIONS.items():
                await cursor.execute(f'SHOW COLUMNS FROM `{table}`')
                columns = {row['Field'] for row in await cursor.fetchall()}
                statements.extend(f'ALTER TABLE `{table}` ADD COLUMN `{name}` {definition}'
                    for name, definition in fields.items() if name not in columns)
            # Also upgrade an already-installed first Creator schema. New installations
            # receive these fields from CREATE above, so absent tables are skipped here.
            await cursor.execute("SHOW TABLES LIKE 'skill_optimization_records'")
            if await cursor.fetchone():
                await cursor.execute('SHOW COLUMNS FROM `skill_optimization_records`')
                columns = {row['Field'] for row in await cursor.fetchall()}
                for name, size in [('conversation_id', 64), ('report_key', 512), ('report_hash', 64), ('context_key', 512), ('context_hash', 64)]:
                    if name not in columns:
                        statements.append(f'ALTER TABLE `skill_optimization_records` ADD COLUMN `{name}` VARCHAR({size}) NULL')
            await cursor.execute("SHOW TABLES LIKE 'skill_evaluation_reports'")
            if await cursor.fetchone():
                await cursor.execute('SHOW COLUMNS FROM `skill_evaluation_reports`')
                columns = {row['Field']: row for row in await cursor.fetchall()}
                for name, definition in [('scorecard_snapshot', 'JSON'), ('evaluation_level', 'VARCHAR(24)'), ('verdict', 'VARCHAR(24)'), ('summary', 'LONGTEXT')]:
                    if columns[name]['Null'] != 'YES':
                        statements.append(f'ALTER TABLE `skill_evaluation_reports` MODIFY COLUMN `{name}` {definition} NULL')
            for sql in statements:
                print(sql + ';')
                if apply:
                    await cursor.execute(sql)
            if apply:
                await connection.commit()
    finally:
        connection.close()


if __name__ == '__main__':
    if sys.platform == 'win32':
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true')
    asyncio.run(migrate(parser.parse_args().apply))
