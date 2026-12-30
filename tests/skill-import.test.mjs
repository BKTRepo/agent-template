import test from 'node:test'
import assert from 'node:assert/strict'
import { prepareSkillImport, confirmSkillImport, restartSkillImport, checkSkillImportNames, getSkillImport, readDroppedSkills } from '../src/api/skillImport.ts'
import { useAuthStore } from '../src/stores/authStore.ts'
import { copySkillForm } from '../src/lib/skillModel.ts'
import { SkillImportNavigation } from '../src/components/developer/SkillImportDialog.tsx'
import React from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import ImportWarnings from '../src/components/developer/ImportWarnings.tsx'

test('导入提示以文本展示，不执行包内内容或隐藏缺失依赖',()=>{
  assert.equal(renderToStaticMarkup(React.createElement(ImportWarnings)), '')
  const html=renderToStaticMarkup(React.createElement(ImportWarnings,{warnings:['缺少 scripts/a.py','<script>alert(1)</script>']}))
  assert.match(html,/缺少 scripts\/a.py/)
  assert.match(html,/&lt;script&gt;/)
  assert.doesNotMatch(html,/<script>/)
})

const success = data => new Response(JSON.stringify({ status: 'success', data }), { headers: { 'Content-Type': 'application/json' } })
function session() { useAuthStore.getState().setSession({ token: 'test-import-token', username: 'tester', alias: 'Tester' }) }
test('目录上传保留逐文件相对路径，不提交绝对路径或用户身份', async () => {
  session()
  const original = globalThis.fetch
  globalThis.fetch = async (url, options) => {
    assert.equal(url, '/skills/import/prepare')
    assert.equal(options.method, 'POST')
    assert.equal(options.headers.token, 'test-import-token')
    assert.equal(options.headers['Content-Type'], undefined)
    const manifest = JSON.parse(options.body.get('manifest'))
    assert.deepEqual(manifest, { upload_mode: 'directory', files: [{ index: 0, path: 'skill/SKILL.md' }, { index: 1, path: 'skill/data/config.json' }] })
    assert.deepEqual(options.body.getAll('files').map(file => file.name), ['SKILL.md', 'config.json'])
    return success({ import_id: 'batch', items: [] })
  }
  try { await prepareSkillImport([{ file: new File(['md'], 'SKILL.md'), path: 'skill/SKILL.md' }, { file: new File(['{}'], 'config.json'), path: 'skill/data/config.json' }], 'directory') }
  finally { globalThis.fetch = original }
})
test('批次确认使用数字大类和应用标识，部分失败结果保持原样', async () => {
  session()
  const original = globalThis.fetch
  const result = { import_id: 'batch', items: [{ status: 'SUCCEEDED', skill_id: 9 }, { status: 'FAILED', errors: ['重名'] }] }
  globalThis.fetch = async (url, options) => {
    if (url.includes('/status?')) { assert.equal(url, '/skills/import/status?import_id=batch'); return success(result) }
    assert.equal(url, '/skills/import/confirm')
    assert.deepEqual(JSON.parse(options.body), { import_id: 'batch', items: [{ item_id: 'one', name: 'Skill', class_id: 3, application_paso: 'app' }] })
    return success(result)
  }
  try {
    assert.deepEqual(await confirmSkillImport('batch', [{ item_id: 'one', name: 'Skill', class_id: 3, application_paso: 'app' }]), result)
    assert.deepEqual(await getSkillImport('batch'), result)
  } finally { globalThis.fetch = original }
})
test('拖入文件夹读取所有分页，保留子目录并限制文件数量', async () => {
  const file = name => ({ kind: 'file', webkitGetAsEntry: () => ({ name, isFile: true, file: resolve => resolve(new File(['x'], name)) }) })
  const first = file('SKILL.md').webkitGetAsEntry()
  const second = file('config.json').webkitGetAsEntry()
  let page = 0
  const items = [{ kind: 'file', webkitGetAsEntry: () => ({ name: 'skill', isDirectory: true, createReader: () => ({ readEntries: resolve => resolve([[first], [second], []][page++]) }) }) }]
  const result = await readDroppedSkills(items, 10)
  assert.equal(result.directory, true)
  assert.deepEqual(result.files.map(row => row.path), ['skill/SKILL.md', 'skill/config.json'])
  page = 0
  await assert.rejects(readDroppedSkills(items, 1), /最多上传/)
})
test('导入技能编辑时不通过正则改写多行YAML，附件路径和定义来源保持完整', () => {
  const markdown = '---\nname: imported\ndescription: |\n  Multi line\nlicense: MIT\n---\nBody'
  const form = { name:'Skill',classId:'1', technicalName:'imported',system:'',team:'',version:'',modelTier:'',description:'Updated',instructions:'New body',resourceIds:[],definitionOrigin:'import',skillMarkdown:markdown,uploadedResources:[{id:'binding:1',fileId:1,relativePath:'data/a.json'}] }
  const next = copySkillForm(form, '')
  assert.equal(next.skillMarkdown, markdown)
  assert.equal(next.definitionOrigin, 'import')
  assert.equal(next.uploadedResources[0].relativePath, 'data/a.json')
})

