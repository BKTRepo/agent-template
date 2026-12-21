import test from 'node:test'
import assert from 'node:assert/strict'
import React from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { useAuthStore } from '../src/stores/authStore.ts'
import { CreatorBanner, CreatorResultCards, CreatorPackageDialog, CreatorImportErrorDialog } from '../src/components/assistant/CreatorDialogs.tsx'
import { creatorImportDefaults, creatorPackageImportValues } from '../src/lib/creatorContext.ts'
import UserQuestionCard from '../src/components/assistant/UserQuestionCard.tsx'
import ClarificationPanel from '../src/components/assistant/ClarificationPanel.tsx'
import { openSkillCreator, answerQuestion, importCreatorPackage, downloadCreatorPackage } from '../src/api/skillCreator.ts'
import { getChatConversation, getChatTask, listChatMessages } from '../src/api/assistant.ts'
import { prepareSkillUpdate, confirmSkillUpdate } from '../src/api/skillUpdateImport.ts'
import SkillUpdateImportDialog from '../src/components/developer/SkillUpdateImportDialog.tsx'
import { downloaded } from './fixtures/resourceStorage.mjs'
import CreatorOutput from '../src/components/assistant/CreatorOutput.tsx'
import ArtifactFileDrawer from '../src/components/assistant/ArtifactFileDrawer.tsx'
import ArtifactReadOnlyDrawer from '../src/components/assistant/ArtifactReadOnlyDrawer.tsx'
import { getCreatorFile, saveCreatorFile, getCreatorSheet } from '../src/api/skillCreator.ts'

const success = data => Response.json({ status: 'success', data })

test('Creator上下两张卡片只保留一个预览入口，时间任务编号位于下方按钮之后', () => {
  const row = { id: 'p1', name: '生成技能', files: [{ path: 'SKILL.md', size: 20 }, { path: 'scripts/run.py', size: 10 }], validation: { format_valid: true, contract_verified: false }, suggested_context: {}, imported_skill_id: 9 }
  const html = renderToStaticMarkup(React.createElement(CreatorOutput, { value: { packages: [row] }, answer: '原回复正文',
    listOpen: false, onListOpenChange() {}, listContainer: null,
    actions: React.createElement('span', null, '复制 重新生成'), metadata: React.createElement('span', null, '11:39 任务 ID：141'),
    artifacts: [{ artifactId: '7', fileName: '_creator_validation.json' }, { artifactId: '8', fileName: 'SKILL.md' }] }))
  assert.equal((html.match(/查看产出物/g) || []).length, 1)
  assert.match(html, /查看产出物（2）/)
  assert.match(html, /原回复正文/)
  assert.match(html, /scripts\/run.py/)
  const [upper, lower] = html.split('<div class="creator-results">')
  assert.match(upper, /复制 重新生成/)
  assert.doesNotMatch(upper, /任务 ID|11:39|查看导入信息|一键导出/)
  assert.ok(lower.indexOf('一键导出') < lower.indexOf('任务 ID'))
  assert.ok(lower.indexOf('查看导入信息') < lower.indexOf('任务 ID'))
})

