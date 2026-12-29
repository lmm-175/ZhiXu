import {$,icon,esc,pad,local,today,plus,delta,hm,min,kinds,labels,opts,btn,time,short,modal,show,foot,toast,error,api,readCSV,initUI,calendarBody} from './ui.js'
import {prompts,welcome,question,answers,preview,pendingEvents,previewRows,confirmLabel,linkedChanges} from './assistant.js'

initUI()

let state,t,week,editing,formAction,upload,trialId
let messages=[],draft=null,pending=null,choice=0,composing=false,busy=false,highlights=[],accepted=null
const val=s=>$(s).value
const num=s=>Number(val(s))
const clampWeek=d=>Math.max(0,Math.min(t.weeks-1,Math.floor(delta(d,t.start)/7)))
const inWeek=d=>d>=week && d<=plus(week,6)
const fmt=d=>d.slice(5).replace('-','/')
const getWeek=d=>plus(t.start,clampWeek(d)*7)
const last=()=>plus(t.start,t.weeks*7-1)
const post=(op,data={})=>api(op,{term:t.id,rev:state.rev,...data})
async function init(id){
  try{update(await api('state'+(id?'?term='+id:'')),true)}
  catch(e){
    if(id)return init()
    error(e)
  }
}
function update(result,reset=false,day){
  if(pending && result.rev!==state?.rev){pending=null;composing=false}
  state=result
  t=state.term
  if(reset){
    localStorage.setItem('zx-term',t.id)
    week=getWeek(today())
    resetChat()
  }
  if(day)week=getWeek(day)
  $('#term').innerHTML=`<span class="termName">${t.year}–${t.year+1} 学年　第${'一二'[t.half-1]}学期</span><span class="switchText">切换课表 ${icon('down',14)}</span>`
  $('#model').innerHTML=`<span class="signal ${state.ready?'ready':''}"></span>DeepSeek Flash ${icon('down',13)}`
  $('#model').title=state.ready?'DeepSeek 已配置':'点击查看密钥配置说明'
  renderCalendar()
  renderChat()
}
function resetChat(){
  messages=[]; draft=null; pending=null; composing=false; choice=0; highlights=[]; accepted=null
  $('#input').value=''
}
function renderCalendar(){
  const current=clampWeek(week)
  const month=Number(week.slice(5,7))
  const nav=(a,i,disabled,title)=>btn(a,icon(i),'icon',`aria-label="${title}" title="${title}" ${disabled?'disabled':''}`)
  $('#calHead').innerHTML=`<div class="toolbar">
    <h1>${week.slice(0,4)} 年 ${month} 月</h1>
    <div class="arrows">${nav('prev','left',!current,'上一周')}${nav('next','right',current===t.weeks-1,'下一周')}</div>
    <label class="weekPick">第 ${current+1} 周 ${icon('down',14)}
    <select id="weekPick" aria-label="选择周次">${Array.from({length:t.weeks},(_,i)=>`<option value="${i}" ${i===current?'selected':''}>第 ${i+1} 周 · ${fmt(plus(t.start,i*7))}</option>`).join('')}</select></label>
    ${btn('today','本周','outline compact')}
    <span class="grow"></span>
    ${btn('slots',icon('clock',16)+'<span>时间段</span>','quiet','title="设置时间段"')}
    ${btn('add',icon('plus',17)+'添加日程','primary')}
    </div>
    <div class="legend">${[...kinds,'本次改动'].map((k,i)=>`<span><b class="k${i}"></b>${k}</span>`).join('')}
    <span class="grow"></span>${t.sample?btn('term','示例课表','tag','title="在切换课表中创建空白学期"'):''}</div>`
  let rows=t.events.filter(e=>inWeek(e.date)).map(e=>highlights.includes(e.id)?{...e,changed:true}:e)
  if(draft&&!composing){
    rows=previewRows(rows,draft,choice).filter(e=>inWeek(e.date))
  }
  const days=Array.from({length:7},(_,i)=>plus(week,i))
  const header=`<div class="gridline days"><div class="corner">时间</div>${days.map((d,i)=>{
    const m=Number(d.slice(5,7))
    return `<div class="day ${today()===d?'now':''}" title="${d}"><span>周${'一二三四五六日'[i]}${m!==month?' · '+m+'月':''}</span><strong>${d.slice(8)}</strong></div>`
  }).join('')}</div>`
  $('#grid').innerHTML=header+calendarBody(t.slots,days,rows,today())
  const status=$('#status')
  const preview=composing?null:draft?.plans[choice]
  status.className=preview?'pendingBar':highlights.length||accepted?'savedBar':''
  const visible=preview?.rows.filter(e=>inWeek(e.date)).length
  const progress=preview && visible<preview.rows.length?` · 本周 ${visible} / 共 ${preview.rows.length} 段`:''
  status.innerHTML=preview?`<span>${icon('spark',16)}预览中 · ${esc(preview.name)}${progress}</span>${btn('reject','不改动')}${btn('confirm',confirmLabel(preview),'primary compact')}`:
    accepted?`<span>${icon('check',16)}改动已保存</span>${btn('trials','评价本次体验','tint compact')}${btn('unmark','结束标记')}`:''
  const marked=document.querySelectorAll('.event.k4')
  if(marked.length){
    const rects=Array.from(marked,e=>e.getBoundingClientRect())
    const top=Math.min(...rects.map(r=>r.top))
    const bottom=Math.max(...rects.map(r=>r.bottom))
    const box=$('#viewport').getBoundingClientRect()
    if(bottom-top < box.height-55 && bottom>box.bottom)
      $('#viewport').scrollTop+=bottom-box.bottom+6
    else if(top<box.top+50 || top>box.bottom)
      $('#viewport').scrollTop+=top-box.top-55
  }
}
function editor(e){
  editing=e.id||null
  formAction='event'
  show(editing?'编辑日程':'添加日程',`
   <label>日程名称<input id="title" maxlength="36" required placeholder="例如，线性代数" value="${esc(e.title)}" autofocus></label>
   ${e.focus?`<label>学习重点<input id="sessionFocus" maxlength="24" value="${esc(e.focus)}"></label>`:''}
   <div class="pair"><label>类别<select id="kind">${opts(kinds,e.kind)}</select></label>
   <label>日期<input id="date" type="date" min="${t.start}" max="${last()}" value="${e.date}" required></label></div>
   <div class="pair"><label>开始时间${time('start',e.start)}</label><label>结束时间${time('end',e.end)}</label></div>
   <label>地点（选填）<input id="place" maxlength="50" value="${esc(e.place)}" placeholder="教室、图书馆或线上"></label>
   ${editing?'':`<label>按周重复（含本周）<input type="number" id="repeat" value="1" min="1" max="${t.weeks}" required></label>`}`,
   foot('保存日程',editing?btn('remove','删除日程','danger'):''))
}
function slotEditor(index=-1){
  formAction='slots'
  show('设置时间段',`<p>点击起止时间可修改节次长度。调整适用于整个学期，已有活动的时间保持不变。</p>
   <div id="slots">${t.slots.map(s=>slotInput(...s)).join('')}</div>
   ${btn('addSlot',icon('plus',16)+'添加时间段','outline')}`,foot())
  if(index>=0)$('#slots').children[index]?.querySelector('input')?.focus()
}
function slotInput(a,b){
  return `<div class="slotEdit"><span></span><input type="time" value="${hm(a)}" required>至<input type="time" value="${hm(b)}" required>${btn('removeSlot',icon('close',16),'icon','title="移除此段"')}</div>`
}
function preferences(){
  const p=t.prefs
  formAction='prefs'
  show('学习偏好',`<p>学习安排必须遵守下列作息和每日总时长。手动录入的日程不受此限制。</p>
    <div class="pair"><label>最早开始${time('early',p.early)}</label><label>最晚结束${time('late',p.late)}</label></div>
    <label>每日学习上限（分钟）<input type="number" id="limit" required min="15" max="1440" value="${p.limit}"></label>
    <h3>优先满足</h3><div class="pair"><label>偏好时段<select id="period">${opts(['不限','上午','下午','晚上'],p.period)}</select></label>
    <label>休息间隔（分钟）<input type="number" id="rest" required min="0" max="180" value="${p.rest}"></label></div>
    <p>选择“不限”后，可根据最近 12 次确认的学习时段推断偏好。当前偏好为${state.learned[0]}（${state.learned[1]}）。</p>
    <label class="check"><input type="checkbox" id="clear">清除已学习的偏好</label>`,foot())
}
function termList(){
  show('切换课表',state.terms.map(s=>btn('switch',`<span><b>${s.name}${s.sample?' · 示例':''}</b><small>${s.start} 开学　共 ${s.weeks} 周</small></span>${icon(t.id===s.id?'check':'right')}`,'item '+(t.id===s.id?'sel':''),`data-id="${s.id}"`)).join('')+
    (t.sample?`<p>当前为可编辑的示例课表。可重新设置开学日期，并清空该学期内的示例和已添加的日程。</p>${btn('resetSample','重设示例学期','outline')}`:''),
    btn('create',icon('plus')+'新建学期','primary'))
}
function termForm(reset){
  formAction=reset?'resetSample':'create'
  const year=reset?t.year:t.year+(t.half===2?1:0)
  const half=reset?t.half:3-t.half
  show(reset?'重设示例学期':'新建学期',`<div class="pair"><label>学年起始年份<input id="year" type="number" min="1990" max="2180" value="${year}" required ${reset?'disabled':''}></label>
    <label>学期<select id="half" ${reset?'disabled':''}><option value="1">第一学期</option><option value="2" ${half===2?'selected':''}>第二学期</option></select></label></div>
    <label>第一周的周一<input id="opening" type="date" required></label>
    <label>学期周数<input id="weeks" type="number" min="1" max="32" required value="20"></label>
    ${reset?`<label class="check warning"><input type="checkbox" required>确认清空本学期全部 ${t.events.length} 条日程和偏好设置</label>`:''}`,foot(reset?'确认重设':'创建课表'))
  suggestDate()
}
function suggestDate(){
  const y=num('#year'),h=num('#half')
  if(y<1990||y>2180)return
  const d=new Date(y+(h===2),h===1?8:2,1)
  $('#opening').value=plus(local(d),-(d.getDay()+6)%7)
}
function importForm(){
  formAction='preview'
  show('导入课表',`<p>导入到 ${t.name}（${t.start} 至 ${last()}）。支持 UTF-8 或 GBK 编码的 CSV。</p>
    <a href="/api/template?term=${t.id}">${icon('download',16)}下载 CSV 模板</a>
    <label>选择课表<input type="file" accept=".csv" id="csv" required></label>
    <label>导入方式<select id="replace"><option value="0">合并到当前课表</option><option value="1">替换本学期全部日程</option></select></label>`,foot('检查并预览'))
}
function listRows(rows){
  return rows.map(e=>`<div class="tiny"><b>${esc(e.title)}${e.focus?' · '+esc(e.focus):''}</b><span>${short(e)}</span></div>`).join('')
}
function exportForm(){
  formAction='export'
  show('导出课表',`<p>${t.name} · 只导出已保存的日程。</p>
    <label>范围<select id="scope"><option>整个学期</option><option>当前周</option></select></label>
    <label>文件格式<select id="format"><option value="pdf">PDF · 打印版周课表</option><option value="csv">CSV · 可在 Excel 中编辑</option></select></label>`,foot('导出文件'))
}

