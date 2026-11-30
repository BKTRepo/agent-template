import test from 'node:test'
import assert from 'node:assert/strict'
import React from 'react'
import {renderToStaticMarkup} from 'react-dom/server'
import SkillClassFormDialog from '../src/components/developer/classes/SkillClassFormDialog.tsx'
import {skillClassContractDescription} from '../src/lib/skillClass.ts'

const row={id:'1',name:'测试大类',description:'功能',test_stage_id:1,
  input_description:'数据库输入描述',output_description:'数据库输出描述',template:'模板',
  input_schema:null,output_schema:null,maintainer_name:'本人',revision:1,
  dependent_skill_count:0,implementation_count:0}
const render=existing=>renderToStaticMarkup(React.createElement(SkillClassFormDialog,
  {existing,defaultStageId:'',onClose(){},onSaved(){}}))

test('新建提示去掉补全契约并，保留必填校验',()=>{
  const html=render()
  assert.match(html,/创建后为「草稿」，发布后其他团队才能引用/)
  assert.doesNotMatch(html,/补全契约并/)
  assert.match(html,/输出描述 <em>\*<\/em>/)
})

test('编辑回填数据库描述，历史契约兼容且不伪造缺失值',()=>{
  const html=render(row)
  assert.match(html,/>数据库输入描述<\/textarea>/)
  assert.match(html,/>数据库输出描述<\/textarea>/)
  const legacy=render({...row,input_description:'',output_description:'',
    input_schema:{description:'历史输入'},output_schema:{type:'array'}})
  assert.match(legacy,/>历史输入<\/textarea>/)
  assert.match(legacy,/&quot;type&quot;: &quot;array&quot;/)
  assert.doesNotMatch(legacy,/请填写输出描述/)
  assert.equal(skillClassContractDescription('',null),'')
  assert.equal(skillClassContractDescription('已存描述',{description:'历史描述'}),'已存描述')
  assert.equal(skillClassContractDescription('',{description:'长'.repeat(220)}).length,220)
})