test('Creator文件预览保存使用专用包接口，携带包版本和文件哈希', async () => {
  const detail = { artifact_id: 'p1', name: 'run', file_type: 'py', is_test_case: false, editor: 'text',
    base_hash: 'a'.repeat(64), package_hash: 'b'.repeat(64), file_key: 'scripts/run.py', text: 'print(1)', encoding: 'utf-8' }
  let calls = 0
  await mocked(async (url, options) => {
    calls++
    const path = new URL(url, 'http://test')
    if (calls === 1) {
      assert.equal(path.pathname, '/skills/creator/package/file/detail')
      assert.equal(path.searchParams.get('file_key'), 'scripts/run.py')
      return success(detail)
    }
    if (calls === 2) {
      assert.equal(path.pathname, '/skills/creator/package/file/save-content')
      assert.equal(options.method, 'POST')
      assert.equal(path.search, '')
      assert.deepEqual(JSON.parse(options.body), { package_id: 'p1', file_key: 'scripts/run.py',
        package_hash: detail.package_hash, base_hash: detail.base_hash, text: 'print(2)' })
      return success({ file: { ...detail, text: 'print(2)', base_hash: 'c'.repeat(64), package_hash: 'd'.repeat(64) }, package: { id: 'p1', revision: 1 } })
    }
    assert.equal(path.pathname, '/skills/creator/package/file/sheet')
    assert.equal(path.searchParams.get('package_hash'), 'd'.repeat(64))
    assert.equal(path.searchParams.get('base_hash'), 'c'.repeat(64))
    return success({ offset: 0, column_offset: 0, rows: [], columns: [] })
  }, async () => {
    assert.equal((await getCreatorFile('p1', 'scripts/run.py')).text, 'print(1)')
    const saved = await saveCreatorFile('p1', 'scripts/run.py', detail.package_hash, { artifactId: 'p1', baseHash: detail.base_hash }, { text: 'print(2)' })
    assert.equal(saved.file.text, 'print(2)')
    assert.equal(saved.packageHash, 'd'.repeat(64))
    await getCreatorSheet('p1', 'assets/a.xlsx', saved.packageHash, saved.file, 0, 0, 0, new AbortController().signal)
  })
})

test('Creator复用编辑抽屉可隐藏右上角操作，未知格式明确提示', () => {
  const artifact = { artifactId: 'p1', baseHash: 'a'.repeat(64), name: 'SKILL', fileType: 'md', editor: 'text', text: '# Skill', encoding: 'utf-8' }
  const props = { artifact, onClose() {}, toolbar: () => null, actionBusy: false, actionError: '', onSave: async () => artifact }
  const editable = renderToStaticMarkup(React.createElement(ArtifactFileDrawer, props))
  assert.match(editable, /预览/); assert.match(editable, /编辑/); assert.match(editable, /保存修改/); assert.match(editable, /取消修改/)
  assert.doesNotMatch(editable, /纳入资产管理|>导出</)
  const unsupportedMessage = '暂不支持预览此格式的文件，可通过“一键导出”下载技能包后查看。'
  const unsupported = renderToStaticMarkup(React.createElement(ArtifactReadOnlyDrawer, { ...props, artifact: { ...artifact, editor: 'download', fileType: 'bin' }, unsupportedMessage }))
  assert.match(unsupported, /暂不支持预览此格式的文件/)
  assert.doesNotMatch(unsupported, /纳入资产管理|>导出</)
})
async function mocked(handler, run) {
  const original = globalThis.fetch
  useAuthStore.getState().setSession({ token: 'creator-token', username: 'creator', alias: 'Creator' })
  globalThis.fetch = handler
  try { return await run() } finally { globalThis.fetch = original; useAuthStore.getState().setSession(null) }
}

test('新建入口允许不填管理信息，打开后仅预填提示词', async () => {
  await mocked(async (url, options) => {
    assert.equal(url, '/skills/creator/open')
    assert.equal(options.method, 'POST')
    assert.deepEqual(JSON.parse(options.body), { mode: 'create', suggested_context: {} })
    return success({ conversation: { id: 'c1' }, prompt: '请澄清我的需求' })
  }, async () => {
    assert.deepEqual(await openSkillCreator('create'), { conversationId: 'c1', prompt: '请澄清我的需求' })
  })
  const html = renderToStaticMarkup(React.createElement(CreatorBanner, { onCreate() {} }))
  assert.match(html, /用 AI 生成/)
  assert.match(html, /type="button"/)
})

