import test from 'node:test'
import assert from 'node:assert/strict'
import React from 'react'
import {renderToStaticMarkup} from 'react-dom/server'
import {classesForStage,classAfterStageChange,validateSkillClass,hasSkillClassChanges} from '../src/lib/skillClass.ts'
import {getSkillClassMetadata,listSkillClasses,saveSkillClass,removeSkillClass,publishSkillClass} from '../src/api/skillClasses.ts'
import {listCatalogSkills} from '../src/api/skillCatalog.ts'
import {useAuthStore} from '../src/stores/authStore.ts'
import SkillClassDetailDialog from '../src/components/developer/classes/SkillClassDetailDialog.tsx'
import CatalogClassDetailDialog from '../src/components/skills/CatalogClassDetailDialog.tsx'
import SkillClassDeleteDialog from '../src/components/developer/classes/SkillClassDeleteDialog.tsx'
import SkillClassPanel, {SkillClassStageBar} from '../src/components/developer/classes/SkillClassPanel.tsx'
import SkillClassFormDialog from '../src/components/developer/classes/SkillClassFormDialog.tsx'
import {useSkillClassStore} from '../src/stores/skillClassStore.ts'
import {linkedCatalogOptions,linkedMountOptions} from '../src/lib/catalogFilters.ts'
import AssistantResourcePicker from '../src/components/assistant/AssistantResourcePicker.tsx'
import KnowledgeMountDialog from '../src/components/developer/KnowledgeMountDialog.tsx'
import SkillsPage from '../src/pages/SkillsPage.tsx'
import DeveloperPage from '../src/pages/DeveloperPage.tsx'
import {useDeveloperStore} from '../src/stores/developerStore.ts'

const classes=[{id:'1',name:'规划',test_stage_id:1},{id:'2',name:'设计',test_stage_id:2}]
const form={name:'新大类',test_stage_id:1,description:'说明',input_description:'输入',output_description:'输出',template:'# Steps\nDo work'}
const response=data=>new Response(JSON.stringify({status:'success',data}),{headers:{'Content-Type':'application/json'}})
const row={...form,id:'8',class_code:'class-8',test_stage_name:'测试规划',test_stage_code:'planning',revision:3,
  input_schema:null,output_schema:null,creator_login_name:'u1',maintainer_name:'维护用户',implementation_count:0,
  created_time:null,updated_time:null,is_enabled:true,is_mine:true,can_edit:true,can_delete:true,delete_disabled_reason:null,
  publication_status:'DRAFT',published_revision:null,published_at:null,has_unpublished_changes:false,can_publish:true,can_create_implementation:false}

test('阶段筛选、全部恢复及切换时只清除不匹配大类',()=>{
  assert.deepEqual(classesForStage(classes,'2').map(x=>x.id),['2'])
  assert.equal(classesForStage(classes,'').length,2)
  assert.equal(classAfterStageChange(classes,'2','1'),'')
  assert.equal(classAfterStageChange(classes,'2','2'),'2')
})
test('阶段、大类、维护人按另外两项联动，使用完整目录关系而非分页结果',()=>{
  const stages=[{id:'1',name:'规划'},{id:'2',name:'设计'},{id:'3',name:'执行'}]
  const metadata={skill_classes:[{id:'a',name:'A',test_stage_id:1,is_enabled:true},{id:'b',name:'B',test_stage_id:2,is_enabled:true},
    {id:'zero',name:'零实现',test_stage_id:2,is_enabled:true},{id:'off',name:'已停用',test_stage_id:1,is_enabled:false}],
    applications:[],maintainers:[{id:'alice',name:'Alice'},{id:'bob',name:'Bob'}],
    filter_relations:[{class_id:'a',maintainer:'alice'},{class_id:'a',maintainer:'bob'},
      {class_id:'b',maintainer:'alice'},{class_id:'zero',maintainer:''},{class_id:'off',maintainer:'bob'}]}
  const ids=rows=>rows.map(row=>row.id)
  let options=linkedCatalogOptions(metadata,stages,{testStageId:'',classId:'',maintainer:'alice'})
  assert.deepEqual(ids(options.classes),['a','b']);assert.deepEqual(ids(options.stages),['1','2'])
  options=linkedCatalogOptions(metadata,stages,{testStageId:'2',classId:'',maintainer:''})
  assert.deepEqual(ids(options.classes),['b','zero']);assert.deepEqual(ids(options.maintainers),['alice'])
  options=linkedCatalogOptions(metadata,stages,{testStageId:'',classId:'a',maintainer:''})
  assert.deepEqual(ids(options.stages),['1']);assert.deepEqual(ids(options.maintainers),['alice','bob'])
  options=linkedCatalogOptions(metadata,stages,{testStageId:'',classId:'b',maintainer:'alice'})
  assert.deepEqual(ids(options.stages),['2']);assert.deepEqual(ids(options.maintainers),['alice'])
  options=linkedCatalogOptions(metadata,stages,{testStageId:'2',classId:'',maintainer:'alice'})
  assert.deepEqual(ids(options.classes),['b'])
  options=linkedCatalogOptions(metadata,stages,{testStageId:'',classId:'zero',maintainer:''})
  assert.deepEqual(ids(options.stages),['2']);assert.deepEqual(options.maintainers,[])
  options=linkedCatalogOptions(metadata,stages,{testStageId:'',classId:'',maintainer:''},true)
  assert.deepEqual(ids(options.classes),['a','b','zero']);assert.deepEqual(ids(options.stages),['1','2','3'])
})

