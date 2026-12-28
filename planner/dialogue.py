"""追问、可执行选项和方案说明。所有可点击的排程建议都由服务端验证。"""
from datetime import timedelta
import re

from .domain import Problem, bounds, iso
from .scheduler import generate

LIMIT = 5


def normalize(raw, turns):
    """核验明说的分段许可；已分类的软硬时间完全遵循模型判断。"""
    raw = dict(raw)
    if raw.get("action")!="add":
        return raw
    text = re.sub(r"\s+","",turns[-1]["text"])
    if re.search(r"(?:不可以|不能|不允许|不要|不可)(?:分段|拆分)|必须连续",text):
        raw["split"] = False
    elif re.search(r"(?:可以|允许|可)(?:分段|拆分)",text):
        raw["split"] = True
        if not re.search(r"每段|每次|定长|分成|均分",text) and not raw.get("sameTask"):
            raw.pop("block",None)
        if not re.search(r"每天|每日|一天|分天|不同天",text) and not raw.get("sameTask"):
            raw.pop("separate",None)
    if raw.get("period") and not raw.get("timeMode") and not raw.get("sameTask"):
        # 避免同一偏好被模型重复填为硬窗口。
        if re.search(r"尽量(?:放在|安排在)?"+re.escape(raw["period"]),text) and not re.search(r"必须|只能|点|[:：]|前|后",text):
            for field in ("earliest","latest","at","due"):
                raw.pop(field,None)
    return raw


def selected(prior, text):
    """只解析本轮展示过的明确选择，自定义回答交给模型。"""
    if not prior or prior["plans"]:
        return None
    reply = re.sub(r"[\s。！!，,、]", "", text)
    for i,item in enumerate(prior["alternatives"],1):
        if (text==item["label"] or re.fullmatch(rf"(?:选|选择|用)?第?[{i}{'一二三四'[i-1]}](?:个|种|项|方案)?",reply)
                or item.get("code")=="reduce" and reply.removesuffix("吧")==f"只排{item['task']['minutes']}分钟"):
            return item
    task = prior.get("task")
    if task and not task.get("windowOnly") and task.get("split") and reply in ("可以分段","允许分段","分段"):
        return dict(task=task,repeat=True)
    return None


def edit_reply(prior, text):
    """已展示的冲突处理按钮和无歧义的单项取消短答，不依赖模型再次复述。"""
    edits = (prior or {}).get("edits",[])
    if not edits:
        return None
    for n,edit in enumerate(edits,len(prior["alternatives"])+1):
        index = rf"(?:选|选择)?第?[{n}{'一二三四五'[n-1]}](?:个|项|种)?[。！!]?"
        if text==edit["label"] or (not prior.get("recovered") and not prior["plans"] and re.fullmatch(index,text.strip())):
            return {k:v for k,v in edit.items() if k!="label"}
    if len(prior["conflicts"])!=1:
        return None
    old = prior["conflicts"][0]
    # 只匹配已显示的这次冲突，日期、否定句、条件句或指代不明时交由模型结合上下文理解。
    name = re.escape(old["title"])
    alias = old["title"].removeprefix("大学").removesuffix("课")
    if old["kind"]=="课程" and alias:
        name = rf"(?:{name}|{re.escape(alias)}课?)"
    day = re.escape(old["date"])
    verb = r"(?:直接)?(?:取消|删除|删掉|移除)"
    item = rf"(?:这次|这节|这堂|当天的)?{name}"
    clean = re.sub(r"[\s「」“”]","",text)
    new_title = re.escape(prior["task"]["title"])
    replacement = rf"(?:[,，]?(?:改成|改为|换成|替换为){new_title})?"
    cancel = rf"(?:把?{item}(?:请假)?[,，]?{verb}|{verb}{item})"
    if re.fullmatch(rf"(?:{day}[,，]?)?(?:请)?{cancel}(?:吧|掉)?{replacement}[。！!]?",clean):
        return dict(removeConflict=old["id"])
    return None


