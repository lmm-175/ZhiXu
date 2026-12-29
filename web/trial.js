import {$,api,calendarGrid,delta,esc,icon,min,modal,plus,short} from './ui.js'
import {linkedChanges} from './assistant.js'

export const groups=[['manual','Excel 人工编辑'],['direct','DeepSeek 直出'],['agent','知序智能体']]

const pct=v=>v==null?'—':Number(v.toFixed(1))+'%'
const num=v=>v==null?'—':Number(v.toFixed(1))
const avg=a=>a.length?a.reduce((a,b)=>a+b,0)/a.length:null
export const batchId=r=>r.evaluation?.batch||'personal'

export function batchMenu(records,r,filter){
  const batches=[...new Set(records.map(batchId))]
  const current=batchId(r)
  const list=records.filter(x=>batchId(x)===current)
  const families=[...new Set(list.map(x=>x.evaluation?.family).filter(Boolean))].sort()
  if(batches.length===1&&!families.length)return ''
  const options=batches.map(id=>{
    const rows=records.filter(x=>batchId(x)===id)
    const name=id==='personal'?'个人记录':id.startsWith('assess-')?'新版评估 · 三组对照':id
    return `<option value="${esc(id)}" ${current===id?'selected':''}>${esc(name)}（${rows.length} 条）</option>`
  })
  return `<div class="batchPick">${batches.length>1?`<select id="evalBatch" aria-label="切换实验批次">${options.join('')}</select>`:''}
  ${families.length?`<select id="evalFamily" aria-label="筛选场景"><option value="">全部场景</option>${families.map(f=>`<option ${f===filter?'selected':''} value="${esc(f)}">${esc(f)}（${list.filter(x=>x.evaluation.family===f).length} 条）</option>`).join('')}</select>`:''}</div>`
}

export function batchOverview(rows){
  const n=rows.length
  const stat=groups.map(([key])=>{
    const gs=rows.map(r=>r[key]).filter(Boolean)
    return {
      first:pct(100*gs.filter(g=>g.firstPass).length/gs.length),
      hard:pct(avg(gs.map(g=>g.score.hard).filter(v=>v!=null))),
      soft:pct(avg(gs.map(g=>g.score.soft).filter(v=>v!=null))),
      rounds:num(avg(gs.map(g=>g.rounds)))+' 轮',
      steps:num(avg(gs.map(g=>g.stepsCount)))+' 步',
      firstRate:100*gs.filter(g=>g.firstPass).length/gs.length,
      hardRate:avg(gs.map(g=>g.score.hard).filter(v=>v!=null)),
      softRate:avg(gs.map(g=>g.score.soft).filter(v=>v!=null)),
      stepCount:avg(gs.map(g=>g.stepsCount))
    }
  })
  const [manual,direct,agent]=stat
  const advantages=[]
  if(agent.firstRate>direct.firstRate)advantages.push(`首案可用率较直出高 ${Number(agent.firstRate-direct.firstRate).toFixed(1)} 个百分点`)
  if(manual&&agent.firstRate>manual.firstRate)advantages.push(`较 Excel 高 ${Number(agent.firstRate-manual.firstRate).toFixed(1)} 个百分点`)
  if(manual&&agent.stepCount<manual.stepCount)advantages.push(`平均步骤较 Excel 少 ${Number(manual.stepCount-agent.stepCount).toFixed(1)} 步`)
  const header=names=>`<thead><tr><th>评估方式</th>${names.map(n=>`<th>${n}</th>`).join('')}</tr></thead>`
  const body=keys=>`<tbody>${groups.map(([k,name],i)=>
    `<tr><td>${name}</td>${keys.map(key=>`<td>${stat[i][key]}</td>`).join('')}</tr>`).join('')}</tbody>`
  return `<div class="batchIntro"><b>三组对照 · ${n} 条场景</b><span>${advantages.length?advantages.join('；'):'按场景对比五种指标'}</span></div>
    <div class="scrollTable"><table>${header(['首案可用','硬约束','软偏好','交互轮次','步骤'])}${body(['first','hard','soft','rounds','steps'])}</table></div>`
}