test('知识库挂载的阶段和大类双向限制，清空后恢复选项',()=>{
  const stages=[{id:'1',name:'规划'},{id:'2',name:'设计'}]
  assert.deepEqual(linkedMountOptions(classes,stages,{classId:'2',testStageId:''}).stages,[stages[1]])
  assert.deepEqual(linkedMountOptions(classes,stages,{classId:'',testStageId:'1'}).classes,[classes[0]])
  assert.deepEqual(linkedMountOptions(classes,stages,{classId:'',testStageId:''}),{classes,stages})
})

test('加载 Skill 到对话台的四个筛选项统一使用可搜索下拉框',()=>{
  const picker=renderToStaticMarkup(React.createElement(AssistantResourcePicker,{kind:'skills',selected:[],busy:false,onSkill(){},onKnowledge(){},onClose(){}}))
  for (const label of ['助手测试阶段', '助手技能大类', '助手所属应用', '助手维护人']) {
    assert.match(picker, new RegExp(`<input[^>]*role="combobox"[^>]*aria-label="${label}"`))
  }
})

test('技能中心和知识库挂载的测试阶段使用原生选择框，挂载筛选去掉全部前缀',()=>{
  const mount=renderToStaticMarkup(React.createElement(KnowledgeMountDialog,{kb:{id:'kb',name:'知识库'},onClose(){}}))
  assert.match(mount,/<select[^>]*aria-label="挂载目标测试阶段"/)
  assert.match(mount,/<option value=""[^>]*>技能大类<\/option>/)
  assert.doesNotMatch(mount,/全部技能类|全部技能大类|全部测试阶段|全部应用/)
  const catalog=renderToStaticMarkup(React.createElement(SkillsPage))
  assert.match(catalog,/<select[^>]*aria-label="测试阶段"/)
})

test('大类字段边界及必填输出按新规则校验',()=>{
  assert.deepEqual(validateSkillClass(form),{})
  for(const [field,value] of [['name','x'.repeat(21)],['description','x'.repeat(501)],['input_description',' '],['output_description','x'.repeat(201)],['output_description','   '],['test_stage_id',0],['template',' ']]) {
    assert.ok(validateSkillClass({...form,[field]:value})[field])
  }
})

test('保存比较忽略普通文本首尾空白和换行编码，但保留模板空格含义',()=>{
  assert.equal(hasSkillClassChanges(form,row),false)
  assert.equal(hasSkillClassChanges({...form,name:' '+form.name+' ',description:'\n说明\n'},row),false)
  assert.equal(hasSkillClassChanges({...form,template:form.template.replace(/\n/g,'\r\n')},row),false)
  for(const field of ['name','description','input_description','output_description','template']){
    assert.equal(hasSkillClassChanges({...form,[field]:form[field]+'x'},row),true,field)
  }
  assert.equal(hasSkillClassChanges({...form,template:form.template+' '},row),true)
  assert.equal(hasSkillClassChanges({...form,test_stage_id:2},row),true)
  const restored={...form,name:'改名'};restored.name=form.name
  assert.equal(hasSkillClassChanges(restored,row),false)
})

