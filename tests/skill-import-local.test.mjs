import test from 'node:test'
import assert from 'node:assert/strict'
import { deflateRawSync } from 'node:zlib'
import { cacheSkillFiles, removeCachedSkill, mergeCachedSkills, decodeZipName } from '../src/lib/skillImportLocal.ts'
import { executeCachedSkill,validateCachedSkill,checkCachedSkillNames } from '../src/lib/skillImportExecution.ts'
import { useAuthStore } from '../src/stores/authStore.ts'

const limits={max_batch_bytes:200*1024*1024,max_file_bytes:50*1024*1024,max_skill_bytes:50*1024*1024,max_files:1000,max_skills:50,max_skill_files:100,expires_hours:24}
const response=data=>new Response(JSON.stringify({status:'success',data}),{headers:{'Content-Type':'application/json'}})
const session=()=>useAuthStore.getState().setSession({token:'test',username:'tester',alias:'Tester'})
function zip(entries,legacy=false) {
  const local=[],central=[]
  let offset=0
  for(const [name,body] of entries) {
    const filename=Buffer.isBuffer(name)?name:Buffer.from(name), content=Buffer.from(body), compressed=deflateRawSync(content)
    const header=Buffer.alloc(30), directory=Buffer.alloc(46)
    header.writeUInt32LE(0x04034b50);header.writeUInt16LE(20,4);header.writeUInt16LE(legacy?0:0x800,6);header.writeUInt16LE(8,8)
    header.writeUInt32LE(compressed.length,18);header.writeUInt32LE(content.length,22);header.writeUInt16LE(filename.length,26)
    directory.writeUInt32LE(0x02014b50);directory.writeUInt16LE(legacy?0:0x800,8);directory.writeUInt16LE(8,10)
    directory.writeUInt32LE(compressed.length,20);directory.writeUInt32LE(content.length,24);directory.writeUInt16LE(filename.length,28);directory.writeUInt32LE(offset,42)
    local.push(header,filename,compressed);central.push(directory,filename);offset+=header.length+filename.length+compressed.length
  }
  const index=Buffer.concat(central),end=Buffer.alloc(22)
  end.writeUInt32LE(0x06054b50);end.writeUInt16LE(entries.length,8);end.writeUInt16LE(entries.length,10);end.writeUInt32LE(index.length,12);end.writeUInt32LE(offset,16)
  return Buffer.concat([...local,index,end])
}
const upload=(path,body)=>({path,file:new File([body],path.split('/').pop())})
const filled=row=>({...row,name:row.name||'Skill',classId:'1',application:'app'})

test('结构识别工具仅分组文件，正式格式校验由上传接口执行',async()=>{
  const original=globalThis.fetch;let requests=0
  globalThis.fetch=async()=>{requests++;throw new Error('不允许请求')}
  try {
    const raw=upload('collection/one/SKILL.md','not a skill')
    const rows=await cacheSkillFiles([raw,upload('collection/two/SKILL.md','invalid YAML')],true,limits)
    assert.equal(rows.length,2);assert.equal(rows[0].status,'READY');assert.equal(rows[0].files[0].file,raw.file)
    const edited=rows.map(filled)
    assert.equal(removeCachedSkill(edited,edited[0].id).length,1)
    assert.equal(edited.reduce((all,row)=>removeCachedSkill(all,row.id),edited).length,0)
    assert.equal(requests,0)
  } finally {globalThis.fetch=original}
})

test('ZIP内多个技能在浏览器分行，保留原ZIP而非上传解压文件',async()=>{
  const original=upload('合集.zip',zip([['一/SKILL.md','bad'],['一/rules/a.txt','a'],['二/SKILL.md','bad']]))
  const rows=await cacheSkillFiles([original],false,limits)
  assert.deepEqual(rows.map(row=>row.name),['一','二'])
  assert.deepEqual(rows.map(row=>row.archiveRoot),['一','二'])
  assert.equal(rows[0].files[0].file,original.file);assert.equal(rows[1].files[0].file,original.file)
  const retained=removeCachedSkill(rows,rows[0].id);assert.equal(retained[0].name,'二')
})

