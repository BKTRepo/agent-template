"""同事沙箱结果只读适配；不建表、不写结果、不伪造成功。"""
from applications.zhaoyunlong.models.online_debug_run_model import OnlineDebugRun

class SandboxResults:
    async def get(self, run_id, skill_id):
        row = await OnlineDebugRun.filter(run_id=run_id, skill_id=skill_id).first().values(
            'run_id', 'skill_id', 'status', 'result_file_path', 'error_message',
            'expires_at', 'started_at', 'finished_at',
        )
        if not row:
            return None
        status = str(row['status']).upper()
        row['status'] = {'SUCCESS': 'PASSED', 'COMPLETED': 'PASSED', 'SUCCEEDED': 'PASSED',
                         'FAILURE': 'FAILED', 'ERROR': 'FAILED'}.get(status, status)
        return row
