// 服务端版本/权限替代旧前端造数流程；此处仅在测试中模拟HTTP边界。
import test from 'node:test'
import assert from 'node:assert/strict'
import React from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import PlatformAccount from '../src/components/common/PlatformAccount.tsx'
import { sessionIdleKey, useAuthStore } from '../src/stores/authStore.ts'
import { currentUser } from '../src/api/auth.ts'
import { useDeveloperStore } from '../src/stores/developerStore.ts'
import { listDeveloperSkills,createDeveloperSkill,updateDeveloperSkill,deleteDeveloperSkill,publishDeveloperSkill,
  getPlatformContext,persistSkillResources } from '../src/api/developerCenter.ts'
import { restoreSkillUploads } from '../src/api/skillArchive.ts'
import { validateInput } from '../src/api/developer.ts'
const session={token:'test-only-token',username:'test',alias:'测试用户'}
const form={classId:'1',name:'测试技能',technicalName:'skill-test',applicationIds:['*'],version:'999.0.0',
  description:'测试描述',instructions:'生成用例',resourceIds:[],uploadedResources:[],resourceUsage:'',revision:2}
const row={id:101,name:'测试技能',class_id:1,application_ids:['*'],version:'1.0.2',current_revision:3,
  skill_version_id:12,status:'草稿',creator_id:'1',creator_name:'测试用户',updated_at:'2026-10-24T10:00:00',
  description:'测试描述',instructions:'生成用例',resource_ids:[],uploaded_resources:[],knowledge_bases:[]}
const success=data=>Response.json({status:'success',data})
async function mocked(handler,work){
 const original=globalThis.fetch
 useAuthStore.getState().setSession(session);globalThis.fetch=handler
 try{return await work()}finally{globalThis.fetch=original;useAuthStore.getState().setSession(null)}
}

test('开发者中心初始没有前端示例技能，也没有浏览器持久化版本生成器',()=>{
 assert.deepEqual(useDeveloperStore.getState().implementations,[])
 assert.equal(useDeveloperStore.getState().save,undefined)
 assert.equal(useDeveloperStore.persist,undefined)
})
test('创建使用服务器返回的ID和版本，客户端版本不上传',async()=>{
 await mocked(async(url,options)=>{
  assert.equal(url,'/skills/developer/create-skill-draft');assert.equal(options.method,'POST')
  const body=JSON.parse(options.body);assert.equal(body.version,undefined);assert.equal(body.creator_id,undefined)
  assert.deepEqual(body.application_ids,['*']);return success(row)
 },async()=>{
  const item=await createDeveloperSkill(form)
  assert.equal(item.id,'101');assert.equal(item.version,'1.0.2');assert.equal(item.revision,3);assert.equal(item.skillVersionId,12)
 })
})
test('保存修改携带打开时的revision，后端冲突提示原样显示',async()=>{
 await mocked(async(url,options)=>{
  assert.equal(url,'/skills/developer/save-skill');assert.equal(options.method,'POST');assert.equal(JSON.parse(options.body).skill_id,101)
  assert.equal(JSON.parse(options.body).expected_revision,2)
  return Response.json({status:'failure',message:'技能已被修改，请刷新后重试'},{status:409})
 },async()=>{await assert.rejects(updateDeveloperSkill('101',form),/技能已被修改/)})
})
test('删除调用后端接口，不在浏览器伪造删除成功',async()=>{
 await mocked(async(url,options)=>{
  assert.equal(url,'/skills/developer/delete-skill-draft');assert.equal(options.method,'POST');assert.equal(JSON.parse(options.body).skill_id,101)
  return Response.json({status:'failure',message:'只有草稿可以删除'},{status:400})
 },async()=>{await assert.rejects(deleteDeveloperSkill('101'),/只有草稿/)})
})
test('上线完全由后端校验，前端passed标签不能代替当前版本通过记录',async()=>{
 await mocked(async()=>Response.json({status:'failure',message:'当前版本尚未取得沙箱调试通过结果，不能上线'},{status:409}),
  async()=>{await assert.rejects(publishDeveloperSkill('101'),/不能上线/)})
})
test('刷新通过接口取得列表和目录，空结果保持空白',async()=>{
 await mocked(async(url)=>success(url.includes('metadata')?{skill_classes:[],applications:[]}:[]),async()=>{
  await useDeveloperStore.getState().load()
  assert.deepEqual(useDeveloperStore.getState().implementations,[])
  assert.deepEqual(await listDeveloperSkills(),[])
 })
})
test('平台身份由认证接口返回，当前账号会话可清除且入口不写死团队',async()=>{
 await mocked(async(url)=>{assert.equal(url,'/skills/developer/get-current-user');return success({id:'1',name:'系统管理员'})},async()=>{
  assert.deepEqual(await getPlatformContext(),{id:'1',name:'系统管理员'})
  assert.deepEqual(useAuthStore.getState().session,session)
  // SSR读取Zustand初始快照；当前登录身份通过实际store验证，不模拟浏览器hydration。
  const account=renderToStaticMarkup(React.createElement(PlatformAccount))
  assert.match(account,/退出登录/)
  assert.doesNotMatch(account,/当前团队：|测试一组/)
  useAuthStore.getState().clearSession()
  assert.equal(useAuthStore.getState().session,null)
  assert.equal(JSON.parse(sessionStorage.getItem('znfwdd-session')).state.session,null)
  assert.match(renderToStaticMarkup(React.createElement(PlatformAccount)),/未登录/)
 })
})
test('重新登录从当前时间计空闲，补全用户资料和刷新都保留该时间', () => {
  const old = String(Date.now() - 8 * 60 * 60 * 1000)
  const key = `platform-idle:${session.username}`
  localStorage.setItem(key, old)
  localStorage.setItem('platform-idle:1', old)
  try {
    const auth = useAuthStore.getState()
    assert.equal(sessionIdleKey({ ...session, userId: '1' }), 'platform-idle:1')
    auth.startSession(session)
    const current = useAuthStore.getState().session
    assert.ok(current.signedInAt > Number(old))
    assert.equal(localStorage.getItem(key), String(current.signedInAt))
    auth.setSession({ ...current, userId: '1' })
    useAuthStore.persist.rehydrate()
    assert.equal(sessionIdleKey(useAuthStore.getState().session), key)
    assert.equal(localStorage.getItem(key), String(current.signedInAt))
  } finally {
    useAuthStore.getState().clearSession()
    localStorage.removeItem(key)
    localStorage.removeItem('platform-idle:1')
  }
})