test('普通项目目录缺少SKILL.md时在上传前明确提示，不发送请求', async () => {
  session()
  const original = globalThis.fetch
  let requests = 0
  globalThis.fetch = async () => { requests++; throw new Error('不应发送') }
  try {
    await assert.rejects(prepareSkillImport([{file:new File(['print(1)'],'main.py'),path:'工单项目/main.py'}],'directory'), /未找到SKILL.md/)
    assert.equal(requests,0)
  } finally { globalThis.fetch = original }
})
test('文件读取失败和上传连接中断分别提示，不判断后端未启动', async () => {
  session()
  const original = globalThis.fetch
  globalThis.fetch = async () => { throw new TypeError('Failed to fetch') }
  try {
    const unreadable = { name:'SKILL.md', slice: () => ({ arrayBuffer: async () => { throw new DOMException('Changed','NotReadableError') } }) }
    await assert.rejects(prepareSkillImport([{file:unreadable,path:'skill/SKILL.md'}],'directory'), /无法读取/)
    await assert.rejects(prepareSkillImport([{file:new File(['md'],'SKILL.md'),path:'skill/SKILL.md'}],'directory'), error => error.statusCode === 0 && /上传未完成/.test(error.message) && !/后端.*启动/.test(error.message))
  } finally { globalThis.fetch = original }
})

test('文件夹内多个ZIP交给后端逐包校验', async () => {
  session()
  const original=globalThis.fetch
  let called=false
  globalThis.fetch=async (url,options) => {
    called=true
    assert.equal(JSON.parse(options.body.get('manifest')).upload_mode,'directory')
    assert.equal(options.body.getAll('files').length,2)
    return success({items:[]})
  }
  try {
    await prepareSkillImport([{file:new File(['zip'],'一.zip'),path:'2026-11/一.zip'},{file:new File(['zip'],'二.zip'),path:'2026-11/二.zip'}],'directory')
    assert.equal(called,true)
  } finally {globalThis.fetch=original}
})

test('选择含多个ZIP的文件夹时交给后端识别，保留压缩包路径', async () => {
  session()
  const original = globalThis.fetch
  let called = false
  globalThis.fetch = async (url, options) => {
    called = true
    const manifest = JSON.parse(options.body.get('manifest'))
    assert.equal(manifest.upload_mode, 'directory')
    assert.deepEqual(manifest.files.map(row => row.path), ['2026-11/04-用例.zip','2026-11/05-接口.zip'])
    return success({ import_id:'batch',items:[] })
  }
  try {
    await prepareSkillImport([{file:new File(['zip'],'04-用例.zip'),path:'2026-11/04-用例.zip'},{file:new File(['zip'],'05-接口.zip'),path:'2026-11/05-接口.zip'}], 'directory')
    assert.equal(called,true)
  } finally { globalThis.fetch=original }
})

