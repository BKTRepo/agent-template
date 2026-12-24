"""仅在生成用户响应时分类错误，数据库和诊断文件保留原有详情。"""
import re


def _generation_error(text: str, default: str) -> str:
    if '未生成最终文件' in text or '未找到文件' in text or '没有合格的交付文件' in text:
        return '未生成有效的结果文件，请检查技能和输入后重试。'
    if any(key in text for key in ('结果文件超过', '结果文件总大小超过', '生成文件超过数量或大小限制')):
        return '生成的文件数量或大小超限，请减少生成内容后重试。'
    if re.search(r'http\s*429\b|^429\b|ratelimit|rate.limit|too many requests|quota|request limit|限流|限额|配额', text):
        return '大模型调用已达限额，请稍后重试。'
    if re.search(r'timeout|timed out|超时|http (408|504)\b', text):
        return '大模型响应超时，请稍后重试。'
    if '模型输出 token 数超限' in text or '回复超过长度上限' in text:
        return '生成内容过长，请拆分任务后重试。'
    if re.search(r'本次输入过长|context.length|context limit|maximum context|token.*超限|上下文.*超', text):
        return '输入内容超出大模型限制，请精简内容后重试。'
    if re.search(r'http (401|403)\b|authenticationerror|permissiondeniederror', text):
        return '大模型服务授权失败，请联系管理员。'
    if '知识库' in text or '知识检索' in text or 'verify_knowledge' in text:
        return '知识库检索失败，请检查挂载的知识库后重试。'
    if re.search(r'http (500|502|503)\b|没有可用的健康模型|没有可用模型|没有发现模型|未配置可用的模型', text):
        return '大模型服务暂不可用，请稍后重试。'
    if re.search(r'json|tool.call|流式|中断|连接|agents sdk|apierror|http \d{3}|模型响应|模型未正常完成对话|模型运行失败|生成对话失败', text):
        return '大模型响应失败，请重试。'
    return default


def public_debug_error(detail: str | None) -> str:
    text = (detail or '').split('；模型失败尝试：', 1)[0].split('；重试记录：', 1)[0].lower()
    if '状态=timed_out' in text or '执行超过' in text:
        return '调试执行超时，请稍后重试。'
    return _generation_error(text, '在线调试失败，请稍后重试。如多次失败，请联系管理员。')


def public_chat_error(detail: str | None) -> str:
    # 故障转移原因描述的是上一条链路，不能覆盖本轮最终错误。
    text = re.split(r'；(?:CCR 切换直连|直连切换 CCR|切换模型)原因：', detail or '', maxsplit=1)[0]
    text = text.split('；重试记录：', 1)[0].lower()
    if '等待澄清回答超时' in text:
        return '等待澄清回答超时，请重新发起任务。'
    if '超过任务执行时限' in text:
        return '任务执行超时，请稍后重试。'
    if '附件已失效' in text:
        return '附件已失效，请重新上传。'
    if '测试用例 excel 无法读取' in text:
        return '测试用例 Excel 无法读取，请按标准模板核对表头及案例数据。'
    if '生成技能包超过50mb' in text or '技能资源超过 50mb' in text:
        return '技能包或资源超过 50 MB，请减小文件后重试。'
    return _generation_error(text, '生成失败，请稍后重试。如多次失败，请联系管理员。')