function renderChat(){
  const thread=$('#thread'),input=$('#input')
  const history=messages.map(m=>`<div class="msg ${m.role}">${m.role==='assistant'?icon('spark',17):''}<div>${esc(m.text)}</div></div>`).join('')
  const options=busy?'<p class="loading">正在核对课表和时间约束…</p>':
    composing?`<div class="answerHint">${draft?'补充要求后会重新生成方案':'请在下方输入自己的处理方法'}${btn('backOptions','返回选项','quiet compact')}${btn('reject','不改动','quiet compact')}</div>`:
    draft?preview(draft,choice):pending?question(pending):''
  thread.innerHTML=(history||welcome())+options
  input.placeholder=composing?(draft?'补充时间、偏好或新的限制…':'输入自定义回答…'):'告诉我你的计划或想做的调整…'
  $('#send').disabled=busy
  if(!history)return
  const focus=draft && !composing && messages.at(-1)?.text===draft.message?$('#plans'):thread.querySelector('.msg:last-of-type')
  const anchor=pending&&!composing?thread.querySelector('.adjustments')?.previousElementSibling:focus
  thread.scrollTop=anchor&&!busy&&!composing?anchor.getBoundingClientRect().top-thread.getBoundingClientRect().top+thread.scrollTop-10:thread.scrollHeight
}
async function send(option){
  const input=$('#input'),text=option??input.value.trim()
  if(!text||busy)return
  busy=true
  if(!option)input.value=''
  messages.push({role:'user',text})
  renderChat()
  try{
    const next=await post('chat',{message:text,week,previous:draft?.draft??pending?.pending,choice:composing?null:choice})
    messages.push({role:'assistant',text:next.message})
    composing=false
    if(next.retain)return
    draft=next.draft?next:null
    pending=next.pending?next:null
    choice=0
    highlights=[]
    accepted=null
    if(draft)previewWeek()
    state.ready=true
    $('#model .signal').classList.add('ready')
  }catch(e){
    messages.push({role:'assistant',text:e.message})
    if(!option&&!input.value)input.value=text
  }finally{
    busy=false
    renderChat()
    renderCalendar()
  }
}
function previewWeek(){
  const plan=draft.plans[choice]
  week=getWeek(plan.rows[0]?.date||draft.old.date)
  if(plan.focus){
    const counts=new Map()
    for(const row of plan.rows){
      const monday=getWeek(row.date)
      counts.set(monday,(counts.get(monday)||0)+1)
    }
    for(const [monday,count] of counts)if(count>counts.get(week))week=monday
  }
}
function openChat(open=true){
  document.body.classList.toggle('folded',!open)
}
function trials(id){
  formAction='feedback'
  const all=state.trials
  if(!all.length){
    show('效果评估',`<div class="firstTrial">${icon('chart',34)}<h3>还没有已确认的方案</h3>
      <p>向学习助手提出一个安排，确认方案后，这里会记录交互轮次和修改次数，并开放 Excel 录入和大模型直出两组对照。</p></div>`+
      metricHelp(),btn('startChat','打开学习助手','primary'))
    return
  }
  const r=all.find(x=>x.id===id)||all[0]
  trialId=r.id
  const fmtScore=v=>v==null?'—':v+'%'
  const groups=[['manual','传统 Excel'],['direct','大模型直出'],['agent','交互式智能体']]
  const table=groups.map(([k,n])=>{
    const g=r[k]
    return `<tr><td>${n}</td>${g?`<td>${g.rounds}</td><td>${g.edits}</td><td>${fmtScore(g.score.hard)}</td><td>${fmtScore(g.score.soft)}</td>`:'<td colspan="4">未测</td>'}</tr>`
  }).join('')
  show('效果评估',`<select id="trial" aria-label="选择实验">${all.map(x=>`<option value="${x.id}" ${r.id===x.id?'selected':''}>${x.created.replace('T',' ')} · ${esc(x.title)} · ${esc(x.plan)}</option>`).join('')}</select>
    <p class="note">${esc(r.request)}</p>
    ${r.scoringVersion===2?'':'<p class="note">历史实验使用旧版评分，新增对照使用新版评分。含联动操作的结果请分开分析。</p>'}
    <div class="scrollTable"><table><thead><tr><th>实验组</th><th>交互轮次</th><th>修改次数</th><th>硬约束满足率</th><th>软偏好匹配度</th></tr></thead><tbody>${table}</tbody></table></div>
    ${r.evaluation?'<p class="note">批量评估。传统 Excel 为模拟操作（simulated），三组使用独立金标准评分。</p>':`<div class="row">${btn('manual',r.manual?'更新 Excel 记录':'录入 Excel 对照','outline compact')}${r.direct?'':btn('direct','运行一次 DeepSeek 直出','tint compact')}</div>`}
    <details><summary>查看评分依据与结果</summary><p class="note">${esc(r.rules)}</p>
    ${groups.filter(([k])=>r[k]).map(([k,n])=>`<h4>${n} · ${labels[r[k].action||r.action]||'未提交'}</h4>${listRows(r[k].rows)}
       ${linkedChanges(r[k]).map(({before,after})=>`<p>${after?'改期':'删除'} · ${esc(before.title)} ${short(before)}${after?' → '+short(after):''}</p>`).join('')}
       <p>${esc(r[k].score.failed.join('、')||'硬约束全部满足')}${r[k].score.failed.length?' 未满足':''} · 软偏好命中 ${r[k].score.softHits}/${r[k].score.softCount}</p>`).join('')}</details>
    ${metricHelp()}
    ${r.evaluation?'':`<h3>这次助手的安排符合你的预期吗？</h3>
    <div class="rating">${['很不满意','不满意','一般','满意','很满意'].map((s,i)=>`<label><input type="radio" name="rating" value="${i+1}" ${r.feedback?.stars===i+1?'checked':''} required><span>${i+1} · ${s}</span></label>`).join('')}</div>
    <input id="note" maxlength="300" value="${esc(r.feedback?.note)}" placeholder="哪些地方需要改进？（选填）">`}`,
    r.evaluation?`<a href="/api/report?term=${encodeURIComponent(t.id)}&batch=${encodeURIComponent(r.evaluation.batch)}">${icon('download',16)}导出本批实验 CSV</a>`:
    foot('保存评价',`<a href="/api/report?term=${t.id}">${icon('download',16)}导出实验 CSV</a>`),true)
}
function metricHelp(){
  return `<details><summary>实验方法与指标定义</summary>
    <p>三组使用确认前的同一课表。直出只接收首条请求和原始课表上下文，不接收追问答案。Excel 组在 CSV 中填写主任务，另选实际联动操作。三组分别提交各自的改动。统一以最终确认的约束评分，信息差也是实验的一部分。</p>
    <p>轮次为用户发送请求的次数，Excel 为 0，直出为 1。修改次数为看到方案后重新提出调整的次数，Excel 由参与者自报，直出固定为 0。</p>
    <p>硬约束满足率为通过检查的规则数占适用规则数的比例。软偏好匹配度按各时段对偏好时段、星期和休息间隔的命中比例计，未设置时显示“—”。</p></details>`
}
function manual(){
  const r=state.trials.find(x=>x.id===trialId)
  formAction='manual'
  show('Excel 对照组',`<p>原始请求 · ${esc(r.request)}</p>
    <a href="/api/original?term=${t.id}&id=${r.id}">${icon('download',16)}下载实验前课表</a>
    <p>在 Excel 中按相同表头填写变更后的日程，仅保留本次新增或调整的行，另存为 CSV。删除时只保留表头。不会修改当前课表。</p>
    <label>实际操作<select id="action">${Object.entries(labels).map(([k,n])=>`<option value="${k}" ${r.action===k?'selected':''}>${n}</option>`).join('')}</select></label>
    ${r.target?`<label class="check"><input type="checkbox" id="target">目标为 ${esc(r.target)}</label>`:''}
    ${linkedChanges(r.agent).length?'<h3>原日程如何处理？</h3><p>CSV 只填新增项，请按 Excel 中的实际结果逐项选择。改期保留原时长。</p>':''}
    ${linkedChanges(r.agent).map(({before:e},i)=>`<div class="linkedEdit">
      <label>${esc(e.title)} · ${short(e)}<select id="op${i}"><option value="">保留</option>
      <option value="delete">删除本次</option><option value="move">改期</option></select></label>
      <div class="pair" style="display:none"><label>新日期<input type="date" value="${e.date}" disabled required></label>
        <label>新开始时间<input type="time" disabled required></label></div></div>`).join('')}
    <label>修改次数<input id="edits" type="number" required min="0" placeholder="按实际情况填写"></label>
    <label>结果文件<input type="file" id="manualCSV" accept=".csv" required></label>`,foot('计算并记录',btn('backTrial','返回评估')))
}

