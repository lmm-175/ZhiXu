import {$,api,calendarGrid,delta,esc,icon,min,modal,plus,short} from './ui.js'
import {linkedChanges} from './assistant.js'

export const groups=[['manual','传统 Excel'],['direct','大模型直出'],['agent','交互式智能体']]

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
  const available=groups.filter(([k])=>record[k]&&record[k].status!=='no_submission')
  const dialog=$('#trialCalendar')
  dialog.innerHTML=`<div class="dHead">
    <div><h2 id="reviewTitle">课表调整</h2><small>只读 · ${snapshot.events==null?'缺少历史快照，以当前课表为背景':'以实验前课表为背景'}</small></div>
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