test('空选择、错误ZIP入口和超限文件在请求前拦截', async () => {
  session()
  const original = globalThis.fetch
  let requests = 0
  globalThis.fetch = async () => { requests++; return success({ items: [] }) }
  const limits = { max_file_bytes: 4, max_batch_bytes: 6, max_files: 2 }
  try {
    await assert.rejects(prepareSkillImport([], 'file'), /请选择/)
    await assert.rejects(prepareSkillImport([{file:new File(['md'],'SKILL.md'),path:'SKILL.md'}], 'zip'), /ZIP/)
    await assert.rejects(prepareSkillImport([{file:new File(['12345'],'skill.zip'),path:'skill.zip'}], 'zip', limits), /单文件大小/)
    await assert.rejects(prepareSkillImport([{file:new File(['1234'],'SKILL.md'),path:'s/SKILL.md'}, {file:new File(['123'],'a.txt'),path:'s/a.txt'}], 'directory', limits), /总大小/)
    await assert.rejects(prepareSkillImport(['SKILL.md','a.txt','b.txt'].map(name => ({file:new File(['x'],name),path:'s/'+name})), 'directory', limits), /最多/)
    assert.equal(requests, 0)
    await prepareSkillImport([{file:new File(['1234'],'SKILL.md'),path:'s/SKILL.md'}, {file:new File(['12'],'a.txt'),path:'s/a.txt'}], 'directory', limits)
    assert.equal(requests, 1)
  } finally { globalThis.fetch = original }
})

test('后端校验失败原样显示业务原因，不转换成网络错误', async () => {
  session()
  const original = globalThis.fetch
  globalThis.fetch = async () => new Response(JSON.stringify({status:'failure',message:'文件或目录名称已损坏，请重新打包'}), {status:400,headers:{'Content-Type':'application/json'}})
  try {
    await assert.rejects(prepareSkillImport([{file:new File(['zip'],'skill.zip'),path:'skill.zip'}], 'zip'), /名称已损坏/)
  } finally { globalThis.fetch = original }
})

test('拖入空文件夹、不可读取条目与过长路径有明确结果', async () => {
  const empty = [{kind:'file',webkitGetAsEntry:()=>({name:'empty',isDirectory:true,createReader:()=>({readEntries:resolve=>resolve([])})})}]
  assert.deepEqual(await readDroppedSkills(empty,10), {directory:true,files:[]})
  await assert.rejects(readDroppedSkills([{kind:'file',webkitGetAsEntry:()=>null}],10), /无法读取/)
  await assert.rejects(readDroppedSkills([{kind:'file',webkitGetAsEntry:()=>({name:'x'.repeat(256),isFile:true})}],10), /路径过长/)
  await assert.rejects(readDroppedSkills([{kind:'file',webkitGetAsEntry:()=>({name:'a',isFile:true,file:(_resolve,reject)=>reject(new Error('读取失败'))})}],10), /读取失败/)
})

function navigation(step, statuses, overrides = {}) {
  const actions = []
  const props = {step, rows: (statuses ?? []).map(status => ({status,validated:true})), busy:false, initializing:false,
    onStep: value => actions.push(value), onBack: () => actions.push('back'), onConfirm: () => actions.push('confirm'), onClose: () => actions.push('close'),
    ...overrides}
  const tree = SkillImportNavigation(props)
  const buttons = []
  function visit(node) {
    if (Array.isArray(node)) { node.forEach(visit); return }
    if (node?.type === 'button') buttons.push(node)
    else if (node?.props) visit(node.props.children)
  }
  visit(tree)
  return {actions,buttons,find:label => buttons.find(button => button.props.children === label)}
}

test('成功、部分失败、全部失败的结果页都只保留上一步与完成', () => {
  for (const statuses of [['SUCCEEDED','SUCCEEDED'],['SUCCEEDED','FAILED'],['FAILED','FAILED']]) {
    const view = navigation(3,statuses)
    assert.deepEqual(view.buttons.map(button => button.props.children),['上一步','完成'])
    view.find('上一步').props.onClick()
    view.find('完成').props.onClick()
    assert.deepEqual(view.actions,['back','close'])
  }
  const fresh = navigation(1,undefined)
  assert.equal(fresh.find('下一步').props.disabled,true)
})