test('401与非JSON响应提供明确错误，不当作空列表',async()=>{
 await mocked(async()=>Response.json({},{status:401}),async()=>{
  await assert.rejects(listDeveloperSkills(),/凭证已失效/)
  assert.equal(useAuthStore.getState().session,null)
 })
 await mocked(async()=>new Response('<html>error</html>'),async()=>{
  await assert.rejects(listDeveloperSkills(),/返回格式异常/)
 })
})

test('登录验证服务不可用时保留刚登录的会话，允许重试',async()=>{
 await mocked(async()=>Response.json({status:'failure',code:'500500',message:'登录验证服务暂不可用，请稍后重试。'},{status:503}),async()=>{
  await assert.rejects(currentUser(),/登录验证服务暂不可用/)
  assert.deepEqual(useAuthStore.getState().session,session)
 })
})
test('挂载原文件可从服务器恢复，无需依赖浏览器缓存',async()=>{
 const source={id:'file:1',fileId:1,name:'需求.md',size:6,lastModified:0,category:'参考资料',savedCategory:'参考资料',downloadUrl:'/skills/developer/download-resource-file?file_id=1'}
 await mocked(async(url)=>{assert.equal(url,source.downloadUrl);return new Response('原始需求')},async()=>{
  const restored=await restoreSkillUploads({...form,uploadedResources:[source]})
  assert.equal(await restored.references[0].file.text(),'原始需求')
 })
})
test('新挂载文件先上传并保存用途，表单仅引用服务端文件编号',async()=>{
 const file=new File(['需求'],'new.md');const selected={id:'browser-only',name:file.name,size:file.size,lastModified:0,category:'参考资料'}
 await mocked(async(url,options)=>{
  assert.equal(url,'/skills/developer/upload-resource-files');assert.ok(options.body instanceof FormData)
  assert.equal(options.headers['Content-Type'],undefined)
  assert.deepEqual(JSON.parse(options.body.get('categories')),['参考资料'])
  return success([{...selected,id:'file:8',fileId:8}])
 },async()=>{
  const saved=await persistSkillResources({...form,resourceUsage:'参考',uploadedResources:[selected]}, {references:[{id:selected.id,file}],scripts:[]})
  assert.equal(saved.uploadedResources[0].fileId,8)
  assert.equal(saved.uploadedResources[0].savedCategory,'参考资料')
 })
})
test('已有挂载不重复上传，保留文件编号',async()=>{
 const source={id:'file:8',fileId:8,name:'需求.md',category:'参考资料',savedCategory:'参考资料'}
 await mocked(async()=>{throw Error('不应上传')},async()=>{
  const saved=await persistSkillResources({...form,uploadedResources:[source]},{references:[],scripts:[]})
  assert.equal(saved.uploadedResources[0].fileId,8)
 })
})
test('调试至少有对话或文件；旧粘贴字段不能代替真实输入',()=>{
 assert.throws(()=>validateInput({...form,resourceIds:['mounted']},{conversation:'  \n　',documents:[]}),/至少提供一项/)
 assert.throws(()=>validateInput(form,{conversation:'',documentText:'旧内容',documents:[]}),/至少提供一项/)
 validateInput(form,{conversation:'生成登录用例',documents:[]})
 validateInput(form,{conversation:'',documents:[{id:'document'}]})
})