test('目录内多个ZIP、嵌套ZIP及普通附件的ZIP只作本地结构识别',async()=>{
  const child=zip([['子技能/SKILL.md','body']])
  const rows=await cacheSkillFiles([upload('collection/a.zip',zip([['one/SKILL.md','a'],['one/assets/opaque.zip','not a zip']])),upload('collection/b.zip',zip([['inner.zip',child]]))],true,limits)
  assert.equal(rows.length,2)
  assert.equal(rows[0].fileCount,2)
  assert.equal(rows[1].archiveRoot,'inner.zip/子技能')
})

test('GBK中文ZIP名可预览，损坏ZIP和空MD由上传接口判定',async()=>{
  const gbk=Buffer.concat([Buffer.from('b2e2cad4','hex'),Buffer.from('/SKILL.md')])
  assert.equal(decodeZipName(gbk,0),'测试/SKILL.md')
  const rows=await cacheSkillFiles([upload('a.zip',zip([[gbk,'']],true)),upload('broken.zip','broken'),upload('manual.pdf','pdf')],false,limits)
  assert.equal(rows.length,3);assert.equal(rows[0].name,'测试');assert.ok(rows.every(row=>row.status==='READY'&&!row.errors.length))
})

test('替换浏览器缓存保留原技能编号及归属，移除不会删除后端技能',async()=>{
  const [cached]=await cacheSkillFiles([upload('old/SKILL.md','body')],true,limits)
  const old={...filled(cached),skillId:71,revision:3,receipt:{importId:'batch',itemId:'item'},uploaded:true}
  const fresh=await cacheSkillFiles([upload('new/SKILL.md','new body')],true,limits)
  const [updated]=mergeCachedSkills([],fresh,[old])
  assert.equal(updated.id,old.id);assert.equal(updated.skillId,71);assert.equal(updated.revision,3)
  assert.equal(updated.baseImportId,'batch');assert.equal(updated.uploaded,false);assert.equal(updated.name,old.name)
})

function candidate(overrides={}) {return {item_id:'server-item',valid:true,status:'READY',errors:[],skill_id:null,attachments:[],selection:{},...overrides}}
test('依赖提示不阻止导入草稿，并在确认及响应恢复后保留',async()=>{
  session();const original=globalThis.fetch
  const warnings=['运行环境要求已转换为文本','技能包缺少声明的脚本：scripts/a.py，请补齐后再调试']
  globalThis.fetch=async url=>{
    if(url.endsWith('/stage')) return response({import_id:'adapted',items:[candidate({warnings})]})
    if(url.endsWith('/confirm')) throw new TypeError('connection lost')
    if(url.includes('/status?')) return response({items:[candidate({status:'SUCCEEDED',skill_id:71,warnings})]})
    throw new Error(url)
  }
  try {
    const row=filled((await cacheSkillFiles([upload('SKILL.md','body')],false,limits))[0])
    const ready=await validateCachedSkill(row)
    assert.equal(ready.validated,true);assert.deepEqual(ready.errors,[]);assert.deepEqual(ready.warnings,warnings)
    const saved=await executeCachedSkill(ready,()=>{})
    assert.equal(saved.status,'SUCCEEDED');assert.deepEqual(saved.warnings,warnings)
  } finally {globalThis.fetch=original}
})
test('上传时校验可部分成功，只有点击开始导入才调用确认接口',async()=>{
  session();const original=globalThis.fetch;const calls=[]
  globalThis.fetch=async(url,options)=>{
    calls.push(url)
    if(url.endsWith('/stage')) {
      const file=options.body.getAll('files')[0]
      return response({import_id:file.name,items:[candidate(file.name==='bad.md'?{valid:false,status:'INVALID',errors:['缺少YAML头部']}:{})]})
    }
    if(url.endsWith('/confirm')) return response({items:[candidate({status:'SUCCEEDED',skill_id:71,revision:1})]})
    throw new Error(url)
  }
  try {
    const first=filled((await cacheSkillFiles([upload('SKILL.md','body')],false,limits))[0])
    const bad=filled((await cacheSkillFiles([upload('bad.md','bad')],false,limits))[0])
    assert.equal(calls.length,0)
    const ready=await validateCachedSkill(first)
    const failed=await validateCachedSkill(bad)
    assert.equal(ready.validated,true);assert.equal(failed.validated,false);assert.match(failed.errors[0],/YAML/)
    assert.deepEqual(calls,['/skills/import/stage','/skills/import/stage'])
    assert.equal((await executeCachedSkill(ready,()=>{})).skillId,71)
    assert.deepEqual(calls,['/skills/import/stage','/skills/import/stage','/skills/import/confirm'])
  } finally {globalThis.fetch=original}
})