test('澄清问题支持多选和自由输入，未填完时提交按钮禁用', () => {
  const question = { id: 'a'.repeat(32), status: 'pending', questions: [{ question: '输出哪些内容？', multiSelect: true, options: [{ label: '正向场景', description: '基本流程' }, { label: '异常场景' }] }] }
  const html = renderToStaticMarkup(React.createElement(UserQuestionCard, { question }))
  assert.match(html, /需要你补充信息/)
  assert.match(html, /正向场景/)
  assert.match(html, /提交回答/)
  assert.doesNotMatch(html, /补充文件/)
  assert.match(html, /disabled=""/)
  const ended = renderToStaticMarkup(React.createElement(UserQuestionCard, { question: { ...question, status: 'cancelled' } }))
  assert.equal(ended, '')
})

test('回答提交到原问题，含附件时使用multipart；不创建新聊天任务', async () => {
  let calls = 0
  await mocked(async (url, options) => {
    calls++
    assert.equal(options.method, 'POST')
    if (calls === 1) {
      assert.equal(url, '/chat/question/answer')
      assert.deepEqual(JSON.parse(options.body), { question_id: 'question1', answers: { Q: ['A', 'B'] }, response: '' })
    } else {
      assert.equal(url, '/chat/question/answer-with-files')
      assert.ok(options.body instanceof FormData)
      assert.equal(JSON.parse(options.body.get('answer')).response, '见附件')
      assert.equal(options.body.get('files').name, 'sample.txt')
    }
    return success({ status: 'submitted' })
  }, async () => {
    await answerQuestion('question1', { Q: ['A', 'B'] })
    await answerQuestion('question1', {}, '见附件', [new File(['sample'], 'sample.txt')])
  })
  assert.equal(calls, 2)
})

test('导入确认使用最终表单归属，字段全部放请求体', async () => {
  const body = { package_id: 'p1', name: '确认名称', class_id: 8, application_paso: 'APP2', test_stage_id: 3 }
  await mocked(async (url, options) => {
    assert.equal(url, '/skills/creator/package/import')
    assert.deepEqual(JSON.parse(options.body), body)
    return success({ skill_id: 42 })
  }, async () => assert.deepEqual(await importCreatorPackage(body), { skill_id: 42 }))
})

test('会话和等待任务保留内置技能、问题以及生成结果，刷新可恢复展示', async () => {
  const question = { id: 'q1', questions: [{ question: '选择' }], status: 'pending' }
  const result = { packages: [], reports: [], optimization: null }
  await mocked(async url => {
    if (url.startsWith('/chat/conversation/detail')) return success({ id: 'c1', title: 'Creator', system_skills: ['skill-creator'], workflow_context: { mode: 'create' } })
    if (url.startsWith('/chat/task')) return success({ task_id: 5, status: 'waiting_input', message_id: 6, content: '', questions: [question], creator_result: result })
    return success([{ id: 6, role: 'assistant', content: '准备创建', task_id: 5, task_status: 'waiting_input', questions: [question], creator_result: result }])
  }, async () => {
    assert.deepEqual((await getChatConversation('c1')).systemSkills, ['skill-creator'])
    const task = await getChatTask(5)
    assert.equal(task.status, 'waiting_input'); assert.equal(task.questions[0].id, 'q1')
    const messages = await listChatMessages('c1')
    assert.equal(messages[0].taskStatus, 'waiting_input'); assert.equal(messages[0].questions[0].id, 'q1')
    assert.deepEqual(messages[0].creatorResult, result)
  })
})


test('延期评测优化卡片不再展示，真实生成包可查看和导入', () => {
  const old = renderToStaticMarkup(React.createElement(CreatorResultCards, { value: { packages: [], reports: [{ score: 82 }], optimization: { status: 'ready' } } }))
  assert.equal(old, '')
  const row = { id: 'p1', name: '生成技能', files: [{ path: 'SKILL.md', size: 20 }], validation: { format_valid: true, contract_verified: false }, suggested_context: {} }
  const html = renderToStaticMarkup(React.createElement(CreatorResultCards, { value: { packages: [row] } }))
  assert.match(html, /一键导出/); assert.doesNotMatch(html, /查看产出物/); assert.match(html, /一键导入/); assert.match(html, /格式校验通过/)
  assert.doesNotMatch(html, /契约校验通过|评测|优化/)
  const preview = renderToStaticMarkup(React.createElement(CreatorPackageDialog, { value: row, importing: false, onClose() {} }))
  assert.match(preview, /生成产出物/); assert.match(preview, /导出完整 ZIP/); assert.match(preview, /一键导入/)
})

