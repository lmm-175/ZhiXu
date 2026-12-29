"""把模型理解的任务与用户明确给出的教学周、次数和时长相互核对。"""
from datetime import timedelta
import re

from .domain import bounds, check, hm


NUM = r"(?:\d{1,5}|[零一二两三四五六七八九十百]{1,6})"
WEEK = re.compile(rf"第?({NUM})(?:教学)?周(?:的)?(?:周|星期|礼拜)?([一二三四五六日天1-7])")
COUNT = re.compile(rf"(?<!每)(?<!每天)(?<!每日)({NUM})(?:次|段)(?!课)")
DURATION = rf"(?:(?:{NUM}(?:\.\d+)?个?半?|半)小时(?:{NUM}分(?:钟)?)?|{NUM}分钟)"
PER = r"(?:每次|每段|每节|单次|单段|一次)(?:的?(?:复习|学习|练习|时长|时间)){0,2}"
CAP = re.compile(PER + rf"(?:[^，,。；;]{{0,5}}(?:不超过|别超过|不得超过|不超|最多|至多|上限为?|不长于|不多于|≤|<=|控制在|不要超过|不能超过))({DURATION})"
                 + "|" + PER + rf"(?:控制在|在)?({DURATION})(?:以内|之内|内|为限)")
FIXED = re.compile(PER + rf"(?:固定|为|改为|改成|安排)?({DURATION})")
REVIEW = r"复习|备考|温习|刷题|冲刺"
EXAM = r"考试|备考|考前|开考|要考|考.+之前|(?:周|星期|礼拜)[一二三四五六日天]考"
RESERVE = re.compile(rf"(?:预留出?|留出|空出|留足|留|间隔|提前)(?:至少|不少于|大约|约)?({DURATION})")
GAP_CONTEXT = re.compile(r"距离|间隔|相隔|之间|返程|回学校|返校|回校|路上|路程|车程|赶路|通勤|换场|转场")
REFERENCE = re.compile(r"(?:距离?|离|赶在|在|和|跟|^|(?<=[，,。；;]))(?:我的?)?(?:下午|晚上|上午)?"
                       r"([^，,。；;]{2,18}?)(?:的时间|开始前|之前|前|之间|还有|要留|得留)")
EXPLICIT_END = re.compile(rf"(?:到|至|[-–—~～])(?:中午|下午|晚上|上午)?{NUM}(?:点|时|[:：])"
                          rf"|{NUM}(?:点|时|[:：]\d\d)(?:半|{NUM}分?)?(?:结束|回来|返回|离开|收工)")


def integer(s):
    if s.isdigit():
        return int(s)
    for char, unit in (("百",100), ("十",10)):
        if char in s:
            a,b = s.split(char, 1)
            return (integer(a) if a else 1)*unit + (integer(b) if b else 0)
    return int("".join(str("零一二三四五六七八九".index(c)) for c in s.replace("两","二")))


def minutes(s):
    if "小时" not in s:
        return integer(s.split("分")[0])
    hours, tail = s.split("小时")
    amount = hours.replace("个","").replace("半","") or "0"
    h = float(amount) if "." in amount else integer(amount)
    return round(h*60) + (30 if "半" in hours else 0) + (integer(tail.split("分")[0]) if tail else 0)


def canonical_dates(raw):
    """将单日 date 转为同一天的两个边界。先转换再合并，避免新日期被上轮范围覆盖。"""
    if "date" not in raw:
        return raw
    raw = dict(raw)
    day = raw.pop("date")
    if day is not None:
        check(all(not raw.get(k) or raw[k]==day for k in ("first","last")),
              "指定日期与日期范围不一致，请给出这次活动的具体日期。")
        check(isinstance(day,str) and day.strip(),"请提供有效的活动日期。")
        raw["first"] = raw["last"] = day.strip()
    return raw


def stated_range(raw, text):
    """Only discard a redundant single date when the user literally stated both endpoints."""
    start,end=raw.get("first"),raw.get("last")
    if not (isinstance(start,str) and isinstance(end,str) and start<end
            and raw.get("date") in (start,end,"")):
        return raw
    pattern=re.escape(start)+r"\s*(?:至|到|~|～|—)\s*"+re.escape(end)
    if re.search(pattern,text) and len(re.findall(r"\d{4}-\d\d-\d\d",text))==2:
        return {k:v for k,v in raw.items() if k!="date"}
    return raw


CLOCK = r"(?:[01]?\d|2[0-3]):[0-5]\d"
WINDOW = re.compile(rf"(?:必须|只能|限定)在(?:每天|当日|当天)?({CLOCK})(?:至|到|[-–—~～])({CLOCK})(?:这个窗口|之间|以内|内)")
SPLIT_COUNT = re.compile(rf"(?:分为|分成|分|共)({NUM})(?:次|段)")
BLOCK = re.compile(rf"每(?:次|段)(?:固定|为|安排)?({DURATION})")
TOTAL = re.compile(rf"(?:一共|总计|合计|总共|总时长为?)({DURATION})")