test('返回编辑只在开始导入时按同一skill_id及修订号更新，不再上传文件',async()=>{
  session();const original=globalThis.fetch;const calls=[]
  const source=filled((await cacheSkillFiles([upload('SKILL.md','body')],false,limits))[0])
  const old={...source,skillId:71,revision:2,receipt:{importId:'batch',itemId:'server-item'},uploaded:true,validated:true}
  globalThis.fetch=async(url,options)=>{
    calls.push(url)
    if(url.endsWith('/restart')) return response({items:[candidate({skill_id:71,revision:2})]})
    if(url.endsWith('/confirm')) {assert.equal(JSON.parse(options.body).items[0].expected_revision,2);return response({items:[candidate({status:'SUCCEEDED',skill_id:71,revision:3})]})}
    throw new Error(url)
  }
  try {const saved=await executeCachedSkill({...old,name:'Renamed'},()=>{});assert.equal(saved.skillId,71);assert.equal(saved.revision,3);assert.deepEqual(calls,['/skills/import/restart','/skills/import/confirm'])}
  finally {globalThis.fetch=original}
})

test('确认响应中断时通过原回执查询，避免重试重复创建',async()=>{
  session();const original=globalThis.fetch;let progress
  const row=filled((await cacheSkillFiles([upload('SKILL.md','body')],false,limits))[0])
  globalThis.fetch=async url=>{
    if(url.endsWith('/stage')) return response({import_id:'batch',items:[candidate()]})
    if(url.endsWith('/confirm')) throw new TypeError('connection lost')
    if(url.includes('/status?')) return response({items:[candidate({status:'SUCCEEDED',skill_id:71,revision:1})]})
    throw new Error(url)
  }
  try {const ready=await validateCachedSkill(row);const saved=await executeCachedSkill(ready,value=>{progress=value});assert.equal(progress.receipt.importId,'batch');assert.equal(saved.skillId,71);assert.equal(saved.status,'SUCCEEDED')}
  finally {globalThis.fetch=original}
})

test('未通过上传校验的条目不能提交，填写页名称校验不调用确认接口',async()=>{
  session();const original=globalThis.fetch;const calls=[]
  const row=filled((await cacheSkillFiles([upload('SKILL.md','body')],false,limits))[0])
  globalThis.fetch=async(url)=>{calls.push(url);return response({valid:false,errors:{'server-item':['该技能名称已存在，请更换']}})}
  try {
    assert.equal((await executeCachedSkill(row,()=>{})).status,'FAILED')
    assert.equal(calls.length,0)
    const ready={...row,validated:true,uploaded:true,receipt:{importId:'temp-batch',itemId:'server-item'}}
    assert.match((await checkCachedSkillNames([ready]))[row.id][0],/已存在/)
    assert.deepEqual(calls,['/skills/import/check-names'])
  } finally {globalThis.fetch=original}
})

test('填写页同时检查批内重名，名称检查可缓存但开始前能强制复查',async()=>{
  session();const original=globalThis.fetch;let calls=0
  const base=filled((await cacheSkillFiles([upload('SKILL.md','body')],false,limits))[0])
  const one={...base,validated:true,receipt:{importId:'one',itemId:'first'}}
  const two={...one,id:'second-local',name:one.name.toUpperCase(),receipt:{importId:'two',itemId:'second'}}
  globalThis.fetch=async()=>{calls++;return response({valid:true,errors:{}})}
  try {
    const cache=new Map()
    assert.equal(Object.keys(await checkCachedSkillNames([one,two],cache)).length,2)
    assert.equal(calls,2)
    await checkCachedSkillNames([one,two],cache);assert.equal(calls,2)
    await checkCachedSkillNames([one,two]);assert.equal(calls,4)
  } finally {globalThis.fetch=original}
})