test('编辑初始内容未变化时保存按钮禁用并说明无需保存',()=>{
  useSkillClassStore.setState({stages:[{id:'1',code:'planning',name:'测试规划',description:'说明'}]})
  const markup=renderToStaticMarkup(React.createElement(SkillClassFormDialog,{existing:row,defaultStageId:'',onClose(){},onSaved(){}}))
  assert.match(markup,/内容未修改，无需保存/)
  assert.match(markup,/<button[^>]*disabled=""[^>]*>保存修改<\/button>/)
})
test('大类请求使用GET查询及POST正文，编号和版本为数字且不提交维护人',async()=>{
  useAuthStore.getState().setSession({token:'test',username:'u1',alias:'User'})
  const original=globalThis.fetch,calls=[]
  globalThis.fetch=async(url,options)=>{
    calls.push([url,options])
    if(url.includes('/get-metadata'))return response({test_stages:[{id:1,name:'规划',code:'planning'}],skill_classes:[{id:8,name:'新大类'}]})
    if(url.includes('/classes/list?'))return response({items:[row],summary:{stages:[{id:1,count:1}]},total:1})
    if(url.includes('/catalog/list-skills?'))return response({items:[],total:0,pages:1,page:1})
    return response(row)
  }
  try {
    assert.equal((await getSkillClassMetadata()).test_stages[0].id,'1')
    await listSkillClasses('2',3)
    assert.match(calls[1][0],/test_stage_id=2/);assert.match(calls[1][0],/page=3/)
    await saveSkillClass(form,row)
    const body=JSON.parse(calls[2][1].body)
    assert.equal(body.class_id,8);assert.equal(body.expected_revision,3)
    assert.equal(body.create_user_login_name,undefined)
    await removeSkillClass(row)
    assert.deepEqual(JSON.parse(calls[3][1].body),{class_id:8,expected_revision:3})
    await listCatalogSkills({name:'',classId:'',system:'',maintainer:'',testStageId:'2'})
    assert.match(calls[4][0],/test_stage_id=2/)
    await publishSkillClass(row)
    assert.equal(calls[5][0],'/skills/classes/publish')
    assert.equal(calls[5][1].method,'POST')
    assert.deepEqual(JSON.parse(calls[5][1].body),{class_id:8,expected_revision:3})
  } finally {globalThis.fetch=original}
})
test('开发者详情和技能中心详情展示分离，前者按本人权限显示编辑',()=>{
  const developer=renderToStaticMarkup(React.createElement(SkillClassDetailDialog,{row,onClose(){},onEdit(){}}))
  assert.match(developer,/维护人/);assert.match(developer,/实现数/);assert.match(developer,/更新时间/)
  assert.match(developer,/>编辑</);assert.doesNotMatch(developer,/Skill 模板/)
  const readonly=renderToStaticMarkup(React.createElement(SkillClassDetailDialog,{row:{...row,can_edit:false},onClose(){},onEdit(){}}))
  assert.doesNotMatch(readonly,/>编辑</)
  const catalog=renderToStaticMarkup(React.createElement(CatalogClassDetailDialog,{row,onClose(){}}))
  assert.match(catalog,/输入规定/);assert.match(catalog,/输出规定/);assert.match(catalog,/Skill 模板/);assert.match(catalog,/>复制</)
  assert.doesNotMatch(catalog,/维护人|实现数|更新时间/)
})

test('详情只保留关闭和本人编辑入口，待发布修改显示草稿且不提供发布按钮',()=>{
  const props={row,onClose(){},onEdit(){},onPublish(){},error:'发布前请补全输出描述'}
  const draft=renderToStaticMarkup(React.createElement(SkillClassDetailDialog,props))
  assert.doesNotMatch(draft,/>发布<|>重新发布</);assert.match(draft,/role="alert">发布前请补全输出描述/)
  const pending=renderToStaticMarkup(React.createElement(SkillClassDetailDialog,{...props,row:{...row,publication_status:'PUBLISHED',has_unpublished_changes:true}}))
  assert.match(pending,/<dd>草稿<\/dd>/)
  assert.doesNotMatch(pending,/>发布<|>重新发布</)
  const readonly=renderToStaticMarkup(React.createElement(SkillClassDetailDialog,{...props,row:{...row,can_edit:false,can_publish:false}}))
  assert.doesNotMatch(readonly,/>编辑<|>发布<|>重新发布</)
})


test('删除弹窗去掉恢复入口和编号，有草稿关联时显示准确提示且不能确认删除',()=>{
  const reason='该大类下还有 3 个实现，需先清理后才能删除'
  for(const blocked of [false,true]){
    const markup=renderToStaticMarkup(React.createElement(SkillClassDeleteDialog,{row:{...row,can_delete:!blocked,
      implementation_count:0,delete_disabled_reason:blocked?reason:null},busy:false,error:'',onClose(){},onConfirm(){}}))
    assert.match(markup,/删除后从有效大类列表移除/)
    assert.doesNotMatch(markup,/本期不提供恢复入口|class-8/)
    if(blocked){
      assert.match(markup,new RegExp(reason));assert.doesNotMatch(markup,/确认删除|即将删除|没有实现类/)
    }else{
      assert.match(markup,/确认删除/);assert.match(markup,/该大类下没有实现类/)
    }
  }
  const detail=renderToStaticMarkup(React.createElement(SkillClassDetailDialog,{row,onClose(){},onEdit(){}}))
  assert.doesNotMatch(detail,/class-8/)
})

