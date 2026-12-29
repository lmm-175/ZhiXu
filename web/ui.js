const paths={
  upload:"M12 16V3m-5 5 5-5 5 5M4 15v4a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-4",
  download:"M12 3v13m-5-5 5 5 5-5M4 15v4a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-4",
  chart:"M4 3v16q0 2 2 2h15M9 16v-5m5 5V5m5 11V8",
  calendar:"M3 7q0-2 2-2h14q2 0 2 2v12q0 2-2 2H5q-2 0-2-2ZM7 3v4m10-4v4M3 10h18m-13 4h.5m4 0h.5m3.5 0h.5",
  down:"m6 9 6 6 6-6",left:"m15 6-6 6 6 6",right:"m9 6 6 6-6 6",plus:"M5 12h14M12 5v14",
  spark:"M10 4q1 8 9 9-8 1-9 9-1-8-9-9 8-1 9-9Zm9-3v6m-3-3h6",
  new:"M13 4H6a3 3 0 0 0-3 3v11q0 3 3 3h11q3 0 3-3v-6M18 3a2.2 2.2 0 0 1 3 3l-9 9-4 1 1-4Z",
  fold:"M5 4H19q2 0 2 2v12q0 2-2 2H5q-2 0-2-2V6q0-2 2-2ZM15 4v16M8 9l3 3-3 3",
  tune:"M4 6h3m4 0h9M4 12h10m4 0h2M4 18h4m4 0h8M7 4v4m10 2v4m-7 2v4",
  up:"M12 20V4m-7 7 7-7 7 7",pin:"M19 10q0 5-7 11-7-6-7-11a7 7 0 1 1 14 0Zm-5 0a2 2 0 1 1-4 0 2 2 0 1 1 4 0Z",
  clock:"M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0ZM12 7v5l3 2",
  close:"M6 6l12 12M6 18 18 6",arrow:"M5 12h14m-6-6 6 6-6 6",
  book:"M3 5q4-2 9 1 5-3 9-1v14q-4-2-9 1-5-3-9-1V5Zm9 1v14",
  check:"m4 12 5 5L20 6", swap:"M3 7h17l-4-4m5 14H4l4 4",
  coffee:"M3 5h14v7a7 7 0 0 1-14 0ZM17 7h2a3 3 0 0 1 0 6h-2M3 21h17",
  list:"M9 6h12M9 12h12M9 18h12M3 6h1M3 12h1M3 18h1",
  back:"M9 5 3 11l6 6M3 11h11a6 6 0 0 1 6 6v2"
}
export const $=s=>document.querySelector(s)
export const icon=(name,size=18)=>`<svg width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${paths[name]}"/></svg>`
export const esc=s=>String(s??'').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;').replaceAll("'","&#39;")
export const pad=n=>String(n).padStart(2,'0')
export const local=d=>`${d.getFullYear()}-${pad(d.getMonth()+1)}-${pad(d.getDate())}`
export const today=()=>local(new Date())
export const plus=(s,n)=>new Date(Date.parse(s)+n*86400000).toISOString().slice(0,10)
export const delta=(a,b)=>Math.round((Date.parse(a)-Date.parse(b))/86400000)
export const hm=n=>pad(Math.floor(n/60))+':'+pad(n%60)
export const min=s=>s?60*Number(s.split(':')[0])+Number(s.split(':')[1]):null
export const kinds=['课程','集体活动','学习安排','个人生活']
export const labels={add:'新增',move:'调整',delete:'删除'}
export const opts=(items,v)=>items.map(x=>`<option ${x===v?'selected':''}>${esc(x)}</option>`).join('')
export const btn=(act,label,cls='',extra='')=>`<button type="button" class="${cls}" data-act="${act}" ${extra}>${label}</button>`
export const time=(id,n)=>`<input aria-label="时间" type="time" id="${id}" value="${hm(n)}" required>`
export const range=e=>hm(e.start)+' – '+hm(e.end)
export const short=e=>`${e.date.slice(5).replace('-','/')} · ${range(e)}`
export let modal
export function initUI(){
  modal=$('#modal')
  document.querySelectorAll('[data-icon]').forEach(e=>e.outerHTML=icon(e.dataset.icon))
}

export function calendarGrid(week,periods,events,readOnly=false){
  const days=Array.from({length:7},(_,i)=>plus(week,i))
  return calendarBody(periods,days,events,readOnly?null:today(),readOnly)
}

// 历史对照中的原日程和新安排可以重叠。仅对有重叠的日期分栏，保留各自跨越的节次。
function dayColumns(date,events,readOnly){
  const rows=events.filter(e=>e.date===date).sort((a,b)=>a.start-b.start||Number(!a.mark?.before)-Number(!b.mark?.before))
  if(!readOnly)return [rows]
  const columns=[[]]
  for(const e of rows){
    const free=columns.find(col=>!col.length||col.at(-1).end<=e.start)
    if(free)free.push(e)
    else columns.push([e])
  }
  return columns
}