async function submit(){
  const op=formAction
  let payload={},day
  switch(op){
    case 'event':
      day=val('#date')
      payload={id:editing,repeat:editing?1:num('#repeat'),event:{title:val('#title'),date:day,place:val('#place'),kind:val('#kind'),start:min(val('#start')),end:min(val('#end'))}}
      if($('#sessionFocus'))payload.event.focus=val('#sessionFocus')
      break
    case 'remove':payload={id:editing};break
    case 'slots':
      payload={slots:[...document.querySelectorAll('.slotEdit')].map(r=>[...r.querySelectorAll('input')].map(i=>min(i.value)))};break
    case 'prefs':
      payload={prefs:{early:min(val('#early')),late:min(val('#late')),period:val('#period'),limit:num('#limit'),rest:num('#rest')},clear:$('#clear').checked};break
    case 'create':case 'resetSample':
      payload={year:num('#year'),half:num('#half'),start:val('#opening'),weeks:num('#weeks')};break
    case 'preview':{
      upload={csv:await readCSV('#csv'),replace:val('#replace')==='1'}
      const result=await post('preview',upload)
      upload.day=result.first
      formAction='import'
      show('确认导入',`<p>共 ${result.count} 条，导入后本学期共有 ${result.total} 条日程。${result.count>6?'下方显示前 6 条。':''}</p>
        ${listRows(result.rows)}${upload.replace?`<p class="warning">将替换本学期原有的 ${t.events.length} 条日程，操作无法撤回。</p>`:''}`,foot(upload.replace?'确认替换':'合并导入'))
      return
    }
    case 'import':payload=upload;day=upload.day;break
    case 'export':{
      const fmt=val('#format')
      const r=await fetch(`/api/export?term=${t.id}&format=${fmt}${$('#scope').selectedIndex?'&week='+week:''}`)
      if(!r.ok)throw Error((await r.json()).error)
      const a=document.createElement('a')
      a.href=URL.createObjectURL(await r.blob());a.download=t.name+'.'+fmt;a.click()
      setTimeout(()=>URL.revokeObjectURL(a.href),15000)
      modal.close()
      toast('已导出 '+a.download)
      return
    }
    case 'manual':{
      const r=state.trials.find(x=>x.id===trialId)
      const adjustments=linkedChanges(r.agent).flatMap(({before},i)=>{
        const select=$('#op'+i),action=select.value
        if(!action)return []
        const [date,at]=select.closest('.linkedEdit').querySelectorAll('input')
        return [{id:before.id,action,...(action==='move'?{date:date.value,at:at.value}:{})}]
      })
      payload={id:trialId,adjustments,edits:num('#edits'),csv:await readCSV('#manualCSV'),action:val('#action'),target:$('#target')?.checked?r.targetId:null};break
    }
    case 'feedback':
      payload={id:trialId,stars:num('[name=rating]:checked'),note:val('#note')};break
    case 'direct':payload={id:trialId};break
    default:return
  }
  const out=await post(op==='event'?'save':op,payload)
  if(['feedback','manual','direct'].includes(op)){
    state.trials=out.trials
    trials(trialId)
    toast('已保存实验记录')
    return
  }
  highlights=[];accepted=null
  update(out,['create','resetSample','import'].includes(op),day)
  modal.close()
  toast('课表已更新')
}
async function act(b){
  const a=b.dataset.act,i=Number(b.dataset.i),id=b.dataset.id
  if(['import','term','edit','add','slots','prefs'].includes(a)&&(busy||draft))return toast('请先完成本次对话预览')
  if(busy&&['reject','confirm','choice','fresh','prev','next','today','custom','backOptions','adjust'].includes(a))return
  switch(a){
    case 'close':modal.close();break
    case 'prev':week=plus(week,-7);renderCalendar();break
    case 'next':week=plus(week,7);renderCalendar();break
    case 'today':week=getWeek(today());renderCalendar();if(!inWeek(today()))toast('今天不在该学期，已定位到最近一周');break
    case 'slots':slotEditor(Number(b.dataset.index));break
    case 'addSlot':{
      const inputs=document.querySelectorAll('.slotEdit input')
      const start=inputs.length?Math.min(1420,min(inputs[inputs.length-1].value)+10):480
      $('#slots').insertAdjacentHTML('beforeend',slotInput(start,Math.min(1439,start+60)))
      b.scrollIntoView({block:'nearest'});break
    }
    case 'removeSlot':b.parentElement.remove();break
    case 'add':editor({date:b.dataset.day||(inWeek(today())?today():week),start:Number(b.dataset.start??t.slots[0][0]),end:Number(b.dataset.end??t.slots[0][1]),kind:'课程'});break
    case 'edit':editor(t.events.find(x=>x.id===id));break
    case 'remove':
      formAction='remove'
      show('删除日程',`<p>确定删除「${esc(t.events.find(e=>e.id===editing).title)}」？只会删除所选日期的这一次。</p>`,foot('确认删除'));break
    case 'term':termList();break
    case 'create':case 'resetSample':termForm(a==='resetSample');break
    case 'switch':modal.close();await init(id);break
    case 'import':importForm();break
    case 'export':exportForm();break
    case 'prefs':preferences();break
    case 'model':{
      const check=await api('state?term='+t.id)
      state.ready=check.ready
      $('#model .signal').classList.toggle('ready',check.ready)
      show('DeepSeek V4.1 Flash',`<p>${check.ready?'已读取本地密钥。':'尚未配置密钥。'}使用官方 deepseek-flash 接口。</p>
        <p>在项目根目录将 config.example.json 复制为 config.json。已有配置文件时直接打开，将 API_key 值设为你的密钥，保存后直接发送消息即可。</p>
        <p>对话和直出将向 DeepSeek 发送请求内容、学习偏好和相关课表信息，可能消耗账户额度。手动编辑及文件导入导出都在本机完成。</p>`,btn('close','知道了','primary'));break
    }
    case 'fold':openChat(document.body.classList.contains('folded'));break
    case 'fresh':
      if(draft)return toast('请先确认改动或选择不改动')
      resetChat();renderCalendar();renderChat();$('#input').focus();break
    case 'suggest':$('#input').value=prompts[i][2];$('#input').focus();break
    case 'startChat':modal.close();openChat();$('#input').focus();break
    case 'send':await send();break
    case 'adjust':if(answers(pending)[i])await send(answers(pending)[i]);break
    case 'custom':
      composing=true;renderChat();renderCalendar();$('#input').focus();break
    case 'backOptions':composing=false;renderChat();renderCalendar();break
    case 'focus':openChat();$('#plans')?.scrollIntoView({block:'nearest'});break
    case 'choice':choice=i;previewWeek();renderChat();renderCalendar();break
    case 'jump':week=getWeek(b.dataset.date);renderCalendar();if(innerWidth<=940)openChat(false);break
    case 'reject':{
      const key=draft?.draft??pending?.pending
      busy=true
      try{if(key)await post('discard',{draft:key})}finally{busy=false}
      draft=null;pending=null;composing=false
      $('#input').value=''
      messages.push({role:'assistant',text:'已放弃草稿，原课表保持不变。'})
      renderCalendar();renderChat();break
    }
    case 'confirm':{
      if(!draft||composing)return
      busy=true
      let result
      try{result=await post('confirm',{draft:draft.draft,choice})}
      catch(e){
        if(!e.message.includes('方案已过期'))throw e
        messages.push({role:'assistant',text:e.message})
        busy=false;composing=true
        renderChat();renderCalendar();$('#input').focus()
        return
      }finally{busy=false}
      highlights=pendingEvents(draft.plans[choice]).map(x=>x.id)
      accepted=draft.draft
      const plan=draft.plans[choice]
      messages.push({role:'assistant',text:linkedChanges(plan).length>1?
        `已新增「${plan.rows[0].title}」，并按预览处理了 ${linkedChanges(plan).length} 项原日程。`:plan.removal?
        `已从本机课表删除 ${short(plan.removal)} 的「${plan.removal.title}」，并新增「${plan.rows[0].title}」。`:
        plan.relocation?'已保存新增日程和原日程的时间调整。':'已保存「'+plan.name+'」。可在效果评估中记录体验并进行对照实验。'})
      draft=null
      update(result)
      break
    }
    case 'unmark':highlights=[];accepted=null;renderCalendar();break
    case 'trials':trials(accepted);break
    case 'manual':manual();break
    case 'backTrial':trials(trialId);break
    case 'direct':
      formAction='direct'
      show('运行大模型直出',`<p>将向 DeepSeek 发送本次首条请求、原课表上下文及偏好，单次调用会消耗 API 额度。结果只用于对比，不会写入课表。</p>`,foot('开始运行',btn('backTrial','返回评估')));break
  }
}
document.addEventListener('click',async e=>{
  const b=e.target.closest('[data-act]')
  if(!b||b.disabled)return
  b.disabled=true
  try{await act(b)}catch(e){error(e)}finally{b.disabled=false}
})
document.addEventListener('change',e=>{
  if(e.target.matches('.linkedEdit select')){
    const fields=e.target.closest('.linkedEdit').querySelector('.pair')
    const moving=e.target.value==='move'
    fields.style.display=moving?'':'none'
    fields.querySelectorAll('input').forEach(input=>input.disabled=!moving)
  }
  if(e.target.id==='weekPick'){week=plus(t.start,Number(e.target.value)*7);renderCalendar()}
  if(['year','half'].includes(e.target.id))suggestDate()
  if(e.target.id==='trial')trials(e.target.value)
})
document.addEventListener('submit',async e=>{
  e.preventDefault()
  const b=e.target.querySelector('[type=submit]')
  if(!b||b.disabled)return
  const label=b.textContent
  b.disabled=true;b.textContent='处理中…'
  try{await submit()}catch(e){error(e)}finally{b.disabled=false;b.textContent=label}
})
$('#input').addEventListener('keydown',e=>{
  if(e.key==='Enter'&&!e.shiftKey&&!e.isComposing){e.preventDefault();send()}
})
if(innerWidth<=940)openChat(false)
init(localStorage.getItem('zx-term'))