def explicit_limits(term, raw, message):
    """核对单一、明确且互相一致的数字。附加的具体时刻、多个窗口或含歧义的说明不作推断。"""
    if raw.get("action") not in ("add","move") or raw.get("goal")=="exam_review":
        return raw
    text=re.sub(r"\s+","",message).replace("：",":")
    fields=dict(raw)
    def clear(*names):
        for name in names:
            fields.pop(name,None)
    times=re.findall(CLOCK,text)
    windows=WINDOW.findall(text)
    if len(windows)==1:
        start,end=windows[0]
        fields.update(earliest=start,latest=end)
        # Distinguish an allowed window from a fixed appointment inside it.
        if len(times)==2 or (fields["action"]=="move" and "另找空档" in text and len(times)==3):
            clear("at","timeMode","endAt")
            fields["flexibleTime"]=True
    if fields["action"]!="add":
        return fields
    counts,blocks,totals=SPLIT_COUNT.findall(text),BLOCK.findall(text),TOTAL.findall(text)
    if len(counts)==len(blocks)==len(totals)==1 and not re.search(r"已(?:经)?(?:做|学|完成)|(?:最多|至少|不超过)分",text):
        count,block,total=integer(counts[0]),minutes(blocks[0]),minutes(totals[0])
        check(count*block==total,"次数、每次时长与总量不一致，请核对。")
        fields.update(sessions=count,minutes=total,block=block,split=count>1)
        if re.search(r"每(?:天|日)最多(?:一|1)次",text):
            fields["separate"]=True
        clear("recommendation")
    continuous=re.findall(rf"(?:连续|持续)({DURATION})",text)
    if len(continuous)==1 and not counts and not totals and not re.search(r"至少连续|最多连续|每次连续|已经连续",text):
        fields.update(minutes=minutes(continuous[0]),split=False)
    pref=re.findall(r"(?:尽量(?:安排在|放在|选)?|偏好)(上午|下午|晚上)",text)
    if len(pref)==1:
        fields["period"]=pref[0]
    anchors=re.findall(rf"({CLOCK})(?:开始)?的[「《“]([^」》”]+)[」》”](?:课)?(?:之前|前)",text)
    reserve=list(RESERVE.finditer(text))
    lower=re.findall(rf"最早({CLOCK})(?:开始)?",text)
    if len(lower)==1:
        fields["earliest"]=lower[0]
        if len(times)==1 or len(times)==2 and len(anchors)==1:
            clear("at","timeMode","endAt")
    if len(anchors)==len(reserve)==1:
        at,name=anchors[0]
        date_tokens=re.findall(r"\d{4}-\d\d-\d\d",text)
        day=date_tokens[0] if len(date_tokens)==1 else fields.get("first")
        matches=[e for e in term["events"] if e["date"]==day and e["title"]==name
                 and hm(e["start"]).lstrip("0")==at.lstrip("0")]
        if len(matches)==1:
            fields.update(beforeEvent=matches[0]["id"],bufferMinutes=minutes(reserve[0][1]))
            if "转场" in text:
                fields["bufferPurpose"]="转场"
            if "已有课程不动" in text or "不改动原课" in text:
                clear("relocate","removeConflict","adjustments")
    return fields


def reconcile_buffer(term, raw, text, prior=None):
    """核对明确的留时表达，防止把唯一的路程时长当作活动时长。"""
    if raw.get("action")!="add" or raw.get("goal")=="exam_review":
        return raw
    text = re.sub(r"\s+", "", text)
    matches = list(RESERVE.finditer(text))
    reference = REFERENCE.search(text)
    linked = raw.get("beforeEvent") or raw.get("bufferMinutes")
    # “留出一小时看书”“提前一小时开始”本身没有说明与后续日程的关系。
    if not linked and not (len(matches)==1 and reference and GAP_CONTEXT.search(text)
                           and not matches[0][0].startswith("提前")):
        return raw
    raw = dict(raw)
    if re.search(r"回学校|返校|回校",text):
        raw["bufferPurpose"] = "返校"
    if len(matches)==1:
        duration = minutes(matches[0][1])
        raw["bufferMinutes"] = duration
        other = RESERVE.sub("",text)
        if not re.search(DURATION,other) and not EXPLICIT_END.search(other):
            # 修改间隔时沿用上轮用户给定的活动时长，不能把推算出的上限当作用户指定的结束时间。
            old = (prior or {}).get("raw",{}) if raw.get("sameTask") else {}
            for field in ("minutes","endAt","block","maxSession"):
                if field in old:
                    raw[field] = old[field]
                else:
                    raw.pop(field,None)
    weeks = list(WEEK.finditer(text))
    if len(weeks)==1:
        week,weekday = weeks[0].groups()
        week = integer(week)
        check(1<=week<=term["weeks"],"请核对这项活动所在的教学周。")
        day = int(weekday) if weekday.isdigit() else "一二三四五六日".index(weekday.replace("天","日"))+1
        raw["first"] = raw["last"] = str(bounds(term)[0]+timedelta(weeks=week-1,days=day-1))
    if reference and matches:
        name = reference[1].removesuffix("课") if len(reference[1])>2 else reference[1]
        # 仅在一个明确的日期内尝试补全简称，绝不在跨周同名日程中任选一条。
        if raw.get("first") and raw.get("last",raw["first"])==raw["first"]:
            candidates = [e for e in term["events"] if e["date"]==raw["first"] and
                          (name in e["title"] or e["title"] in name)]
            if len(candidates)>1:
                timed = [e for e in candidates if hm(e["start"]) in name or
                         (e["start"]%60==0 and f"{e['start']//60}点" in name)]
                if len(timed)==1:
                    candidates = timed
            if len(candidates)==1:
                raw["beforeEvent"] = candidates[0]["id"]
            elif candidates:
                raw.pop("beforeEvent",None)
    return raw