export function caseTable(r){
  const cols=['首案可用','硬约束','软偏好','交互轮次','步骤']
  const table=groups.map(([k,n])=>{
    const g=r[k]
    if(!g)return `<tr><td>${n}</td><td colspan="${cols.length}">未测</td></tr>`
    const rounds=g.rounds==null?'—':g.rounds+' 轮'
    const cells=[g.firstPass?'通过':'未通过',pct(g.score.hard),pct(g.score.soft),rounds,
      g.stepsCount==null?'—':g.stepsCount+' 步']
    return `<tr><td>${n}</td>${cells.map(x=>`<td>${esc(x)}</td>`).join('')}</tr>`
  })
  return `<div class="scrollTable"><table><thead><tr><th>评估方式</th>${cols.map(s=>`<th>${s}</th>`).join('')}</tr></thead><tbody>${table.join('')}</tbody></table></div>`
}

const clock=n=>`${String(Math.floor(n/60)).padStart(2,'0')}:${String(n%60).padStart(2,'0')}`
const eventText=e=>`${e.date} ${clock(e.start)}–${clock(e.end)} ${e.title}`

function planItems(g){
  if(g.status==='no_submission')return [g.error||'没有提交可确认的方案。']
  const items=(g.rows||[]).map(row=>`${g.action==='move'?'调整后':'新增'}：${eventText(row)}`)
  for(const {before,after} of linkedChanges(g)){
    items.push(after?`联动改期：${eventText(before)} → ${eventText(after)}`:`联动删除：${eventText(before)}`)
  }
  if(!items.length&&g.action==='delete')items.push('删除指定日程。')
  return items.length?items:['这组没有可展示的日程安排。']
}

export function traceInfo(g){
  const score=g.score||{},failed=score.failed||[],checks=score.checks||{}
  const passed=Object.values(checks).filter(Boolean).length
  const details=Object.entries(score.breakdown||{}).map(([name,d])=>esc(name)+' '+d.hits+'/'+d.count)
  const first=g.firstPass?'通过（首次提交全部硬约束通过）':
    `未通过${g.firstScore?.failed?.length?'：'+esc(g.firstScore.failed.join('、')):''}`
  const hard=Object.keys(checks).length?
    `${passed}/${Object.keys(checks).length} 项通过${failed.length?'；未通过：'+esc(failed.join('、')):''}`:'未提交方案'
  const soft=score.softCount?`命中 ${score.softHits}/${score.softCount} 项${details.length?'（'+details.join('；')+'）':''}`:'不适用'
  const steps=(g.steps||[]).map(esc).join(' → ')||'未记录'
  return `<div class="evalTrace">
    <p><b>首案：</b>${first}</p>
    <p><b>最终硬约束：</b>${hard}</p>
    <p><b>最终软偏好：</b>${soft}</p>
    <p><b>实际安排：</b></p><ul class="plan">${planItems(g).map(x=>`<li>${esc(x)}</li>`).join('')}</ul>
    <p><b>流程：</b>${steps}</p>
    ${g.note?`<p class="note">${esc(g.note)}</p>`:''}
    ${g.error?`<p class="warning">${esc(g.error)}</p>`:''}
  </div>`
}

// 早期 CSV 实验只保存了 describe() 输出的原目标，没有日程 ID。
function describedEvent(text){
  const m=/^(\d{4}-\d\d-\d\d) (\d\d:[0-5]\d)[–—-](\d\d:[0-5]\d) (.+)$/.exec(text)
  if(!m)return null
  const start=min(m[2]),end=min(m[3])
  if(!Number.isFinite(Date.parse(m[1]))||plus(m[1],0)!==m[1]||start>=end||end>=1440)return null
  return {date:m[1],start,end,title:m[4]}
}

export function trialRows(record,key,snapshot,term){
  const result=record[key],action=result.action??record.action
  const events=snapshot.events??term.events
  const originals=new Set(),marks=[]
  const mark=(e,label,before=false)=>{
    if(before){
      const match=events.find(row=>e.id?row.id===e.id:
        row.date===e.date&&row.start===e.start&&row.end===e.end&&row.title===e.title)
      if(match)originals.add(match)
    }
    marks.push({...e,mark:{label,before,index:marks.length}})
  }
  let notice=''
  if(action==='move'||action==='delete'){
    // 对照组只能使用自己提交的目标，不能借用智能体的答案。
    const target=key==='agent'&&result.target===undefined?
      record.targetId||snapshot.old?.id||record.target:result.target
    const old=events.find(e=>e.id&&e.id===target)||
      (snapshot.old?.id===target?snapshot.old:null)||describedEvent(target)
    if(old)mark(old,action==='delete'?'删除':'调整前',true)
    else notice='这组记录未指定可定位的原日程。'
  }
  for(const row of result.rows)mark(row,action==='move'?'调整后':action==='add'?'新增':'提交')
  for(const {before,after} of linkedChanges(result)){
    mark(before,after?'调整前':'删除',true)
    if(after)mark(after,'调整后')
  }
  return {events:[...events.filter(e=>!originals.has(e)),...marks],marks,notice}
}

