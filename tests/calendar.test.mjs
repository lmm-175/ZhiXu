import test from 'node:test'
import assert from 'node:assert/strict'
import {calendarBody,calendarGrid} from '../web/ui.js'
import {trialRows} from '../web/trial.js'

const days=['2026-12-26','2026-12-27']
const periods=[[480,580],[600,700],[720,810]]
const study=(id,start,end,extra={})=>({id,start,end,date:days[1],kind:'学习安排',title:'复习高数',place:'',...extra})
const render=(entries,slots=periods)=>calendarBody(slots,days,entries,days[0])
const buttons=html=>html.match(/<button [^>]*class="event [^>]*>.*?<\/button>/gs)??[]

test('学习重点随预览和保存的日程显示，按纯文本渲染',()=>{
  for(const pending of [true,false]){
    const html=render([study('s',480,530,{pending,focus:'<阅读> & 复盘'})])
    assert.equal(buttons(html).length,1)
    assert.match(html,/&lt;阅读&gt; &amp; 复盘/)
    assert.doesNotMatch(html,/<阅读>/)
  }
})

test('截图中的两段复习共用第二节，每段只渲染一次，前后卡片不重叠',()=>{
  for(const state of [{pending:true},{changed:true},{}]){
    const html=render([study('b',670,740,state),study('a',590,660,state)])
    const cards=buttons(html)
    assert.equal(cards.length,2)
    assert.doesNotMatch(html,/续 ·/)
    assert.match(cards[0],/data-id="a".*grid-row:2 \/ 4.*<span>09:50 – 11:00<\/span>/s)
    assert.match(cards[1],/data-id="b".*grid-row:4 \/ 6.*<span>11:10 – 12:20<\/span>/s)
    assert.equal(cards.filter(c=>c.includes('data-act="focus"')).length,state.pending?2:0)
    assert.equal(cards.filter(c=>c.includes('data-act="edit"')).length,state.pending?0:2)
    assert.doesNotMatch(html,/data-day="2026-12-27" data-start="(?:580|600|720)"/)
  }
})

test('多节连续活动只有一个入口，已占用的后续节次不能整节添加',()=>{
  const html=render([study('long',480,810)])
  assert.equal(buttons(html).length,1)
  assert.match(buttons(html)[0],/grid-row:1 \/ 4/)
  assert.doesNotMatch(html,/data-day="2026-12-27"/)
  assert.equal((html.match(/data-day="2026-12-26"/g)??[]).length,3)
})

test('结束时刻等于下一节开始时刻，下一节仍为空闲',()=>{
  const html=render([study('edge',480,600)])
  assert.match(buttons(html)[0],/grid-row:1 \/ 2/)
  assert.match(html,/data-day="2026-12-27" data-start="600"/)
})

test('同名同一节的多个独立活动、另一天的同名活动都保留',()=>{
  const rows=[study('a',480,500),study('b',500,520),study('c',520,545),
    study('d',480,500,{date:days[0]})]
  const cards=buttons(render(rows))
  assert.equal(cards.length,4)
  for(const {id} of rows)assert.equal(cards.filter(c=>c.includes('data-id="'+id+'"')).length,1)
})

test('更改节次后，活动的原始时间、名称和删除预览仍只显示一次',()=>{
  const entry=Object.freeze(study('old',590,660,{pending:true,deleted:true}))
  for(const slots of [periods,[[540,600],[600,615],[615,645],[645,690]],[[900,970]]]){
    const cards=buttons(render([entry],slots))
    assert.equal(cards.length,1)
    assert.match(cards[0],/<b>待删除 · 复习高数<\/b><span>09:50 – 11:00<\/span>/)
  }
})

test('评估课表按各组的实际目标展示改期和删除，保留历史课表与当前课表',()=>{
  const old=Object.freeze(study('a',480,530,{place:'原教室'}))
  const other=study('b',540,570)
  const updated=study('a',600,660,{date:'2027-01-03',place:'新教室'})
  const snap={events:Object.freeze([old,other])},term={events:[study('new',710,740)]}
  const record={action:'move',targetId:'a',agent:{rows:[updated]},
    manual:{action:'delete',target:'b',rows:[]},direct:{action:'delete',target:null,rows:[]}}
  const agent=trialRows(record,'agent',snap,term)
  assert.deepEqual(agent.marks.map(e=>[e.mark.label,e.date,e.place]),
    [['调整前','2026-12-27','原教室'],['调整后','2027-01-03','新教室']])
  assert.equal(agent.events.length,3)
  const manual=trialRows(record,'manual',snap,term)
  assert.deepEqual(manual.marks.map(e=>[e.mark.label,e.id]),[['删除','b']])
  assert.equal(manual.events[0],old)
  const direct=trialRows(record,'direct',snap,term)
  assert.ok(direct.notice)
  assert.deepEqual(direct.events,snap.events)
  assert.deepEqual(trialRows(record,'direct',{events:[]},term).events,[])
  assert.deepEqual(term.events,[study('new',710,740)])
  assert.ok(!updated.mark&&!other.mark)
})

test('CSV 删除按日期、时间和名称精确匹配，无匹配时仍在原时段标出删除',()=>{
  const term={events:[study('a',480,530),study('b',540,570),study('c',480,530,{date:days[0]})]}
  const record={action:'delete',agent:{target:'2026-12-27 08:00–08:50 复习高数',rows:[]}}
  const result=trialRows(record,'agent',{events:null},term)
  assert.deepEqual(result.events.filter(e=>!e.mark).map(e=>e.id),['b','c'])
  assert.equal(result.marks[0].mark.label,'删除')
  assert.deepEqual(trialRows(record,'agent',{events:null},{events:[]}).marks,result.marks)
  const html=calendarGrid('2026-12-21',periods,result.events,true)
  assert.match(html,/删除<\/strong><b>复习高数<\/b><span>08:00 – 08:50/)
  assert.doesNotMatch(html,/undefined|data-act=|<button|待删除/)
})

test('联动调整在同一日并排显示，跨节新增完整保留，不重复原日程',()=>{
  const first=study('a',480,580),second=study('b',600,700)
  const entry={date:days[1],start:480,end:700,title:'<新活动>'}
  const after={...second,date:days[0]}
  const agent={rows:[entry],adjustments:[{before:first,after:null},{before:second,after}]}
  const result=trialRows({action:'add',agent},'agent',{events:[first,second]},{events:[]})
  assert.deepEqual(result.events.map(e=>e.mark.label),['新增','删除','调整前','调整后'])
  const html=calendarGrid('2026-12-21',periods,result.events,true)
  assert.match(html,/title="2026-12-27" style="grid-column:span 2"/)
  assert.match(html,/data-mark="0" style="grid-column:9;grid-row:1 \/ 3"/)
  assert.match(html,/data-mark="1" style="grid-column:8;grid-row:1 \/ 2"/)
  assert.match(html,/data-mark="2" style="grid-column:8;grid-row:2 \/ 3"/)
  assert.equal((html.match(/data-mark=/g)??[]).length,4)
  assert.match(html,/&lt;新活动&gt;/)
  assert.doesNotMatch(html,/<新活动>|data-act=/)
})