test('部分失败通过上一步返回填写页后重新导入', () => {
  const result = navigation(3,['SUCCEEDED','FAILED'])
  result.find('上一步').props.onClick()
  assert.deepEqual(result.actions,['back'])
  const edit = navigation(2,['SUCCEEDED','FAILED'])
  edit.find('上一步').props.onClick()
  edit.find('开始导入').props.onClick()
  assert.deepEqual(edit.actions,['back','confirm'])
})

test('返回后缓存仍在，下一步只切换到填写页', () => {
  const edit = navigation(2,['READY'])
  edit.find('上一步').props.onClick()
  assert.deepEqual(edit.actions,['back'])
  const completed = navigation(1,['SUCCEEDED'])
  assert.equal(completed.find('下一步').props.disabled,false)
  completed.find('下一步').props.onClick()
  assert.deepEqual(completed.actions,[2])
})

test('返回上一步保留同一批次和唯一技能编号', async () => {
  session()
  const original = globalThis.fetch
  globalThis.fetch = async (url, options) => {
    assert.equal(url,'/skills/import/restart')
    assert.equal(options.method,'POST')
    assert.deepEqual(JSON.parse(options.body),{import_id:'old-batch'})
    return success({import_id:'old-batch',items:[{status:'READY',skill_id:71,selection:{expected_revision:2}}]})
  }
  try { const result=await restartSkillImport('old-batch'); assert.equal(result.import_id,'old-batch'); assert.equal(result.items[0].skill_id,71); assert.equal(result.items[0].selection.expected_revision,2) }
  finally { globalThis.fetch = original }
})

test('填写页重名检查只传候选和名称，返回对应行的错误', async () => {
  session()
  const original=globalThis.fetch
  globalThis.fetch=async (url,options) => {
    assert.equal(url,'/skills/import/check-names')
    assert.equal(options.method,'POST')
    assert.deepEqual(JSON.parse(options.body),{import_id:'batch',items:[{item_id:'one',name:'Existing'}]})
    return success({valid:false,errors:{one:['该技能名称已存在，请更换']}})
  }
  try {assert.deepEqual((await checkSkillImportNames('batch',[{item_id:'one',name:'Existing'}])).errors,{one:['该技能名称已存在，请更换']})}
  finally {globalThis.fetch=original}
})

test('重新选择文件携带原批次，后端按原skill_id更新', async () => {
  session()
  const original=globalThis.fetch
  globalThis.fetch=async (_url,options) => {
    assert.equal(JSON.parse(options.body.get('manifest')).replaces_import_id,'original-batch')
    return success({import_id:'replacement',items:[{skill_id:71}]})
  }
  try {assert.equal((await prepareSkillImport([{file:new File(['md'],'SKILL.md'),path:'SKILL.md'}],'file',undefined,'original-batch')).items[0].skill_id,71)}
  finally {globalThis.fetch=original}
})

test('忙碌时禁用导航，本地缓存不使用后端批次有效期限制', () => {
  const busy = navigation(3,['FAILED'],{busy:true})
  assert.ok(busy.buttons.every(button => button.props.disabled))
  const failed = navigation(3,['FAILED'])
  assert.equal(failed.find('上一步').props.disabled,false)
  assert.equal(failed.find('完成').props.disabled,false)
})

test('格式未通过不能下一步，名称检查须由开始导入按钮触发',()=>{
  assert.equal(navigation(1,[],{rows:[{status:'FAILED',validated:false}]}).find('下一步').props.disabled,true)
  assert.equal(navigation(1,[],{rows:[{status:'FAILED',validated:false},{status:'READY',validated:true}]}).find('下一步').props.disabled,false)
  const view=navigation(2,['READY'])
  assert.equal(view.find('开始导入').props.disabled,false)
  view.find('开始导入').props.onClick()
  assert.deepEqual(view.actions,['confirm'])
})