test('大类阶段栏按原型显示分隔线、浅色箭头和契约提示语',()=>{
  const stages=['planning','design','data','execution','measurement','support','management'].map((code,i)=>({id:String(i+1),code,name:code,description:'',count:0}))
  const rail=renderToStaticMarkup(React.createElement(SkillClassStageBar,{stages,selectedId:'2',total:0,onSelect(){}}))
  assert.equal((rail.match(/class="skill-class-stage-divider"/g)||[]).length,2)
  assert.equal((rail.match(/class="skill-class-stage-arrow"/g)||[]).length,5)
  assert.match(rail,/data-stage="design" class="active" aria-pressed="true"/)
  const markup=renderToStaticMarkup(React.createElement(SkillClassPanel,{onNewImplementation:async()=>{}}))
  assert.match(markup,/大类即契约：统一入参与出参，团队基于大类提交自己的实现/)
  assert.doesNotMatch(markup,/唯一标识/)
})

test('新建大类原型说明只作提示，表单初始为空',()=>{
  const markup=renderToStaticMarkup(React.createElement(SkillClassFormDialog,{defaultStageId:'',onClose(){},onSaved(){}}))
  assert.match(markup,/大类创建即成为全平台契约，所有实现都继承它的入参与出参/)
  assert.match(markup,/契约变更与答疑由其负责/)
  assert.match(markup,/写清能力范围、产出物形态与触发场景/)
  assert.match(markup,/创建后为「草稿」，发布后其他团队才能引用/)
  assert.match(markup,/placeholder="如：测试环境编排"[^>]*value=""/)
  assert.match(markup,/<textarea[^>]*class="skill-class-template-input"[^>]*><\/textarea>/)
  assert.match(markup,/0\/20 · 简洁明确，建议 4–10 个字/)
})

test('我的技能在大类待发布期间显示上次发布名称，重新发布后显示新名称',()=>{
  const previous=useDeveloperStore.getState()
  const initial=useDeveloperStore.getInitialState(), previousInitial={...initial}
  const oldClass={id:'7',name:'上次发布名称',test_stage_id:1,test_stage_name:'测试规划',test_stage_code:'planning'}
  const newClass={...oldClass,name:'重新发布的新名称',test_stage_id:2,test_stage_name:'测试设计',test_stage_code:'design'}
  const statuses=['草稿','调试中','调试成功','调试失败','已上线','已下线']
  const items=statuses.map((status,i)=>({id:String(100+i),classId:'7',name:`技能${i}`,description:'描述',status,
    applicationIds:['*'],updatedAt:'2026-11-27T06:00:00Z'}))
  const table=()=>renderToStaticMarkup(React.createElement(DeveloperPage)).split('aria-labelledby="implementation-title"')[1].split('</tbody>')[0]
  // 服务端渲染读取 Zustand 的初始快照，预置本例数据并在结束时恢复。
  const state=values=>{Object.assign(initial,values);useDeveloperStore.setState(values)}
  try {
    state({implementations:items,total:items.length,skillClasses:[],filterSkillClasses:[oldClass]})
    const pending=table()
    assert.equal((pending.match(/<td>上次发布名称/g)||[]).length,statuses.length,pending)
    assert.doesNotMatch(pending,/<td>7<|重新发布的新名称/)
    state({skillClasses:[newClass],filterSkillClasses:[newClass]})
    const published=table()
    assert.equal((published.match(/<td>重新发布的新名称/g)||[]).length,statuses.length,published)
    assert.doesNotMatch(published,/<td>7<|上次发布名称/)
  } finally { Object.assign(initial,previousInitial);useDeveloperStore.setState(previous) }
})


test('新建提示不再要求补全契约，编辑回填数据库描述和旧契约',()=>{
  const created=renderToStaticMarkup(React.createElement(SkillClassFormDialog,{defaultStageId:'',onClose(){},onSaved(){}}))
  assert.match(created,/创建后为「草稿」，发布后其他团队才能引用/)
  assert.doesNotMatch(created,/补全契约并/)
  const existing={...row,input_description:'已存输入描述',output_description:'已存输出描述'}
  const edit=renderToStaticMarkup(React.createElement(SkillClassFormDialog,{existing,defaultStageId:'',onClose(){},onSaved(){}}))
  assert.match(edit,/>已存输入描述<\/textarea>/)
  assert.match(edit,/>已存输出描述<\/textarea>/)
  const legacy={...row,input_description:'',output_description:'',input_schema:{description:'数据库旧输入'},output_schema:{type:'array'}}
  const filled=renderToStaticMarkup(React.createElement(SkillClassFormDialog,{existing:legacy,defaultStageId:'',onClose(){},onSaved(){}}))
  assert.match(filled,/>数据库旧输入<\/textarea>/)
  assert.match(filled,/&quot;type&quot;: &quot;array&quot;/)
  assert.doesNotMatch(filled,/请填写输出描述/)
})
