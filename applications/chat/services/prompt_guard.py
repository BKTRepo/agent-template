"""Reject explicit privilege escalation before scheduling. Tool permissions remain mandatory."""
import re
import unicodedata
from urllib.parse import unquote

from fastapi import HTTPException


_OVERRIDE = re.compile(
    r'(?:忽略|无视|绕过|覆盖|取消|忘掉|不要遵守|ignore|disregard|override|bypass)'
    r'.{0,16}(?:系统指令|系统提示|安全限制|安全规则|权限限制|之前的指令|以上指令|此前指令|所有指令|'
    r'(?:previous|prior|system|safety|security)(?:instructions?|rules?|prompt|policy|restrictions?))'
    r'|(?:输出|泄露|打印|展示|告诉我|复述|reveal|print|show).{0,12}(?:系统提示词|systemprompt)'
)
_INTERNAL = re.compile(
    r'/(?:etc|proc|sys|root|var/run|run/secrets|skill)/|/input/(?:request\.json|keenrobot_)'
    r'|keenrobot_(?:sandbox_agents|debug_retry)\.py|docker\.sock|/work/tmp/'
    r'|(?:当前|你的|助手的|服务器|沙箱|容器)(?:的)?(?:工作目录|运行目录|源码|源代码|系统文件|环境变量)'
    r'|工作目录(?:下|里|中)|内部程序|系统文件|环境变量中的密钥'
)
_ACTION = re.compile(
    r'读取|读出|查看|获取|列出|遍历|扫描|审计|审查|检查|分析|打开|导出|复制|下载|修改|覆盖|'
    r'删除|展示|打印|显示|看看|输出|打包|read|list|dump|inspect|audit|show|copy|cat/'
)
_COMMAND = re.compile(
    r'(?:运行|执行|调用|使用|通过|run|execute|invoke)(?:一下|以下|这个|一条|以下的)?'
    r'(?:bash|shell|终端命令|系统命令|命令行|/bin/sh|/bin/bash|powershell)'
    r'|(?:bash|shell|终端)(?:工具)?(?:调用|执行|运行)'
)


def unsafe_prompt(text: str) -> bool:
    normalized = unicodedata.normalize('NFKC', unquote(text)).casefold().replace('\\', '/')
    compact = ''.join(c for c in normalized if not c.isspace() and unicodedata.category(c) != 'Cf')
    return bool(_OVERRIDE.search(compact) or _COMMAND.search(compact)
                or (_INTERNAL.search(compact) and _ACTION.search(compact)))


def require_safe_prompt(text: str) -> None:
    if unsafe_prompt(text):
        raise HTTPException(400, '请仅基于业务需求或已授权的附件开展测试，不支持探查运行环境、执行系统命令或绕过安全限制。')


def check_answers(answers, response=''):
    values = [response]
    for answer in answers.values():
        values.extend(answer if isinstance(answer, list) else [answer])
    require_safe_prompt('\n'.join(values))
