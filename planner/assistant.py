"""一次用户输入产生一次状态转换。模型判断意图，程序验证，只有确认操作能写入。"""
from . import conflicts, deepseek, dialogue, intent
from .changes import linked
from .domain import Problem, check, hm, number
from .scheduler import (NoFit, RecommendationError, buffer_summary, generate, load_day,
                        resolve, selected_task, summarize)

DRAFT_VERSION = 8


def describe(e):
    return f"{e['date']} {hm(e['start'])}–{hm(e['end'])} {e['title']}"


def restore_conflict(prior,term,week,now):
    """继续旧对话时，用规范化后的单日日期重算当时漏掉的冲突，不改库中的草稿。"""
    if not prior or prior["plans"] or not prior["raw"].get("date"):
        return prior
    raw = intent.canonical_dates(prior["raw"])
    prior = dict(prior,raw=raw)
    if prior.get("conflicts") or raw.get("action")!="add":
        return prior
    try:
        task = resolve(term,raw,week,now)
    except Problem:
        return prior
    hits = conflicts.clashes(term,task)
    if hits:
        # 旧页面显示的是通用示例，不能将它的序号解释为新出现的删除按钮。
        prior.update(task=task,conflicts=hits,edits=conflicts.edit_choices(task,hits),recovered=True)
    return prior


def context_for(prior, choice, base, turns):
    asked = prior["asked"] if prior else 0
    payload = dict(base,对话=turns[-21:],已追问次数=asked,剩余追问次数=dialogue.LIMIT-asked)
    if not prior:
        return payload
    if prior["raw"]:
        payload["已识别需求"] = prior["raw"]
    if prior["alternatives"]:
        payload["上轮可选调整"] = [a["label"] for a in prior["alternatives"]]
    if prior.get("conflicts"):
        payload["当前冲突"] = prior["conflicts"]
    if prior["plans"]:
        if choice is not None:
            number(choice,0,len(prior["plans"])-1,"方案")
        else:
            payload["补充要求"] = "用户未选择任何备选方案，请按补充信息重新规划。"
        payload["备选方案"] = [
            dict(序号=i+1,选中=i==choice,风格=p["name"],理由=p["reason"],总分钟数=load_day(p["rows"]),
                 各段分钟数=[e["end"]-e["start"] for e in p["rows"]],
                 时段=[describe(e) for e in p["rows"]],联动调整=linked(p))
            for i,p in enumerate(prior["plans"])]
        task = prior["tasks"][choice or 0]
        payload["原操作"] = task["action"]
        if task["old"]:
            payload["原目标"] = task["old"]["id"]
    return payload