// 一个活动只生成一张卡片。节次决定网格行，跨节次只延长卡片，不复制内容。
export function calendarBody(periods,days,events,currentDay,readOnly=false){
  const slots=periods.map(([a,b],i)=>({a,b,i}))
  // 课间或节次外开始的活动，为其开始时间补一行。相同课间在整周只补一次。
  for(const e of events){
    if(slots.some(s=>s.a<=e.start&&e.start<s.b))continue
    const a=Math.max(0,...slots.filter(s=>s.b<=e.start).map(s=>s.b))
    const b=Math.min(1439,...slots.filter(s=>s.a>e.start).map(s=>s.a))
    slots.push({a,b,i:-1})
  }
  slots.sort((x,y)=>x.a-y.a)
  const byDay=days.map(d=>dayColumns(d,events,readOnly))
  const columns=byDay.flat()
  const layout=readOnly?` style="--columns:${columns.length}"`:''
  const header=`<div class="gridline days"${layout}><div class="corner">时间</div>${days.map((d,i)=>{
    const month=d.slice(5,7)
    const span=byDay[i].length>1?` style="grid-column:span ${byDay[i].length}"`:''
    return `<div class="day ${currentDay===d?'now':''}" title="${d}"${span}><span>周${'一二三四五六日'[i]}${month!==days[0].slice(5,7)?' · '+Number(month)+'月':''}</span><strong>${d.slice(8)}</strong></div>`
  }).join('')}</div>`
  const cards=new Map()
  const cells=[]
  let row=1
  for(const {a,b,i} of slots){
    // 左闭右开，恰在下一节开始时结束的活动不占用下一节。
    const groups=columns.map(col=>col.filter(e=>e.start<b&&e.end>a))
    // 同一节里上一段结束、下一段开始时，给两段分配不同的子行。
    const count=Math.max(1,...groups.map(g=>g.length))
    const lines=`${row} / ${row+count}`
    const hours=`<b>${i<0?'课外':'第 '+(i+1)+' 节'}</b><small>${hm(a)}<span> – </span>${hm(b)}</small>`
    const attrs=`class="hours slot" style="grid-column:1;grid-row:${lines}"`
    cells.push(readOnly?`<div ${attrs}>${hours}</div>`:`<button data-act="slots" data-index="${i}" ${attrs} title="编辑时间段">${hours}</button>`)
    groups.forEach((group,j)=>{
      const d=readOnly?null:days[j],col=j+2
      const empty=readOnly||group.length?'':btn('add',icon('plus',16),'empty',`data-day="${d}" data-start="${a}" data-end="${b}" aria-label="${d} ${hm(a)} 添加日程"`)
      cells.push(`<div class="cell ${d&&d===currentDay?'now':''}" style="grid-column:${col};grid-row:${lines}">${empty}</div>`)
      const line=k=>row+Math.floor(k*count/group.length)
      group.forEach((e,k)=>{
        const span=cards.get(e)??{col,from:line(k)}
        span.to=line(k+1)
        cards.set(e,span)
      })
    })
    row+=count
  }
  const buttons=Array.from(cards,([e,span])=>card(e,span,readOnly))
  return header+`<div class="gridline weekBody"${layout}>${cells.join('')}${buttons.join('')}</div>`
}
function card(e,{col,from,to},readOnly){
  const cls=e.mark||e.pending||e.changed?4:kinds.indexOf(e.kind)
  const desc=[e.mark?.label,e.title,e.kind,e.date+' '+range(e),e.place,e.focus].filter(Boolean).join(' · ')
  const attrs=`style="grid-column:${col};grid-row:${from} / ${to}" title="${esc(desc)}"`
  const content=`<b>${e.deleted?'待删除 · ':''}${esc(e.title)}</b><span>${range(e)}</span>
    ${e.place?`<small>${icon('pin',12)}<span>${esc(e.place)}</span></small>`:e.focus?`<small><span>${esc(e.focus)}</span></small>`:''}`
  if(readOnly){
    const tag=e.mark?`<strong>${esc(e.mark.label)}</strong>`:''
    return `<div class="event k${cls} ${e.mark?.before?'former':''}" ${e.mark?`data-mark="${e.mark.index}"`:''} ${attrs}>${tag}${content}</div>`
  }
  return btn(e.pending?'focus':'edit',content,`event k${cls} ${e.pending?'pending':''} ${e.deleted?'strike':''}`,
    `data-id="${esc(e.id)}" ${attrs}`)
}

export function show(title,body,footer='',wide=false){
  modal.classList.toggle('wide',wide)
  modal.innerHTML=`<form id="form">
   <div class="dHead"><h2 id="modalTitle">${title}</h2>${btn('close',icon('close'),'icon','aria-label="关闭"')}</div>
   <div class="dBody">${body}<div id="error" role="alert"></div></div>
   ${footer?`<div class="dFoot">${footer}</div>`:''}</form>`
  if(!modal.open)modal.showModal()
  $('.dBody').scrollTop=0
}
export const foot=(label='保存',prefix='')=>prefix+'<span class="grow"></span>'+btn('close','取消','outline')+`<button type="submit" class="primary">${label}</button>`
let timer
export function toast(s){
  const bar=$('#toast')
  bar.textContent=s
  bar.classList.add('on')
  clearTimeout(timer)
  timer=setTimeout(()=>bar.classList.remove('on'),3200)
}
export function error(err){
  const message=err.message||String(err)
  if(modal.open && $('#error')){
    $('#error').textContent=message
    $('#error').scrollIntoView({block:'nearest'})
  }else toast(message)
}
export async function api(url,obj){
  const r=await fetch('/api/'+url,obj?{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(obj)}:{})
  const j=await r.json()
  if(!r.ok)throw Error(j.error||'请求失败')
  return j
}
export async function readCSV(id){
  const f=$(id).files[0]
  if(!f)throw Error('请选择 CSV 文件')
  if(f.size>2000000)throw Error('请选择不超过 2 MB 的 CSV')
  const buf=await f.arrayBuffer()
  try{return new TextDecoder('utf-8',{fatal:true}).decode(buf)}
  catch{return new TextDecoder('gb18030').decode(buf)}
}
