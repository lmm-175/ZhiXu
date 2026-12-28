import {btn,esc,icon,short,plus,delta} from './ui.js'

export const prompts=[
  ['calendar','协调日程冲突','周六早上十一点想打球一小时，帮我安排一下。'],
  ['book','制订复习计划','根据我的复习进度和课表，帮我安排接下来的复习次数、每次时长和学习重点。'],
  ['clock','安排固定课程','周六早上十一点要上线性代数的课程。']
]
export const welcome=()=>`<div class="welcome">
  <img src="/helper.svg" alt=""><h2>你好，我是知序助手</h2>
  <p>告诉我想做的事和时间。我会核对课表，遇到冲突先和你商量。</p>
  <div class="suggest"><h4>试试这样问</h4>${prompts.map(([i,s],n)=>
    btn('suggest',icon(i,17)+`<span>${s}</span>`+icon('right',14),'prompt',`data-i="${n}"`)).join('')}</div></div>`

export function answers(state){
  return [...(state?.options||[]),...(state?.examples||[])]
}
function routes(state){
  return (state.routes||[]).map(r=>`<section class="route"><b>${esc(r.label)}</b><p>${esc(r.reason)}</p></section>`).join('')
}
function constraints(state){
  const tags=(state.constraints||[]).map(c=>`<span class="${c.hard?'fixed':'flexible'}">${esc(c.label)}</span>`).join('')
  const why=state.constraintReason
  return tags||why?`<div class="criteria">${tags}${why?`<p>${esc(why)}</p>`:''}</div>`:''
}
export function question(state){
  const decision=state.stage==='decision'
  return `<section class="adjustments">
    <div class="stepLine"><b>${decision?'处理方案':state.conflict?'时间冲突':'确认需求'}</b>
      <span>${decision?'已停止追问':`追问 ${state.asked} / ${state.limit}`}</span>
      ${btn('custom',icon('new',14)+(decision?'补充更多信息':'自定义回答'),'tint compact')}</div>
    ${constraints(state)}${routes(state)}
    ${answers(state).map((label,i)=>btn('adjust',`<span>${i+1}</span><b>${esc(label)}</b>${icon('right',14)}`,
       'adjust',`data-i="${i}"`)).join('')}
    ${btn('reject','不改动','quiet compact')}</section>`
}
function distribution(plans,stats){
  if(!stats||!plans.some(p=>p.rows.length>1))return ''
  const dates=plans.flatMap(p=>p.rows.map(e=>e.date)).sort()
  const first=dates[0],span=delta(dates.at(-1),first)+1
  if(span>10||span<2)return ''
  const ceiling=Math.max(1,...plans.map(p=>p.stats?.peak||0))
  return `<div class="distribution" aria-label="每天新增的学习分钟数">
    <div><b>每日新增</b><span>共 ${stats.total} 分钟</span></div><div class="dayBars">
    ${Array.from({length:span},(_,i)=>{
      const day=plus(first,i), n=stats.daily[day]||0
      return `<div title="${day} 新增 ${n} 分钟"><b>${n}</b><i style="height:${Math.round(n*32/ceiling)}px"></i><small>${span>7?day.slice(-2):day.slice(5).replace('-','/')}</small></div>`
    }).join('')}</div></div>`
}
export function linkedChanges(plan){
  if(plan.adjustments)return plan.adjustments
  if(plan.removal)return [{before:plan.removal,after:null}]
  return plan.relocation?[plan.relocation]:[]
}
export function pendingEvents(plan){
  return [...plan.rows,...linkedChanges(plan).map(c=>c.after).filter(Boolean)]
}
export function confirmLabel(plan){
  const changes=linkedChanges(plan)
  if(changes.length>1){
    const deleted=changes.filter(c=>!c.after).length
    return '确认'+(changes.length+1)+'项改动'+(deleted?'（含删除'+deleted+'项）':'')
  }
  if(plan.removal)return '确认删除并新增'
  return plan.relocation?'确认两项改动':'确认改动'
}
export function previewRows(rows,draft,choice){
  const plan=draft.plans[choice],removed=new Set(linkedChanges(plan).map(c=>c.before.id))
  const kept=rows.filter(e=>e.id!==draft.old?.id && !removed.has(e.id))
  const upcoming=draft.action==='delete'?[draft.old]:pendingEvents(plan)
  return [...kept,...upcoming.map(e=>({...e,pending:true,deleted:draft.action==='delete'}))]
}
export function preview(state,choice){
  const plan=state.plans[choice],changes=linkedChanges(plan)
  return `<section id="plans">
    <div class="stepLine"><b>${state.plans.length>1?'比较方案':'核对方案'}</b>${btn('custom',icon('new',14)+'补充更多信息','tint compact')}</div>
    ${constraints(state)}
    ${state.old?`<p>原日程 · ${short(state.old)} ${esc(state.old.title)}</p>`:''}
    ${state.plans.map((p,i)=>btn('choice',`<b>${esc(p.name)}</b>${i===choice?icon('check',15):''}
       ${p.highlight?`<span>${esc(p.highlight)}</span>`:''}
       <small>${p.rows.length?p.rows.length+' 段 · ':''}${p.stats?p.stats.total+' 分钟 · ':''}硬约束 ${p.score.hard}%${p.score.soft==null?'':' · 偏好 '+p.score.soft+'%'}</small>
       <small class="why">${esc(p.reason)}</small>`,'option '+(choice===i?'sel':''),`data-i="${i}" aria-pressed="${choice===i}"`)).join('')}
    ${routes(state)}
    ${changes.map(({before,after})=>after?
      `<div class="moveNote"><b>同时移动 · ${esc(before.title)}</b><p>原时间 ${short(before)}</p><p>新时间 ${short(after)}</p></div>`:
      `<div class="moveNote removal"><b>将删除 · ${esc(before.title)}</b><p>${short(before)}</p>
      <small>只改本机课表中的这一次，其他周不变。${before.kind==='课程'?'请假需另行办理。':''}</small></div>`).join('')}
    ${changes.length?`<b>将新增 · ${esc(plan.rows[0].title)}</b>`:''}
    ${distribution(state.plans,plan.stats)}
    ${plan.summary?`<p class="studySummary">${esc(plan.summary)}</p>`:''}
    ${plan.rows.map((e,i)=>btn('jump',`<span>${plan.focus?`<b>${esc(plan.focus[i])}</b>`:''}<small>${short(e)} · ${e.end-e.start} 分钟</small></span>${icon('right',14)}`,
        'jump studySession',`data-date="${e.date}"`)).join('')}
    <div class="row">${btn('reject','不改动','outline')}${btn('confirm',confirmLabel(plan),'primary')}</div></section>`
}