def reconcile(raw, turns, prior):
    """只核对明示的数字和日期，不改写模型的问题、建议内容或复习进度。"""
    if raw.get("question") or raw.get("answer") or raw.get("cancel"):
        return raw
    raw = dict(canonical_dates(stated_range(raw,turns[-1]["text"])))
    text = re.sub(r"\s+", "", turns[-1]["text"])
    old = canonical_dates((prior or {}).get("raw", {}))
    if raw.get("sameTask") is True:
        # 新一轮建议必须重新给出。上次的建议不转换为用户的硬约束。
        inherited = {k:v for k,v in old.items() if k not in ("recommendation","sameTask","removeConflict","relocate","adjustments")}
        if raw.get("examDate"):
            inherited.pop("examWeek",None)
            inherited.pop("examWeekday",None)
        if raw.get("maxSession"):
            inherited.pop("block",None)
        if raw.get("endAt"):
            inherited.pop("minutes",None)
        elif raw.get("minutes"):
            inherited.pop("endAt",None)
        raw = {**inherited, **raw}
    raw = {k:v for k,v in raw.items() if v is not None}
    if raw.get("action")!="add":
        return raw
    if not old and len(turns)>1 and raw.get("goal")=="exam_review":
        text = "，".join(re.sub(r"\s+", "", m["text"]) for m in turns if m["role"]=="user")
    weeks = list(WEEK.finditer(text))
    if raw.get("goal")=="exam_review" or (weeks and re.search(EXAM,text) and re.search(REVIEW,text)):
        raw.update(goal="exam_review",kind="学习安排")
        if len(weeks)==1:
            week = weeks[0]
            d = week[2]
            raw.update(examWeek=integer(week[1]), examWeekday=int(d) if d.isdigit() else
                       "一二三四五六日".index(d.replace("天","日"))+1)
            raw.pop("examDate",None)
            if raw.get("days")==[raw["examWeekday"]] and not re.search(r"周|星期|礼拜",WEEK.sub("",text)):
                raw.pop("days")
        for k in ("first","last","due"):
            raw.pop(k,None)
        if raw.get("examTime") and raw.get("at")==raw["examTime"] and not re.search(r"每天|固定|每次.{0,5}[点:：]",text):
            raw.pop("at")
    # 只防止同一条明确的单次上限被重复当作固定时长、总量或一次任务。
    # 不从叙述中数“次”和“小时”，这些数字可能是已经完成的学习记录。
    caps = list(CAP.finditer(text))
    if len(caps)==1:
        cap = minutes(caps[0][1] or caps[0][2])
        raw["maxSession"] = cap
        other = CAP.sub("",text)
        if not FIXED.search(other) and raw.get("block")==cap:
            raw.pop("block")
        if not re.search(DURATION,other) and raw.get("minutes")==cap and old.get("minutes")!=cap:
            raw.pop("minutes")
        if raw.get("sessions")==1 and not COUNT.search(other) and old.get("sessions")!=1:
            raw.pop("sessions")
            raw.pop("split",None)
    return raw


def question_context(reply, turns, prior):
    """保存追问时已明确的条件，连续追问只补充同一任务的信息。"""
    known = reply.get("intent")
    previous = canonical_dates((prior or {}).get("raw",{}))
    if not isinstance(known,dict) or not known:
        return previous
    known = dict(canonical_dates(stated_range(known,turns[-1]["text"])))
    if reply.get("sameTask") is True or known.get("sameTask") is True:
        known = {**previous,**known}
    known.pop("recommendation",None)
    known.pop("sameTask",None)
    return reconcile(known,turns,prior)
