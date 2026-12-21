"""仅供在线调试使用。宿主机和只读沙箱共用一份重试规则。"""
import asyncio
from asyncio import sleep
import json

RETRY_DELAYS = (30, 60, 90)
RETRY_PREFIX = 'SKILL_SANDBOX_RETRY='
RESELECT_PREFIX = 'SKILL_SANDBOX_RESELECT='


def route_plan(environment):
    """只允许模型名和优先级进入只读挂载目录，连接地址、密钥留在原环境中。"""
    return {
        'OPENAI_MODEL': environment['OPENAI_MODEL'],
        'CHAT_MODEL_ROUTE_PRIORITY': environment.get('CHAT_MODEL_ROUTE_PRIORITY', 'direct'),
        'AGENT_FALLBACK_MODELS': environment.get('AGENT_FALLBACK_MODELS', '[]'),
    }


async def request_plan(input_dir, number, failed):
    print(RESELECT_PREFIX + json.dumps({'number': number, 'failed': failed}), flush=True)
    path = input_dir / f'retry-route-{number}.json'
    for _ in range(100):
        try:
            return json.loads(path.read_text(encoding='utf-8'))
        except FileNotFoundError:
            await asyncio.sleep(0.1)
    return {}


def reorder_candidates(config, candidates, failed):
    """本任务内先试没失败过的链路和模型，同组保留平台的顺序。"""
    ranked = sorted(candidates, key=lambda pair: failed.get(pair, 0))
    if not ranked:
        return config
    return {**config, 'CHAT_MODEL_ROUTE_PRIORITY': ranked[0][0],
            'AGENT_FALLBACK_MODELS': json.dumps([name for route, name in ranked if route == 'direct'])}


class DebugRetries:
    """每个 run_id 共用三次机会，重建容器时从上次计数继续。"""

    def __init__(self, used=0, on_retry=None):
        self.used = used
        self.on_retry = on_retry
        self.history = []

    @property
    def exhausted(self):
        return self.used >= len(RETRY_DELAYS)

    def record(self, number, reason):
        if type(number) is not int or not self.used < number <= len(RETRY_DELAYS):
            return
        self.used = number
        self.history.append(f'#{number} 等待{RETRY_DELAYS[number - 1]}秒，{reason[:300]}')

    async def wait(self, reason):
        if self.exhausted:
            return False
        delay = RETRY_DELAYS[self.used]
        self.record(self.used + 1, reason)
        if self.on_retry:
            self.on_retry(self.used, reason)
        await sleep(delay)
        return True