const importedPackage = () => ({ id: 'imported-package', name: 'generated-skill', description: '生成说明',
  status: 'imported', imported_skill_id: 41, imported_version_id: 9,
  validation: { format_valid: true, contract_verified: false }, files: [{ path: 'SKILL.md', size: 20 }],
  suggested_context: { name: 'AI建议名称', application_paso: 'AI-APP', class_id: 1, class_name: 'AI建议大类', test_stage_id: 1, test_stage_name: 'AI建议阶段' },
  imported_context: { name: '用户确认的技能', application_paso: 'REAL-APP', application_name: '实际所属应用',
    class_id: 2, class_name: '实际所属大类', test_stage_id: 3, test_stage_name: '实际测试阶段' } })

test('已导入表单使用实际归属，当前目录变化或停用不覆盖导入记录', () => {
  const row = importedPackage()
  const values = creatorPackageImportValues(row, [{ id: '2', name: '后来改名', test_stage_id: 4 }], [{ id: '4', name: '后来阶段' }])
  assert.deepEqual(values, { name: '用户确认的技能', application: 'REAL-APP', classId: '2', stageId: '3' })
  assert.deepEqual(creatorPackageImportValues(row, [], []), values)
})

test('查看导入信息展示实际应用、大类和阶段，四个字段置灰禁用且不提供再次导入', () => {
  const html = renderToStaticMarkup(React.createElement(CreatorPackageDialog, { value: importedPackage(), importing: true, onClose() {} }))
  for (const label of ['查看导入信息', '用户确认的技能', '实际所属应用', '实际所属大类', '实际测试阶段', '不可修改']) assert.ok(html.includes(label), label)
  const inputs = html.match(/<input\b[^>]*>/g) || []
  assert.equal(inputs.length, 4)
  assert.ok(inputs.every(input => input.includes('disabled=""')))
  assert.match(html, /<button[^>]*disabled=""[^>]*>已导入<\/button>/)
  assert.doesNotMatch(html, /AI建议名称|AI建议大类|AI建议阶段|AI-APP|导入为草稿|已按 AI 建议/)
})

test('已导入后即使格式规则变化，仍可只读查看原导入信息', () => {
  const row = importedPackage()
  row.validation.format_valid = false
  const html = renderToStaticMarkup(React.createElement(CreatorResultCards, { value: { packages: [row] } }))
  assert.match(html, /查看导入信息/)
  assert.doesNotMatch(html, /<button[^>]*disabled[^>]*>查看导入信息/)
  const detail = renderToStaticMarkup(React.createElement(CreatorPackageDialog, { value: row, importing: true, onClose() {} }))
  assert.match(detail, /实际所属应用/)
  assert.match(detail, /实际测试阶段/)
})

test('旧导入记录缺少实际信息时不使用AI建议冒充，原ID保留', () => {
  const row = importedPackage()
  delete row.imported_context
  assert.deepEqual(creatorPackageImportValues(row), { name: '', application: '', classId: '', stageId: '' })
  row.imported_context = { class_id: 99, test_stage_id: 88, application_paso: 'REMOVED-APP' }
  assert.deepEqual(creatorPackageImportValues(row), { name: '', application: 'REMOVED-APP', classId: '99', stageId: '88' })
})

test('未导入包仍使用建议值并按已发布大类匹配阶段', () => {
  const row = importedPackage()
  row.imported_skill_id = null
  const values = creatorPackageImportValues(row, [{ id: '1', name: '可用大类', test_stage_id: 5 }], [{ id: '5', name: '发布阶段', code: 'published' }])
  assert.deepEqual(values, { name: 'AI建议名称', application: 'AI-APP', classId: '1', stageId: '5' })
})

