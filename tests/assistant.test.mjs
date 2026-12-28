import test from 'node:test'
import assert from 'node:assert/strict'
import {question,answers,preview,pendingEvents,previewRows,confirmLabel} from '../web/assistant.js'

const example={stage:'question',asked:2,limit:5,conflict:true,options:['改到 12:00'],examples:['<回答>']}
test('多项冲突同时预览删除、改期与新增，预览不改原数组',()=>{
  const date='2027-01-01'
  const english={id:'e',date,title:'大学英语',kind:'课程',start:480,end:580}
  const math={id:'m',date,title:'高等数学',kind:'课程',start:600,end:700}
  const other={...math,id:'n',date:'2027-01-08'}
  const after={...math,start:840,end:940}
  const meeting={id:'b',title:'生物会议',date,start:480,end:720}
  const plan={name:'协调冲突',reason:'保留会议时间',score:{hard:100},rows:[meeting],
    adjustments:[{before:english,after:null},{before:math,after}]}
  const draft={action:'add',plans:[plan]},original=[english,math,other]
  const html=preview(draft,0)
  for(const label of ['将删除 · 大学英语','同时移动 · 高等数学','将新增 · 生物会议','含删除1项','请假需另行办理'])
    assert.ok(html.includes(label))
  assert.deepEqual(previewRows(original,draft,0).map(e=>[e.id,e.start]),[['n',600],['b',480],['m',840]])
  assert.deepEqual(pendingEvents(plan),[meeting,after])
  assert.deepEqual(original,[english,math,other])
})
test('冲突展示进度、示例、自定义和放弃入口，外部文字转义',()=>{
  const html=question(example)
  assert.match(html,/时间冲突/)
  assert.match(html,/追问 2 \/ 5/)
  assert.match(html,/自定义回答/)
  assert.match(html,/不改动/)
  assert.match(html,/&lt;回答&gt;/)
  assert.equal(answers(example).length,2)
})
test('每个预览都有理由，补充信息不需要确认，联动调整显示前后时间',()=>{
  const e={title:'篮球',date:'2027-01-02',start:660,end:720}
  const first={name:'固定时间',reason:'保留课程',rows:[e],score:{hard:100,soft:null},
      relocation:{before:{...e,title:'复盘'},after:{...e,title:'复盘',start:900,end:960}}}
  const second={...first,name:'其他调整',reason:'另一条理由',relocation:null}
  const html=preview({plans:[first,second]},0)
  for(const s of ['补充更多信息','不改动','确认两项改动','原时间','新时间','保留课程','另一条理由'])assert.ok(html.includes(s))
  assert.equal(pendingEvents(first).length,2)
  assert.equal(pendingEvents(second).length,1)
})
test('处理方案没有确认写入按钮',()=>{
  const html=question({stage:'decision',routes:[{label:'原日程不变',reason:'无空档'}]})
  assert.match(html,/无空档/)
  assert.match(html,/补充更多信息/)
  assert.doesNotMatch(html,/data-act="confirm"/)
})

test('取消这次大学英语并新增会议时明示删除，周表只预览会议，不影响下周',()=>{
  const english={id:'eng',title:'大学英语',date:'2027-01-01',kind:'课程',start:480,end:580}
  const next={...english,id:'next',date:'2027-01-08'}
  const meeting={id:'meeting',title:'生物会议',date:english.date,start:480,end:600}
  const plan={name:'处理冲突',reason:'保留会议时间',rows:[meeting],removal:english,score:{hard:100}}
  const draft={action:'add',plans:[plan]}
  const html=preview(draft,0)
  for(const s of ['将删除 · 大学英语','将新增 · 生物会议','请假需另行办理','不改动','确认删除并新增'])assert.ok(html.includes(s))
  assert.equal(confirmLabel(plan),'确认删除并新增')
  const original=[english,next]
  assert.deepEqual(previewRows(original,draft,0),[next,{...meeting,pending:true,deleted:false}])
  assert.deepEqual(original,[english,next])
  assert.deepEqual(pendingEvents(plan),[meeting])
})

test('改期预览仅保留新位置，单独删除仍展示待删除项',()=>{
  const before={id:'e',title:'大学英语',date:'2027-01-01',start:480,end:580}
  const after={...before,start:840,end:940}
  const rows=[{id:'m',title:'会议',date:before.date,start:480,end:600}]
  const moved=previewRows([before],{action:'add',plans:[{rows,relocation:{before,after}}]},0)
  assert.deepEqual(moved.map(e=>e.start),[480,840])
  assert.ok(moved.every(e=>e.pending&&!e.deleted))
  const removed=previewRows([before],{action:'delete',old:before,plans:[{rows:[]}]},0)
  assert.deepEqual(removed,[{...before,pending:true,deleted:true}])
})