function changeButton(e){
  const {index,label,before}=e.mark
  const detail=[e.kind,e.place,e.focus].filter(Boolean).join(' · ')
  return `<button type="button" class="reviewItem ${before?'former':''}" data-index="${index}">
    <span><strong>${label}</strong>${esc(e.title)}</span>
    <small>${short(e)}${detail?'<br>'+esc(detail):''}</small></button>`
}

export async function openTrialCalendar(button,term,record){
  const snapshot=await api('trial-calendar?'+new URLSearchParams({term:term.id,id:record.id}))
  if(!modal.open||!button.isConnected)return
  const start=snapshot.start??term.start
  const available=groups.filter(([k])=>record[k]&&record[k].status!=='no_submission'&&record[k].rows?.length)
  const dialog=$('#trialCalendar')
  dialog.innerHTML=`<div class="dHead">
    <div><h2 id="reviewTitle">课表调整</h2><small>只读 · ${snapshot.events==null?'缺少历史快照，以当前课表为背景':'以实验前课表为背景'} · Excel 组仅展示五项指标</small></div>
    <select aria-label="查看实验组">${available.map(([k,title])=>
      `<option value="${k}" ${k==='agent'?'selected':''}>${title}</option>`).join('')}</select>
    <button type="button" class="outline" autofocus>${icon('back',16)}返回评估</button></div>
    <div class="reviewLayout">
      <section class="reviewSchedule"><h3 aria-live="polite"></h3>
        <div class="reviewViewport"><div class="reviewGrid"></div></div></section>
      <section class="reviewSide"><h3>${esc(record.title)}</h3><p>${esc(record.request)}</p>
        <div class="reviewList"></div></section>
    </div>`
  const picker=dialog.querySelector('select'),list=dialog.querySelector('.reviewList')
  const grid=dialog.querySelector('.reviewGrid')
  picker.hidden=!available.length
  dialog.querySelector('button').onclick=()=>dialog.close()
  dialog.onclose=()=>{
    dialog.replaceChildren()
    button.focus({preventScroll:true})
  }
  const weekNumber=e=>Math.floor(delta(e.date,start)/7)
  function renderGroup(){
    const {events,marks,notice}=picker.value?trialRows(record,picker.value,snapshot,term):{marks:[]}
    const weeks=new Set(marks.map(weekNumber)).size
    list.innerHTML=(notice?`<p class="warning">${notice}</p>`:'')+
      (weeks>1?`<small>涉及 ${weeks} 周，点击下方日程可跳转到对应周</small>`:'')+
      marks.map(changeButton).join('')
    const heading=dialog.querySelector('.reviewSchedule h3')
    if(!marks.length){
      heading.textContent=notice||'这组记录没有可查看的调整。'
      grid.replaceChildren()
      return
    }
    function locate(item){
      const n=weekNumber(item)
      const week=plus(start,n*7),end=plus(week,6)
      const rows=events.filter(e=>e.date>=week&&e.date<=end)
      heading.textContent=(n>=0?`第 ${n+1} 周 · `:'')+week+' 至 '+end
      grid.innerHTML=calendarGrid(week,snapshot.slots??term.slots,rows,true)
      for(const b of list.querySelectorAll('button')){
        b.setAttribute('aria-pressed',Number(b.dataset.index)===item.mark.index)
      }
      const card=grid.querySelector(`[data-mark="${item.mark.index}"]`)
      card.classList.add('located')
      card.scrollIntoView({block:'center',inline:'center'})
    }
    list.onclick=e=>{
      const button=e.target.closest('button')
      if(button)locate(marks[button.dataset.index])
    }
    dialog.querySelector('.reviewSide').scrollTop=0
    locate(marks.find(e=>!e.mark.before)??marks[0])
  }
  picker.onchange=renderGroup
  dialog.showModal()
  renderGroup()
}