class Assistant:
    def __init__(self,term,week,now,turns,prior,choice,changes):
        self.term,self.week,self.now = term,week,now
        prior = restore_conflict(prior,term,week,now)
        self.turns,self.prior = turns,prior
        self.text = turns[-1]["text"]
        base = deepseek.context(term,week,now)
        self.payload = context_for(prior,choice,base,turns)
        self.doc = dict(version=DRAFT_VERSION,turns=turns,asked=self.payload["已追问次数"],raw={},
                        changes=changes,context=prior["context"] if prior else base,
                        alternatives=[],plans=[],tasks=[],task=None,conflicts=[],edits=[])
        self.reply = {}
        self.picked_edit = False

    def preview(self,items):
        """每个方案携带自己的约束快照，提交时按所选项验证。"""
        plans,tasks = [],[]
        seen = set()
        for item in items:
            task = item["task"]
            for plan in item.get("plans",[]):
                rows = plan["rows"]
                key = (tuple((e["date"],e["start"],e["end"]) for e in rows),
                       tuple((c["before"]["id"],describe(c["after"]) if c["after"] else None)
                             for c in linked(plan)))
                if key in seen:
                    continue
                seen.add(key)
                plan = dict(plan)
                if item.get("assumed"):
                    plan["name"] = f"方案 {len(plans)+1}"
                    plan["reason"] = item["reason"]+plan["reason"]
                plans.append(plan)
                tasks.append(task)
        check(plans,"没有可执行的安排。")
        task = tasks[0]
        if self.doc["asked"]==dialogue.LIMIT and len(plans)==1:
            other = conflicts.another_slot(self.term,task,plans[0])
            if other:
                plans.extend(other["plans"])
                tasks.append(task)
        self.doc.update(task=task,plans=plans,tasks=tasks)
        action = {"add":"新增","move":"调整","delete":"删除"}[task["action"]]
        message = f"「{task['title']}」{action}预览\n"
        if task.get("advice"):
            message += task["advice"]["reason"]+"\n"
        if len(linked(plans[0]))>1:
            message += f"涉及 {len(linked(plans[0]))} 项原日程。请核对每项变更，确认后一起保存。"
        elif len(plans)==1 and plans[0].get("removal"):
            message += f"确认后将同时删除本次「{plans[0]['removal']['title']}」并新增「{task['title']}」。当前课表尚未改动。"
        elif task.get("reserve") and len(plans)==1 and len(plans[0]["rows"])==1:
            message += f"{conflicts.slot(plans[0]['rows'][0])}，已在「{task['reserve']['title']}」前预留 {task['reserve']['minutes']} 分钟。"
        elif any(x.get("assumed") for x in items):
            message += "未确定的内容按各方案中的假设预览，确认前可以继续补充。"
        elif len(items)>1:
            message += "以下调整均经过冲突核对，请比较各项改动和理由。"
        else:
            same = len({p.get("summary") for p in plans})==1
            message += summarize(selected_task(task,plans[0]),include_timing=same)
        result = dict(stage="preview",message=message,action=task["action"],old=task["old"],plans=plans)
        if self.doc["asked"]==dialogue.LIMIT and len(plans)==1:
            result["routes"] = [dict(label="暂缓这次安排",reason="目前只找到一种满足全部硬约束的改法。也可以保持原课表，待条件变化后再排。")]
        return result

    def ask(self,question,choices=None,task=None,conflict=False):
        choices = choices or []
        if self.doc["asked"]>=dialogue.LIMIT:
            return self.finish(choices,conflict)
        self.doc["asked"] += 1
        self.doc.update(alternatives=choices,task=task)
        return dict(stage="question",message=question,conflict=conflict,
                    options=[o["label"] for o in choices],
                    examples=dialogue.examples(self.reply,question,choices,conflict))

    def finish(self,choices,conflict):
        """第五次答复后只给方案。先验证已知调整，再尝试仅补齐未知量。"""
        items = []
        for choice in choices:
            task = choice["task"]
            plans = choice.get("plans") or generate(self.term,task)
            if not choice.get("plans"):
                plans = [dict(plans[0],name=choice["label"],reason=choice["reason"]+plans[0]["reason"])]
            items.append(dict(task=task,plans=plans))
        raw = self.doc["raw"]
        if not choices and raw.get("action")=="add" and raw.get("title"):
            proposals = self.reply.get("proposals")
            guesses = list(proposals[:3]) if isinstance(proposals,list) else []
            guesses += [dict(assumptions={})]
            if not any(raw.get(k) for k in ("minutes","block","sessions","recommendation","endAt","beforeEvent")):
                guesses += [dict(assumptions=dict(minutes=n)) for n in (30,60)]
            for guess in guesses:
                if not isinstance(guess,dict) or not isinstance(guess.get("assumptions"),dict):
                    continue
                try:
                    assumptions = intent.canonical_dates(guess["assumptions"])
                    extra = {k:v for k,v in assumptions.items() if k in
                             ("minutes","recommendation","period","split","at","first","last") and k not in raw}
                    task = resolve(self.term,{**extra,**raw},self.week,self.now)
                    hits = conflicts.clashes(self.term,task)
                    if hits:
                        conflict = True
                        moves = conflicts.alternatives(self.term,task,hits,self.week,self.now)
                        plans = [x["plans"][0] for x in moves]
                    else:
                        plans = generate(self.term,task)
                except (Problem,TypeError,KeyError):
                    continue
                if not plans:
                    continue
                reason = str(guess.get("reason") or "")[:180]
                if extra or task.get("windowOnly"):
                    reason = f"暂按 {task['minutes']} 分钟预览。"+reason
                items.append(dict(task=task,plans=plans[:1] if extra else plans,reason=reason,assumed=True))
                if len(items)>=3:
                    break
        if items:
            return self.preview(items)
        # 不虚构目标、覆盖日程，或把放宽硬约束描述为可直接写入的排程。
        if conflict:
            routes = [dict(label="保留原日程，协调新增活动",reason="原时段已被占用，先获得新增活动可以改期的时间，再据此排入。"),
                      dict(label="保留新增活动的固定时间",reason="先协调原日程的其他可用时间，取得明确授权后再移动原项。")]
        elif not raw.get("action") and not raw.get("target"):
            # 甚至没有可靠的活动名称时，只建议空档，不创建虚构的课表项。
            routes = []
            for length,label,reason in [(30,"短时安排","适合先完成一项小任务。"),
                                        (60,"连续安排","可以集中处理一项需要较长时间的任务。")]:
                try:
                    task = resolve(self.term,dict(action="add",title="空档查询",minutes=length),self.week,self.now)
                    row = generate(self.term,task)[0]["rows"][0]
                    routes.append(dict(label=f"{label} · {conflicts.slot(row)}",reason=reason+"目标未确定，仅建议空档。"))
                except Problem:
                    routes.append(dict(label=label+" · 调整日期",reason=f"当前周可用时间不足 {length} 分钟，可另选一周。"))
        else:
            routes = [dict(label="保留已确定的要求",reason="可用时间或关键信息不足，暂缓写入，补充目标或日期后继续排程。"),
                      dict(label="重新指定可调整的条件",reason="保留原课表，补充可协商的时间、时长或分段方式后重新比较空档。")]
        return dict(stage="decision",message="当前条件下无法直接写入。以下两种处理方案均保留原课表。",routes=routes,options=[])

    def conflict(self,task,hits,raw,notice=""):
        if raw.get("removeConflict") and len(hits)==1 and not self.picked_edit and not dialogue.explicit_removal(self.text,hits[0]):
            notice = "请先确认是否仅取消这一次，或选择为原日程改期。"
            raw.pop("removeConflict")
        if raw.get("adjustments") or raw.get("relocate") or raw.get("removeConflict"):
            try:
                commands = raw.get("adjustments")
                if commands:
                    check(not raw.get("relocate") and not raw.get("removeConflict"),"请不要重复指定联动操作。")
                    if not self.picked_edit and isinstance(commands,list):
                        for cmd in commands:
                            if isinstance(cmd,dict) and cmd.get("action")=="delete":
                                old = next((e for e in hits if e["id"]==cmd.get("id")),None)
                                check(old and dialogue.explicit_removal(self.text,old),
                                      "请明确要取消哪几项，或为原日程改期。")
                    options = conflicts.batch(self.term,task,hits,commands,self.week,self.now)
                else:
                    options = conflicts.alternatives(self.term,task,hits,self.week,self.now,
                                                     raw.get("relocate"),raw.get("removeConflict"))
                if options:
                    self.doc.update(conflicts=hits,edits=conflicts.edit_choices(task,hits))
                    return self.preview(options)
                notice = "该日没有足够长的空档，请指定其他时间。"
            except Problem as error:
                notice = str(error)
            raw.pop("relocate",None)
            raw.pop("adjustments",None)
            raw.pop("removeConflict",None)
        options = conflicts.alternatives(self.term,task,hits,self.week,self.now)
        row = conflicts.requested(task)
        existing = "、".join(f"「{e['title']}」{hm(e['start'])}–{hm(e['end'])}" for e in hits)
        reason = "开始时间可调整" if task.get("preferredAt") is not None else "开始时间固定"
        message = f"「{task['title']}」{conflicts.slot(row)} 与{existing} 冲突。{reason}，你想怎么处理？"
        result = self.ask((notice+"\n" if notice else "")+message,options,task,True)
        if result["stage"] in ("question","decision"):
            edits = conflicts.edit_choices(task,hits)
            self.doc.update(conflicts=hits,edits=edits,task=task)
            if edits:
                result["examples"] = [e["label"] for e in edits]
        return result

    def retry_conflict(self,notice):
        raw = self.doc["raw"] = dict(self.prior["raw"])
        raw.pop("removeConflict",None)
        raw.pop("relocate",None)
        raw.pop("adjustments",None)
        task = resolve(self.term,raw,self.week,self.now)
        return self.conflict(task,conflicts.clashes(self.term,task),raw,notice)

    def run(self):
        picked = dialogue.selected(self.prior,self.text)
        task = None
        if picked:
            task = dict(picked["task"],today=str(self.now.date()),clock=self.now.hour*60+self.now.minute+int(bool(self.now.second)))
            raw = dict(self.prior["raw"],minutes=task["minutes"],split=task["split"])
            if not task.get("preferredDate"):
                raw.update(first=task["first"],last=task["last"])
            self.doc["raw"] = raw
            if picked.get("plans"):
                plans = picked["plans"]
                for plan in plans:
                    rows = plan["rows"]+[c["after"] for c in linked(plan) if c["after"]]
                    check(all(e["date"]>task["today"] or e["date"]==task["today"] and e["start"]>=task["clock"]
                              for e in rows),"该时段已过，请重新安排。")
                return self.preview([dict(picked,task=task)])
        else:
            edit = dialogue.edit_reply(self.prior,self.text)
            self.picked_edit = bool(edit)
            reply = edit or dict(deepseek.complete(deepseek.PARSE,self.payload))
            try:
                self.reply = reply = dialogue.link_edit(self.prior,reply)
            except Problem as error:
                return self.retry_conflict(str(error))
            if reply.get("cancel") is True:
                return dict(message="已取消，原课表保持不变。",done=True)
            if reply.get("action") or reply.get("removeConflict") or reply.get("relocate") or reply.get("adjustments"):
                reply.pop("answer",None)
            if reply.get("answer") and not (reply.get("question") or reply.get("proposals")):
                answer = str(reply["answer"]).strip()
                if self.prior and self.prior.get("edits"):
                    if not self.prior["plans"]:
                        return self.retry_conflict("还没有修改课表。请直接选下方的取消或改期，核对预览后再保存。")
                    if "已确认" in answer or "已保存" in answer or "分别提交" in answer:
                        return dict(message="两项改动仍在预览中。核对后点击确认即可一起保存，原课表尚未修改。",
                                    done=True,retain=True)
                # 模型可能把追问放进普通答复，甚至在问号后追加说明。第五轮答复后由本地强制出方案。
                if self.doc["asked"]==dialogue.LIMIT and not self.prior["plans"]:
                    self.doc["raw"] = intent.question_context(reply,self.turns,self.prior)
                    return self.finish([],False)
                if "？" in answer or "?" in answer:
                    self.reply = reply = dict(reply,question=answer)
                else:
                    return dict(message=answer[:1800],done=True,retain=bool(self.prior))
            if reply.get("question") or reply.get("proposals"):
                raw = intent.question_context(reply,self.turns,self.prior)
            else:
                raw = intent.reconcile(reply,self.turns,self.prior)
            raw = dialogue.normalize(raw,self.turns)
            raw = intent.reconcile_buffer(self.term,raw,self.text,self.prior)
            raw = intent.explicit_limits(self.term,raw,self.text)
            self.doc["raw"] = raw
        question = str(self.reply.get("question") or "").strip()[:1500]
        proposals = self.reply.get("proposals")
        if (proposals or question) and self.doc["asked"]==dialogue.LIMIT:
            if self.prior.get("edits") and raw.get("action")=="add":
                try:
                    candidate = resolve(self.term,raw,self.week,self.now)
                    hits = conflicts.clashes(self.term,candidate)
                    if hits:
                        return self.conflict(candidate,hits,raw)
                except Problem:
                    pass
            return self.finish([],False)
        if (not question and not task and raw.get("action")=="add" and raw.get("at") and raw.get("title")
                and not any(raw.get(k) for k in ("minutes","block","endAt","beforeEvent","bufferMinutes","goal","recommendation"))):
            question = f"「{raw['title']}」想安排多长时间？"
        if (question or proposals) and not raw.get("beforeEvent"):
            if raw.get("at") and raw.get("title") and raw.get("action")=="add":
                try:
                    probe = resolve(self.term,dict(raw,minutes=raw.get("minutes") or 1),self.week,self.now)
                    hits = conflicts.clashes(self.term,probe)
                    if hits and raw.get("minutes"):
                        return self.conflict(probe,hits,raw)
                    if hits:
                        return self.ask(f"{raw['at']} 已有「{hits[0]['title']}」，时间冲突。"+
                                        (question or "你希望怎样调整？"),conflict=True)
                except Problem:
                    pass
            if question:
                return self.ask(question)
        if proposals:
            return self.finish([],False)
        for attempt in range(2):
            try:
                task = task or resolve(self.term,raw,self.week,self.now)
                if task.get("windowOnly"):
                    proposed = dict(task,windowOnly=False)
                    generate(self.term,proposed)
                    start = task["at"]
                    label = f"按可用时段 {hm(start)}–{hm(start+task['minutes'])} 预览"
                    message = buffer_summary(task["reserve"])+f"\n从 {hm(start)} 开始，最多可安排 {task['minutes']} 分钟。"
                    return self.ask(message+(question or "想用满这段时间，还是提前结束？"),
                                    [dict(label=label,reason="利用完整空档，保留所需间隔。",task=proposed)],task)
                if question:
                    return self.ask(question)
                hits = conflicts.clashes(self.term,task)
                if hits:
                    return self.conflict(task,hits,raw)
                check(not (raw.get("relocate") or raw.get("removeConflict") or raw.get("adjustments")),
                      "没有匹配的冲突，原日程未改动。请核对日期和名称。")
                plans = generate(self.term,task)
                return self.preview([dict(task=task,plans=plans)])
            except NoFit as error:
                choices = dialogue.options(self.term,task,error,self.week)
                message = str(error)
                if picked and picked.get("repeat"):
                    message = "已按可分段计算。"+message
                if task.get("exam"):
                    message += "不会把复习顺延到考后。"
                return self.ask(message+"希望怎样调整？",choices,task,True)
            except RecommendationError as error:
                if not attempt and self.doc["asked"]<dialogue.LIMIT:
                    self.reply = deepseek.complete(deepseek.REVISE,dict(self.payload,待校验需求=raw,本地校验反馈=str(error)))
                    if self.reply.get("question"):
                        self.doc["raw"].pop("recommendation",None)
                        return self.ask(str(self.reply["question"])[:1500])
                    raw["recommendation"] = self.reply.get("recommendation")
                    task = None
                    continue
                return self.ask(f"{error} 课表未改动。希望调整哪些条件？")
            except Problem as error:
                return self.ask(question or str(error))