def explicit_removal(text, old):
    """模型的联动删除必须有本轮的明确指令。仅表示可以请假时，交给用户选择。"""
    text = re.sub(r"\s+","",text)
    if re.search(r"不要|别删|不删|勿删|不取消|不能|不想|是否|如果|能否|[?？]",text):
        return False
    dates = re.findall(r"\d{4}-\d{2}-\d{2}",text)
    if dates and old["date"] not in dates:
        return False
    return bool(re.search(r"取消|删除|删掉|删了|移除|去掉|不用上|不上了",text))


def link_edit(prior, reply):
    """对话正在处理冲突时，保留新增任务，避免把修改原项误作独立操作。"""
    if not (prior or {}).get("edits") or reply.get("standalone") is True:
        return reply
    if reply.get("adjustments"):
        return dict(reply,sameTask=True,action="add")
    old = prior["conflicts"][0]
    op = reply.get("action")
    if op in ("delete","move"):
        if len(prior["conflicts"])!=1:
            raise Problem("请说明每项冲突分别怎样处理，例如取消第一项、第二项改期。")
        if reply.get("target")!=old["id"]:
            raise Problem("指定的日程与当前冲突不符，请核对日期和名称。")
        if op=="delete":
            return dict(sameTask=True,removeConflict=old["id"])
        move = dict(id=old["id"])
        if reply.get("date") or reply.get("first"):
            move["date"] = reply.get("date") or reply["first"]
        if reply.get("at"):
            move["at"] = reply["at"]
        return dict(sameTask=True,relocate=move)
    if reply.get("removeConflict") or reply.get("relocate"):
        return dict(reply,sameTask=True)
    return reply


def options(term, task, failure, week):
    maximum = failure.maximum
    if task["action"]!="add" or any(task.get(k) for k in ("carry","exam","sessions","reserve")):
        return []
    choices = []
    def offer(label,reason,code="",**changes):
        changed = dict(task,**changes)
        try:
            generate(term,changed)
        except Problem:
            return
        choices.append(dict(label=label,reason=reason,code=code,task=changed))
    if not task["split"] and not task["block"]:
        offer("允许分段","利用多个连续空档，保持总量。","split",split=True)
    last = iso(task["last"])
    total = task["minutes"]
    if last==week+timedelta(days=6) and last<bounds(term)[1] and task["due"]==1439:
        end = str(last+timedelta(days=7))
        if maximum and task["split"]:
            offer(f"本周 {maximum} 分钟，剩余 {total-maximum} 分钟顺延到下周",
                  "用完本周剩余额度，保留学习总量。",last=end,carry=dict(until=task["last"],minutes=maximum))
        offer(f"全部 {total} 分钟移到下周","下周可以容纳完整任务。",first=str(last+timedelta(days=1)),last=end)
    if maximum:
        offer(f"只安排 {maximum} 分钟，取消剩余时长","只使用原期限内能排下的时间。","reduce",minutes=maximum)
    return choices


def examples(reply, question, choices, conflict):
    """优先使用模型结合本轮语境给出的例答，操作类按钮优先于文字示例。"""
    samples = reply.get("examples")
    supplied = samples if isinstance(samples,list) else []
    if "考试日期" in question or "考试周次" in question:
        fallback = ["改为下周五考试","我会补充具体的考试日期"]
    elif "多久" in question or "时长" in question or "多长" in question:
        fallback = ["安排 30 分钟","安排 1 小时"]
    elif conflict:
        fallback = ["保留原有日程，我可以改新活动的时间","新活动时间固定，先看原日程能否协调"]
    elif "复习" in question or "掌握" in question or "薄弱" in question:
        fallback = ["刚开始，先从基础过一遍","已完成一轮，主要想练错题"]
    else:
        fallback = ["优先使用本周空档，给我几个建议","保留现有日程，按可用时间推荐"]
    labels = {item["label"] for item in choices}
    result = []
    for sample in supplied+fallback:
        if len(labels)>=max(2,min(4,len(supplied)+len(choices))):
            break
        if isinstance(sample,str) and 0<len(sample.strip())<=100 and sample.strip() not in labels:
            labels.add(sample.strip())
            result.append(sample.strip())
    return result