test('ZIP导出鉴权请求返回完整字节，不下载Markdown清单', async () => {
  await mocked(async (url, options) => {
    assert.equal(url, '/skills/creator/package/download?package_id=p1')
    assert.equal(options.headers.token, 'creator-token')
    return new Response(new Uint8Array([80, 75, 3, 4]), { headers: { 'Content-Type': 'application/zip' } })
  }, async () => {
    await downloadCreatorPackage('p1', '测试技能')
    assert.equal(downloaded.name, 'Skill包_测试技能.zip')
    assert.deepEqual([...new Uint8Array(await downloaded.blob.arrayBuffer())], [80,75,3,4])
  })
})

test('生成卡片展示建议归属和全部文件，产出物弹窗只有清单及整包操作', () => {
  const paths = ['SKILL.md', 'scripts/run.py', 'evals/evals.json', 'references/rules.md', 'assets/template.xlsx']
  const row = { id: 'all-files', name: '生成技能', files: paths.map(path => ({ path, size: 20 })),
    validation: { format_valid: true, contract_verified: false },
    suggested_context: { class_name: '智能用例生成', test_stage_name: '测试设计' } }
  const card = renderToStaticMarkup(React.createElement(CreatorResultCards, { value: { packages: [row] } }))
  assert.match(card, /AI 建议：智能用例生成 · 测试设计/)
  for (const path of paths) assert.ok(card.includes(path), path)
  const dialog = renderToStaticMarkup(React.createElement(CreatorPackageDialog, { value: row, importing: false, onClose() {} }))
  for (const path of paths) assert.ok(dialog.includes(path), path)
  assert.doesNotMatch(dialog, /下载此文件|creator-preview|<pre|点击预览/)
  const list = dialog.match(/<div class="creator-file-list"[^>]*>(.*?)<\/div><p class="helper-text">/s)?.[1]
  assert.ok(list)
  assert.doesNotMatch(list, /<button/)
  assert.match(dialog, />导出<|>导出<\//)
})

test('格式未通过仍可查看下载，具体错误可见且导入禁用', () => {
  const row = { id: 'invalid-package', name: '待修正技能', files: [{ path: 'SKILL.md', size: 100 }],
    suggested_context: {}, validation: { format_valid: false, contract_verified: false,
      repair_attempts: 2, errors: ['compatibility 是 null，请改为空字符串'] } }
  const card = renderToStaticMarkup(React.createElement(CreatorResultCards, { value: { packages: [row] } }))
  assert.match(card, /已生成，需修正格式/)
  assert.match(card, /compatibility 是 null/)
  assert.match(card, /disabled="">一键导入/)
  const dialog = renderToStaticMarkup(React.createElement(CreatorPackageDialog, { value: row, importing: true, onClose() {} }))
  assert.match(dialog, /生成产出物/)
  assert.match(dialog, /compatibility 是 null/)
  assert.match(dialog, />导出<\/button>/)
  assert.match(dialog, /disabled="">一键导入/)
  assert.doesNotMatch(dialog, /格式校验通过/)
})

test('运行异常的产物显示用户提示并隐藏旧日志', () => {
  const row = { id: 'failed-package', name: '保留技能', files: [], suggested_context: {},
    validation: { format_valid: false, contract_verified: false, runtime_error: '沙箱退出码 137', errors: ['ZIP损坏'] } }
  const card = renderToStaticMarkup(React.createElement(CreatorResultCards, { value: { packages: [row] } }))
  assert.match(card, /运行异常，已保留产物/)
  const dialog = renderToStaticMarkup(React.createElement(CreatorPackageDialog, { value: row, importing: false, onClose() {} }))
  assert.doesNotMatch(dialog, /沙箱退出码 137/)
  assert.match(dialog, /生成失败，请稍后重试/)
  assert.match(dialog, /已保留现有文件/)
})

test('AI建议按真实候选预填，测试阶段随大类发布配置核对', () => {
  const classes = [{ id: '7', name: '智能用例生成', test_stage_id: 2 }]
  const stages = [{ id: '2', name: '测试设计', code: 'design' }, { id: '3', name: '测试执行', code: 'execution' }]
  assert.deepEqual(creatorImportDefaults({ class_name: '智能用例生成', test_stage_name: '测试设计' }, classes, stages), { classId: '7', stageId: '2' })
  assert.deepEqual(creatorImportDefaults({ class_id: 7, test_stage_id: 3 }, classes, stages), { classId: '7', stageId: '2' })
  assert.deepEqual(creatorImportDefaults({ class_id: 999, test_stage_name: '测试执行' }, classes, stages), { classId: '', stageId: '3' })
  assert.deepEqual(creatorImportDefaults({ class_name: '不存在的大类', test_stage_id: 999 }, classes, stages), { classId: '', stageId: '' })
})

test('同名拦截使用独立弹窗，错误说明转义且不依赖滚动到清单底部', () => {
  const html = renderToStaticMarkup(React.createElement(CreatorImportErrorDialog,
    { message: '422: 该技能名称已存在，请更换 <测试>', onClose() {} }))
  assert.match(html, /<dialog/)
  assert.match(html, /导入失败/)
  assert.match(html, /role="alert"[^>]*>该技能名称已存在，请更换 &lt;测试&gt;/)
  assert.match(html, /知道了/)
  assert.doesNotMatch(html, /422:/)
})

test('全量更新准备绑定目标及修订，保留文件相对路径', async () => {
  const files = [{ file: new File(['---'], 'SKILL.md'), path: 'root/SKILL.md' }, { file: new File(['data'], 'sample.txt'), path: 'root/references/sample.txt' }]
  const limits = { max_files: 1000, max_batch_bytes: 10000, max_file_bytes: 10000 }
  await mocked(async (url, options) => {
    assert.equal(url, '/skills/developer/import/update-prepare'); assert.equal(options.method,'POST')
    assert.ok(options.body instanceof FormData)
    assert.equal(options.body.get('target_skill_id'),'41'); assert.equal(options.body.get('expected_revision'),'7')
    const manifest = JSON.parse(options.body.get('manifest'))
    assert.equal(manifest.upload_mode,'directory'); assert.equal(manifest.files[1].path,'root/references/sample.txt')
    return success({ update_token:'candidate1' })
  }, async () => assert.equal((await prepareSkillUpdate('41',7,files,limits)).update_token,'candidate1'))
})

test('更新确认只提交冻结候选及幂等键，业务参数不放URL', async () => {
  const candidate={ update_token:'candidate1', target:{skill_id:41,revision:7} }
  await mocked(async (url,options) => {
    assert.equal(url,'/skills/developer/import/update-confirm')
    assert.deepEqual(JSON.parse(options.body),{update_token:'candidate1',target_skill_id:41,expected_revision:7,client_request_id:'stable-request-identifier'})
    return success({skill_id:41,revision:8,status:'DRAFT',version:'2.1.0'})
  },async()=>assert.equal((await confirmSkillUpdate(candidate,'stable-request-identifier')).revision,8))
})

test('覆盖弹窗未选择文件时不可提交，说明全量替换和历史保留', () => {
  const value={id:'41',name:'当前技能',version:'2.1.0',revision:7,classId:'1',applicationIds:['APP1']}
  const html=renderToStaticMarkup(React.createElement(SkillUpdateImportDialog,{value,onClose(){},async onUpdated(){}}))
  assert.match(html,/disabled=""[^>]*>确认覆盖更新/)
  assert.match(html,/全量替换/); assert.match(html,/本期不支持回滚/);assert.match(html,/状态|草稿/)
  assert.match(html,/选择文件夹/)
})


test('更新上传拒绝超限及规范化后重名路径，不发送请求', async () => {
  let called=false
  const limits={max_files:2,max_batch_bytes:5,max_file_bytes:4}
  await mocked(async()=>{called=true;return success({})},async()=>{
    await assert.rejects(prepareSkillUpdate('41',1,[{file:new File(['12345'],'SKILL.md'),path:'SKILL.md'}],limits),/数量或大小/)
    await assert.rejects(prepareSkillUpdate('41',1,[{file:new File(['a'],'SKILL.md'),path:'root/SKILL.md'},{file:new File(['b'],'skill.md'),path:'ROOT/skill.md'}],limits),/相对路径重复/)
    await assert.rejects(prepareSkillUpdate('41',1,[],limits),/请选择/)
  })
  assert.equal(called,false)
})

test('ZIP下载失败返回JSON错误，不保存成伪ZIP文件', async () => {
  const previous=downloaded
  await mocked(async()=>Response.json({status:'failure',message:'文件校验失败'},{status:409}),async()=>{
    await assert.rejects(downloadCreatorPackage('p1','技能'),/文件校验失败/)
  })
  assert.equal(downloaded,previous)
})

test('下载途中账号变化时不交付前一个账号的ZIP', async () => {
  const previous=downloaded
  await mocked(async()=>{
    useAuthStore.getState().setSession({token:'another-account',username:'other',alias:'Other'})
    return new Response(new Uint8Array([80,75,3,4]),{headers:{'Content-Type':'application/zip'}})
  },async()=>{await assert.rejects(downloadCreatorPackage('p1','技能'),/账号已改变|账号已切换|登录身份|重新操作/)} )
  assert.equal(downloaded,previous)
})

test('已结束和已提交的澄清不再显示', () => {
  const base={id:'a'.repeat(32),questions:[{question:'格式',options:[{label:'Excel'}]}],expires_at:'2020-01-01'}
  const expired=renderToStaticMarkup(React.createElement(UserQuestionCard,{question:{...base,status:'expired'}}))
  assert.equal(expired, '')
  const delivered=renderToStaticMarkup(React.createElement(UserQuestionCard,{question:{...base,status:'delivered',answers:{'格式':'Excel'}}}))
  assert.equal(delivered, '')
})

test('产出物展示转义不可信名称，不执行HTML', () => {
  const row={id:'p1',name:'<img src=x onerror=alert(1)>',files:[{path:'SKILL.md',size:10}],validation:{format_valid:true,contract_verified:false},suggested_context:{}}
  const html=renderToStaticMarkup(React.createElement(CreatorResultCards,{value:{packages:[row]}}))
  assert.match(html,/&lt;img/);assert.doesNotMatch(html,/<img src=x/)
})


test('任务状态同时保留交互澄清与技能创建信息', async () => {
  const clarification = { id: 'q42', questions: [{ question: '选择范围？', header: '范围', options: [{ label: '全部', description: '全部场景' }], multiSelect: false }] }
  const question = { id: 'creator-q', questions: [{ question: '技能名称？' }], status: 'pending' }
  const creatorResult = { packages: [], reports: [], optimization: null }
  await mocked(async () => success({ task_id: 42, status: 'waiting_input', message_id: 43, content: '', clarification, clarification_observed_at: '1234567890123456789', clarification_available: true, questions: [question], creator_result: creatorResult }), async () => {
    const task = await getChatTask(42)
    assert.deepEqual(task.clarification, clarification)
    assert.equal(task.clarificationObservedAt, '1234567890123456789')
    assert.equal(task.clarificationAvailable, true)
    assert.equal(task.questions[0].id, 'creator-q')
    assert.deepEqual(task.creatorResult, creatorResult)
  })
  const html = renderToStaticMarkup(React.createElement(ClarificationPanel, { clarification, submitting: false, onSubmit() {} }))
  assert.match(html, /选择范围/)
  assert.match(html, /提交回答/)
  assert.match(html, /disabled=""/)
})
