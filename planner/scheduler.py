"""从已解析的请求构造候选。硬约束先过滤，软偏好只参与排序。"""
from datetime import datetime, timedelta
from collections import Counter, defaultdict

from .domain import (Problem, check, clean, number, iso, minute, hm, bounds, uid,
                     validate_event, PERIODS)
from .intent import canonical_dates


def learned(term):
    pref = term["prefs"]["period"]
    if pref != "不限":
        return pref, "个人设置"
    counts = Counter(term["history"][-12:])
    if counts:
        key, n = counts.most_common(1)[0]
        if n >= 3 and n * 2 > sum(counts.values()):
            return key, "近期确认的学习安排"
    return "不限", "未设定"


def period_of(event):
    mid = (event["start"] + event["end"]) / 2
    return "上午" if mid < 720 else "下午" if mid < 1080 else "晚上"


def parse_days(values):
    check(isinstance(values, list), "请说明周几可以安排")
    return sorted(set(number(n, 1, 7, "星期") for n in values))


def exam_window(term, raw, now):
    """教学周从学期第一周的周一算起，与当前所查看的周无关。"""
    begin, finish = bounds(term)
    if raw.get("examWeek") is not None:
        week = number(raw["examWeek"],1,term["weeks"],"考试周次")
        check(raw.get("examWeekday"), f"第 {week} 周的周几考试？")
        day = number(raw["examWeekday"],1,7,"考试星期")
        exam = begin + timedelta(weeks=week-1,days=day-1)
    else:
        check(raw.get("examDate"), "考试在哪一天？可以告诉我第几周周几，或具体日期。")
        exam = iso(raw["examDate"])
    check(begin <= exam <= finish, f"考试日期 {exam} 不在本学期内，请核对考试日期。")
    check(exam >= now.date(), f"考试日期 {exam} 已过，请核对考试日期。")
    time = minute(raw["examTime"]) if raw.get("examTime") else None
    last = exam if time is not None else exam - timedelta(days=1)
    if raw.get("reviewEnd"):
        last = min(last, iso(raw["reviewEnd"]))
    first = iso(raw["reviewStart"]) if raw.get("reviewStart") else max(begin,now.date())
    if exam == now.date():
        check(time is not None, "今天几点开考？需要知道开考时间才能安排考前复习。")
        check(time > now.hour*60+now.minute, "今天的开考时间已过，请核对考试时间。")
    return first, last, time if last==exam else 1439, str(exam)


class RecommendationError(Problem):
    """建议无法执行，需要模型重新决定建议内容或向用户追问。"""


def event_buffer(term, raw):
    """以课表现有日程为准，在它开始前保留一段连续空档。"""
    if "beforeEvent" not in raw and "bufferMinutes" not in raw:
        return None
    check(raw.get("action")=="add" and raw.get("goal")!="exam_review",
          "目前只能给同日新增的活动预留与后续日程的间隔。")
    entry = next((e for e in term["events"] if e["id"]==raw.get("beforeEvent")),None)
    check(entry,"要在哪一项日程前预留时间？请补充当天的日程名称或开始时刻。")
    day = iso(entry["date"])
    check(iso(raw.get("first",entry["date"]))<=day<=iso(raw.get("last",entry["date"])),
          f"「{entry['title']}」在 {day}，和指定日期不一致。请核对要衔接的日程。")
    minutes = number(raw.get("bufferMinutes"),1,1439,"预留分钟数")
    start = entry["start"]-minutes
    check(start>0, f"「{entry['title']}」开始前当天没有足够时间，想调整哪项条件？")
    for event in term["events"]:
        if event["date"]==entry["date"] and event["start"]<entry["start"] and event["end"]>start:
            raise Problem(f"预留的 {hm(start)}–{hm(entry['start'])} 与「{event['title']}」冲突。"
                          "请核对需要预留的时间或后续日程。")
    purpose = clean(raw.get("bufferPurpose") or "","预留时间用途",12,False)
    return dict(id=entry["id"],title=entry["title"],date=entry["date"],minutes=minutes,purpose=purpose,
                start=start,end=entry["start"])


def buffer_summary(reserve):
    purpose = reserve.get("purpose") or "预留"
    return (f"{reserve['date'][5:]} 的「{reserve['title']}」在 {hm(reserve['end'])} 开始。"
            f"{purpose}时间为 {hm(reserve['start'])}–{hm(reserve['end'])}（{reserve['minutes']} 分钟），"
            f"本次活动最晚 {hm(reserve['start'])} 结束。")


def read_recommendation(value, duration, count, block, cap):
    """建议和用户指定的硬条件分开保存，不能用建议反推用户要求。"""
    try:
        check(isinstance(value,dict), "模型没有给出每次复习的具体安排。")
        reason = value.get("reason")
        check(isinstance(reason,str), "需要说明建议理由。")
        reason = clean(" ".join(reason.split()), "建议理由", 240)
        sessions = value.get("sessions")
        check(isinstance(sessions,list) and 1<=len(sessions)<=32, "建议应有 1 至 32 个学习时段。")
        check(all(isinstance(s,dict) for s in sessions), "学习时段应包含分钟数和学习重点。")
        lengths = [number(s.get("minutes"),1,1439,"单次分钟数") for s in sessions]
        focus = [clean(s.get("focus"),"单次学习重点",24) for s in sessions]
        check(not duration or sum(lengths)==duration, f"各次时长之和应为 {duration} 分钟。")
        check(not count or len(lengths)==count, f"用户指定了 {count} 次。")
        check(not block or all(n==block for n in lengths), f"每次需要正好 {block} 分钟。")
        check(not cap or max(lengths)<=cap, f"每次不能超过 {cap} 分钟。")
        check(sum(lengths)<=10080,"建议总时长超过 10080 分钟。")
    except Problem as e:
        raise RecommendationError(str(e)) from e
    result = dict(reason=reason, lengths=lengths, focus=focus)
    # 仅接受模型为可缩短的环节给出的备选分钟数，明确总量或定长时保持原量。
    if not duration and not block:
        lighter = [s.get("lightMinutes",n) for s,n in zip(sessions,lengths)]
        if lighter!=lengths and all(type(x) is int and 0<x<=n for x,n in zip(lighter,lengths)):
            result["lighter"] = lighter
    return result


def resolve(term, raw, week, now=None):
    """把软偏好、用户明确的硬条件和本地设置分开，拒绝不明确的目标。"""
    raw = canonical_dates(raw)
    now = now or datetime.now()
    begin, finish = bounds(term)
    check(begin <= week <= finish and week.weekday() == 0, "请先选择学期内的周次")
    op = raw.get("action")
    check(op in ("add", "move", "delete"), "要新增、调整，还是删除日程？")
    old = None
    if op != "add":
        old = next((e for e in term["events"] if e["id"] == raw.get("target")), None)
        check(old, "请说明要改动的那一项的原日期、时间和名称。")
        if op == "delete":
            return dict(action=op, old=old, title=old["title"], kind=old["kind"])
    base = old or {}
    if old:
        # 修改只覆盖明确给出的字段。另找空档必须由用户放开相应时间维度。
        raw = dict(raw)
        if not any(raw.get(k) for k in ("first","last","days","preferDays","flexibleDate")):
            raw.update(first=old["date"],last=old["date"],dateMode="hard")
        if not any(raw.get(k) for k in ("at","period","earliest","latest","flexibleTime")):
            raw.update(at=hm(old["start"]),timeMode="hard")
    title = clean(raw.get("title") or base.get("title"), "具体活动名称")
    kind = raw.get("kind") or base.get("kind", "学习安排")
    place = raw.get("place")
    if place is None:
        place = base.get("place", "")
    exam = None
    if op=="add" and raw.get("goal")=="exam_review":
        first, last, due, exam = exam_window(term,raw,now)
    else:
        first = iso(raw["first"]) if raw.get("first") else max(now.date(), week)
        last = iso(raw["last"]) if raw.get("last") else week + timedelta(days=6)
        due = minute(raw["due"]) if raw.get("due") else 1439
    reserve = event_buffer(term,raw)
    if reserve:
        first = last = iso(reserve["date"])
        due = min(due,reserve["start"])
    block = number(raw.get("block") or 0, 0, 1439, "单次时长")
    cap = number(raw["maxSession"], 1, 1439, "单次上限") if "maxSession" in raw else 0
    count = number(raw["sessions"],1,32,"次数") if "sessions" in raw else 0
    check(not cap or block <= cap, "指定的单次时长超过了每次上限，请调整其中一项。")
    at = minute(raw["at"]) if raw.get("at") else None
    preferred_at = preferred_date = None
    if not (exam or reserve):
        if raw.get("timeMode")=="soft" and not raw.get("endAt"):
            preferred_at,at = at,None
        if raw.get("dateMode")=="soft" and first==last and not raw.get("due"):
            preferred_date = str(first)
            first = max(begin,first-timedelta(days=first.weekday()))
            last = min(finish,first+timedelta(days=6))
    duration = raw.get("minutes")
    if raw.get("endAt"):
        check(at is not None,"请说明这项活动几点开始。")
        length = minute(raw["endAt"])-at
        check(length>0,"结束时间应晚于当天的开始时间。")
        check(not duration or duration==length,"活动时长和起止时刻不一致，请核对结束时间。")
        duration = length
    if not duration and old:
        duration = old["end"] - old["start"]
    if not duration and count and block:
        duration = count*block
    window_only = False
    if reserve:
        check(at is None or at<due,buffer_summary(reserve)+"请把开始时间提前。")
        if not duration and not raw.get("recommendation"):
            check(at is not None,buffer_summary(reserve)+"你打算几点开始，或安排多长时间？")
            # 只给出可用上限，等用户选中或补充时长后再进入可确认预览。
            stop = min(due,minute(raw["latest"]) if raw.get("latest") else 1439)
            for e in term["events"]:
                if e["date"]==reserve["date"] and e["end"]>at and e["start"]<stop:
                    check(e["start"]>at,f"{hm(at)} 与「{e['title']}」冲突，请调整开始时间。")
                    stop = e["start"]
            if kind=="学习安排":
                used = load_day([e for e in term["events"] if e["date"]==reserve["date"]],True)
                stop = min(stop,term["prefs"]["late"],at+term["prefs"]["limit"]-used)
            duration = min(stop-at,cap or 1440,block or 1440)
            check(duration>0,buffer_summary(reserve)+"所选时段没有可用空档。")
            window_only = True
        if at is not None and duration:
            check(at+duration<=due,buffer_summary(reserve)+f"从 {hm(at)} 开始最多有 {due-at} 分钟，想缩短活动还是提前开始？")
    advice = None
    suggested = not duration
    if op=="add" and ("recommendation" in raw or (suggested and (exam or cap or raw.get("goal")=="study_plan"))):
        advice = read_recommendation(raw.get("recommendation"),duration,count,block,cap)
        duration = sum(advice["lengths"])
    check(duration, f"「{title}」一共要安排多长时间？")
    duration = number(duration, 1, 10080, "总分钟数")
    if count:
        check(count <= duration, "总分钟数不足，请减少次数或增加总时长。")
        check(not cap or duration <= count*cap, f"{count} 次、每次最多 {cap} 分钟，只能安排 {count*cap} 分钟。需要增加次数还是减少总时长？")
        check(not block or duration == block*count, "次数、单次时长和总时长不一致，请核对。")
    check(first <= last and last >= now.date(), "所选日期已过或范围不正确，可以换成哪一天？")
    first = max(now.date(), first)
    check(begin <= first <= last <= finish, f"请在本学期（{begin} 至 {finish}）内指定时间。")
    prefs = term["prefs"]
    early, late = (prefs["early"], prefs["late"]) if kind == "学习安排" else (0, 1439)
    if raw.get("earliest"):
        early = max(early, minute(raw["earliest"]))
    if raw.get("latest"):
        late = min(late, minute(raw["latest"]))
    check(early < late, "可用时段与作息上限冲突，可以调整时间或修改偏好设置吗？")
    soft = raw.get("period") or "不限"
    check(soft in PERIODS, "偏好时段应为上午、下午、晚上或不限")
    source = "本次对话"
    if soft == "不限" and kind == "学习安排":
        soft, source = learned(term)
    template = validate_event(term, dict(title=title, kind=kind, place=place, focus=base.get("focus"), date=str(first),
                                         start=0, end=1), old["id"] if old else None)
    split = raw.get("split",bool(cap or exam or advice or count>1)) is True and not old
    if count==1:
        split = False
    if advice and not split and len(advice["lengths"])>1:
        raise RecommendationError("建议分成多次，但请求要求连续完成，请核对原话。")
    check(split or count<=1, "要求连续完成与指定多次冲突，想分几次完成？")
    check(split or not cap or duration<=cap, "连续完成会超过单次上限，可以分段吗？")
    if block:
        check(duration % block == 0, "总时长无法按指定的单次时长等分，想改为每次几分钟？")
        split = block < duration and not old
    days = parse_days(raw.get("days") or list(range(1, 8)))
    prefer = parse_days(raw.get("preferDays") or [])
    task = dict(action=op, old=old, title=title, kind=kind, template=template, minutes=duration,
                maxSession=cap, sessions=count, exam=exam, suggested=suggested,
                split=split, block=block, first=str(first), last=str(last), early=early,
                late=late, due=due, at=at, preferredAt=preferred_at, preferredDate=preferred_date,
                days=days, preferDays=prefer, period=soft,
                source=source, rest=prefs["rest"], limit=prefs["limit"],
                today=str(now.date()), clock=now.hour*60+now.minute+int(bool(now.second)),
                separate=raw.get("separate") is True)
    if prefs.get("wellbeing"):
        task["wellbeing"] = True
    if exam:
        task["examWeek"] = (iso(exam)-begin).days//7+1
        task["examTime"] = raw.get("examTime")
    if advice:
        task["advice"] = advice
    if reserve:
        task.update(reserve=reserve,windowOnly=window_only)
    return task


def day_window(t, day):
    if not t["first"] <= day <= t["last"] or iso(day).isoweekday() not in t["days"]:
        return 0, 0
    lo = max(t["early"], t["clock"] if day == t["today"] else 0)
    hi = min(t["late"], t["due"] if day == t["last"] else 1439)
    return min(lo, hi), hi


def by_date(events):
    groups = defaultdict(list)
    for e in events:
        groups[e["date"]].append(e)
    return groups


def remaining(events, t):
    return [e for e in events if not t["old"] or e["id"] != t["old"]["id"]]


def load_day(events, study=False):
    return sum(e["end"]-e["start"] for e in events if not study or e["kind"] == "学习安排")


def free_windows(t, day, events):
    """裁去过去的时间和已有活动，保留精确到分钟的连续空档。"""
    cursor, end = day_window(t, day)
    for event in sorted(events, key=lambda e: e["start"]) + [{"start": end, "end": end}]:
        if cursor >= end:
            break
        stop = min(event["start"], end)
        start = cursor if t["at"] is None else t["at"]
        if cursor <= start < stop:
            yield start, stop
        cursor = max(cursor, event["end"])


def capacity(t, fixed):
    """各日先按最长空档分配可用额度，再取最多 32 段。偏好和休息间隔不扣减容量。"""
    pieces, capped = [], []
    first, last = iso(t["first"]), iso(t["last"])
    for i in range((last-first).days+1):
        day = str(first+timedelta(days=i))
        busy = fixed.get(day, [])
        windows = sorted(free_windows(t, day, busy), key=lambda w: w[0]-w[1])
        if not windows:
            continue
        used = load_day(busy, True)
        available = max(0, t["limit"]-used) if t["kind"] == "学习安排" else 1440
        if available < sum(b-a for a,b in windows):
            capped.append((day, used, available))
        block = t["block"]
        cap = block or t.get("maxSession")
        single = t["separate"] or t["at"] is not None or not t["split"]
        slots = []
        for a,b in windows:
            step = cap or b-a
            for n in range(1 if single else min(32,(b-a+step-1)//step)):
                start = a+n*step
                end = min(b,start+step)
                if not block or end-start==block:
                    slots.append((start,end))
        # 先取较长的分段，再扣当天额度，避免零碎余量挤掉另一个完整时段。
        for a,b in sorted(slots,key=lambda w:w[0]-w[1]):
            length = min(b-a,available)
            if not length or (block and length<block):
                break
            pieces.append((length,day,a,b))
            available -= length
            if single:
                break
    pieces.sort(key=lambda p: -p[0])
    return pieces[:(t.get("sessions") or 32) if t["split"] else 1], capped


def pack(t, pieces, target_count=0):
    """贪心评分截断了小空档时，用容量计算时保留的可行位置补救。"""
    left, rows = t["minutes"], []
    if target_count and not t["block"]:
        # 在不等长的空档间分配，短空档先取，剩余分钟均分给较长的空档。
        size = min(len(pieces),target_count)
        while size < len(pieces) and sum(p[0] for p in pieces[:size]) < left:
            size += 1
        pieces = sorted(pieces[:size], key=lambda p:p[0])
    for i,(length, day, a, b) in enumerate(pieces):
        if not left:
            break
        length = min(length, left//(len(pieces)-i) if target_count and not t["block"] else left)
        if not length:
            continue
        start = a
        if t["at"] is None:
            lo, hi = PERIODS[t["period"]]
            preferred = max(a, lo)
            if preferred+length <= min(b, hi):
                start = preferred
        entry = dict(t["template"], date=day, start=start, end=start+length)
        if t["action"] == "add":
            entry["id"] = uid()
        rows.append(entry)
        left -= length
    return rows if not left else []


class NoFit(Problem):
    """保存可行分钟数，供对话层生成经过检查的后续选项。"""
    def __init__(self, message, maximum):
        super().__init__(message)
        self.maximum = maximum


def shortage(t, fixed, maximum, capped):
    start, end = t["first"], t["last"]
    span = start[5:] if start == end else start[5:]+" 至 "+end[5:]
    parts = []
    if start == t["today"] and t["clock"] >= t["late"]:
        parts.append(f"今天已过 {hm(t['late'])}。")
    if t["at"] is not None:
        for day, events in sorted(fixed.items()):
            lo,hi = day_window(t,day)
            if not lo <= t["at"] < hi:
                continue
            event = next((e for e in events if e["start"] < t["at"]+(t["block"] or t["minutes"])
                          and e["end"] > t["at"]), None)
            if event:
                parts.append(f"{day[5:]} {hm(t['at'])} 的安排与「{event['title']}」冲突。")
                break
    if capped:
        if len(capped) == 1:
            d, used, left = capped[0]
            parts.append(f"{d[5:]} 已安排学习 {used} 分钟，按每日 {t['limit']} 分钟的上限，还能安排 {left} 分钟。")
        else:
            parts.append(f"其中 {len(capped)} 天受每日 {t['limit']} 分钟学习上限限制。")
    if t["block"]:
        mode = f"每段 {t['block']} 分钟"
    elif t.get("maxSession"):
        mode = f"每次最多 {t['maxSession']} 分钟"
    else:
        mode = "允许分段" if t["split"] else "连续安排"
    if t["separate"]:
        mode += "、每天最多一次"
    if not capped and t["period"] != "不限":
        parts.append(f"已将{t['period']}作为偏好，其他允许时段也已计入。")
    summary = f"「{t['title']}」需要 {t['minutes']} 分钟，{span} 最多可排 {maximum} 分钟，还差 {t['minutes']-maximum} 分钟。"
    if not t["split"] or t["block"] or t.get("maxSession") or t["separate"]:
        parts.append(f"已按“{mode}”计算。")
    return NoFit(summary+("\n"+"".join(parts) if parts else ""), maximum)


def gap(e, others):
    return min((max(e["start"]-x["end"], x["start"]-e["end"]) for x in others if x is not e), default=1440)


def recovery_goal(t):
    """减负的目标间隔只用于排序，不改变用户偏好和统一评分标准。"""
    return max(30,t["rest"]*2)


def soft_tests(e, t, others):
    result = {}
    if t.get("preferredAt") is not None:
        result["偏好时刻"] = e["start"]==t["preferredAt"]
    if t.get("preferredDate"):
        result["偏好日期"] = e["date"]==t["preferredDate"]
    if t["period"] != "不限":
        a,b = PERIODS[t["period"]]
        result["偏好时段"] = a <= e["start"] and e["end"] <= b
    if t["preferDays"]:
        result["偏好星期"] = iso(e["date"]).isoweekday() in t["preferDays"]
    if t["rest"]:
        result["休息间隔"] = gap(e, others) >= t["rest"]
    if t.get("wellbeing"):
        result["保留午休"] = e["end"] <= 720 or e["start"] >= 780
        result["规律作息"] = 510 <= e["start"] and e["end"] <= 1290
        busy = [x for x in others if x is not e]
        result["当日负荷"] = load_day(busy)+e["end"]-e["start"] <= 360
    return result


def evaluate(t, events, rows, action):
    """三个实验组使用相同的任务、未改动的课表快照和判据。"""
    checks = {"操作正确": t["action"] == action}
    soft = []
    details = {}
    if t["action"] == "delete":
        checks["移除指定日程"] = len(rows) == 0 and action == "delete"
    else:
        fixed = by_date(remaining(events, t))
        changes = by_date(rows)
        checks.update({
            "目标活动": bool(rows) and all(e["title"] == t["title"] and e["kind"] == t["kind"] for e in rows),
            "日期与时间": bool(rows),
            "无冲突": bool(rows),
            "分段要求": bool(rows) and (t["split"] or len(rows) == 1)})
        if not t.get("suggested"):
            checks["总时长"] = load_day(rows) == t["minutes"]
        if t.get("sessions"):
            checks["指定次数"] = len(rows)==t["sessions"]
        if t.get("maxSession"):
            checks["单次上限"] = bool(rows) and all(e["end"]-e["start"] <= t["maxSession"] for e in rows)
        if t.get("reserve"):
            reserve = t["reserve"]
            checks["日程前预留时间"] = bool(rows) and all(
                e["date"]==reserve["date"] and e["end"]<=reserve["start"] for e in rows)
        if t["template"]["place"]:
            checks["地点"] = bool(rows) and all(e["place"] == t["template"]["place"] for e in rows)
        if t["kind"] == "学习安排":
            checks["每日学习上限"] = bool(rows)
        if "carry" in t:
            early_rows = [r for r in rows if r["date"] <= t["carry"]["until"]]
            checks["顺延前时长"] = load_day(early_rows) == t["carry"]["minutes"]
        if t["action"] == "move":
            checks["完成改动"] = len(rows) == 1 and any(rows[0][k] != t["old"][k]
                                                      for k in ("date","start","end","title","place","kind"))
        for day, entries in changes.items():
            all_rows = fixed[day]+entries
            lo,hi = day_window(t, day)
            if t["kind"] == "学习安排" and load_day(all_rows, True) > t["limit"]:
                checks["每日学习上限"] = False
            if t["separate"] and len(entries) > 1:
                checks["分段要求"] = False
            for e in entries:
                if not (lo <= e["start"] < e["end"] <= hi and (t["at"] is None or t["at"] == e["start"])):
                    checks["日期与时间"] = False
                if gap(e, all_rows) < 0:
                    checks["无冲突"] = False
                if t["block"] and e["end"]-e["start"] != t["block"]:
                    checks["分段要求"] = False
                for name,hit in soft_tests(e, t, all_rows).items():
                    soft.append(hit)
                    item = details.setdefault(name,dict(hits=0,count=0))
                    item["count"] += 1
                    item["hits"] += int(hit)
    return dict(hard=round(100*sum(checks.values())/len(checks),1),
                soft=round(100*sum(soft)/len(soft),1) if soft else None,
                failed=[key for key, val in checks.items() if not val], checks=checks,
                softCount=len(soft), softHits=sum(soft),
                **({"breakdown":details} if t.get("wellbeing") else {}))


def candidates(t, fixed, placed, length, style):
    """遍历实际空档。补充空档两端及偏好区间的边界，保留非整刻可行解。"""
    assigned = by_date(placed)
    day, last = iso(t["first"]), iso(t["last"])
    for offset in range((last-day).days+1):
        d = str(day + timedelta(days=offset))
        a,b = day_window(t,d)
        if b-a < length or t["separate"] and assigned[d]:
            continue
        busy = sorted(fixed[d]+assigned[d], key=lambda e:e["start"])
        if t["kind"] == "学习安排" and load_day(busy, True)+length > t["limit"]:
            continue
        rest = recovery_goal(t) if style=="轻松减负" else t["rest"]
        load = load_day(busy)
        cursor = a
        for item in busy + [dict(start=b,end=b)]:
            right = min(b,item["start"])-length
            if cursor <= right:
                times = {cursor, right, cursor+rest, right-rest, (cursor+right)//2, ((cursor+14)//15)*15,
                         ((cursor+rest+14)//15)*15, 480, 540, 840, 1140}
                if t["period"] != "不限":
                    start, end = PERIODS[t["period"]]
                    times.update((start, end-length))
                if t.get("wellbeing"):
                    times.update((510,720-length,780,1290-length))
                if t.get("preferredAt") is not None:
                    times.add(min(right,max(cursor,t["preferredAt"])))
                if t["at"] is not None:
                    times = {t["at"]}
                for start in sorted(times):
                    if not cursor <= start <= right:
                        continue
                    e = dict(t["template"], date=d, start=start, end=start+length)
                    if e == t["old"]:
                        continue
                    metrics = soft_tests(e,t,busy)
                    penalty = sum(not v for v in metrics.values())
                    night = max(0,e["end"]-1260)+max(0,480-start)
                    time_cost = offset*1440 + start
                    if style == "优先完成":
                        cost = time_cost + night*3 + penalty*90
                    elif style == "轻松减负":
                        deficit = max(0,rest-gap(e,busy))
                        cost = deficit**2*100 + load*5 + len(assigned[d])*1200 + penalty*500 + night*5 + start/20 + offset*10
                    else:
                        cost = penalty*1800 + night*5 + load + offset*100 + start/8
                        if t.get("preferredAt") is not None:
                            cost += abs(start-t["preferredAt"])*60
                        if t.get("preferredDate"):
                            cost += abs((iso(d)-iso(t["preferredDate"])).days)*100000
                    if style!="均衡安排" and t.get("preferredAt") is not None:
                        cost += abs(start-t["preferredAt"])*3
                    if style!="均衡安排" and t.get("preferredDate"):
                        cost += abs((iso(d)-iso(t["preferredDate"])).days)*1600
                    yield (cost,d,start), e
            cursor = max(cursor,item["end"])
            if cursor >= b:
                break


def advice_summary(t):
    lengths = t["advice"]["lengths"]
    if len(set(lengths))==1:
        timing = f"每次 {lengths[0]} 分钟"
    elif len(lengths)<=8:
        timing = "依次为 " + "、".join(map(str,lengths)) + " 分钟"
    else:
        timing = f"每次 {min(lengths)}–{max(lengths)} 分钟"
    return f"建议安排 {len(lengths)} 次，{timing}，合计 {sum(lengths)} 分钟。"


def summarize(t, *, include_timing=True):
    if t["action"] == "delete":
        return "仅删除选中的这一条，其他日程保持不变。"
    intro = ""
    if t.get("reserve"):
        intro = buffer_summary(t["reserve"])+"\n"
    if t.get("exam"):
        exam = iso(t["exam"])
        intro = f"第 {t['examWeek']} 周周{'一二三四五六日'[exam.weekday()]}（{exam}）"
        if t["examTime"]:
            intro += f"{t['examTime']} 开考。"
        else:
            intro += "考试，未指定开考时间，先避开考试当天。"
        if t["last"] < t["exam"]:
            intro += f"复习最晚安排到 {t['last'][5:]}。"
        intro += "\n"
    hard = [f"{t['first'][5:]} 至 {t['last'][5:]}",
            f"每天 {hm(t['early'])}–{hm(t['late'])}"]
    if include_timing and t.get("advice"):
        intro += advice_summary(t)+"\n"
    if not t.get("suggested"):
        hard.insert(0,f"共 {t['minutes']} 分钟")
    if t.get("sessions"):
        hard.append(f"共 {t['sessions']} 次")
    if t.get("maxSession"):
        hard.append(f"每次最多 {t['maxSession']} 分钟")
    if t["due"] < 1439 and t["due"]!=t.get("reserve",{}).get("start"):
        hard.append("末日 "+hm(t["due"])+" 前完成")
    if t["at"] is not None:
        hard.append(hm(t["at"])+" 开始")
    if t["kind"] == "学习安排":
        hard.append(f"每日学习 ≤ {t['limit']} 分钟")
    if len(t["days"]) < 7:
        hard.append("仅周"+"、".join("一二三四五六日"[d-1] for d in t["days"]))
    if "carry" in t:
        hard.append(f"截至 {t['carry']['until'][5:]} 安排 {t['carry']['minutes']} 分钟，其余顺延")
    if t["block"]:
        hard.append(f"每次 {t['block']} 分钟")
    elif not t["split"]:
        hard.append("连续完成")
    else:
        hard.append("可分段")
    if t["separate"]:
        hard.append("每天最多一次")
    soft = []
    if t.get("preferredDate"):
        soft.append("优先 "+t["preferredDate"][5:])
    if t.get("preferredAt") is not None:
        soft.append("优先 "+hm(t["preferredAt"])+" 开始")
    if t["period"] != "不限":
        soft.append(f"{t['period']}（{t['source']}）")
    if t["preferDays"]:
        soft.append("倾向周"+"、".join("一二三四五六日"[d-1] for d in t["preferDays"]))
    if t["rest"]:
        soft.append(("常规" if t.get("reserve") else "")+f"间隔 {t['rest']} 分钟")
    if t.get("wellbeing"):
        soft.extend(["避开 12:00–13:00","08:30–21:30 内完成","当天日程合计不超过 360 分钟"])
    return intro+"硬约束："+ "，".join(hard)+"。\n软偏好："+("，".join(soft) or "不限")+"。"


def _carry_plans(term, t):
    """只在用户选择顺延后应用分期时长，同一课表上独立求解两个互斥的日期范围。"""
    base = dict(t)
    carry = base.pop("carry")
    early = dict(base, last=carry["until"], minutes=carry["minutes"])
    later = dict(base, first=str(iso(carry["until"])+timedelta(days=1)),
                 minutes=t["minutes"]-carry["minutes"])
    before, after = generate(term, early), generate(term, later)
    plans = []
    # 各周可能合并了不同的重复方案，不能按数组下标拼接。
    def select(group,style):
        return next((p for p in group if p["name"]==style or style in p.get("equivalent",[])),group[0])
    seen = {}
    for name in ("均衡安排","优先完成","轻松减负"):
        first, second = select(before,name),select(after,name)
        key = (first["name"],second["name"])
        if key in seen:
            seen[key].setdefault("equivalent",[]).append(name)
            continue
        rows = first["rows"] + second["rows"]
        if len(rows)>32:
            continue
        score = evaluate(t,term["events"],rows,t["action"])
        if score["failed"]:
            continue
        reason = (f"保留每日上限，{carry['until'][5:]} 及以前排 {early['minutes']} 分钟，"
                  f"下周再排 {later['minutes']} 分钟，合计 {t['minutes']} 分钟。")
        seen[key] = dict(name=name, rows=rows, reason=reason, score=score)
        plans.append(seen[key])
    check(plans, "顺延后分段过多，请减少次数或延长每段时间。")
    if len(plans)==1:
        plans[0]["name"] = "可行安排"
    return plans


def preferred_count(t):
    if t.get("sessions"):
        return t["sessions"]
    if not t.get("exam") or not t["split"]:
        return 0
    if t["block"]:
        return t["minutes"]//t["block"]
    cap = t.get("maxSession") or t["minutes"]
    return (t["minutes"]+cap-1)//cap


def pick_session(t, fixed, rows, length, style, count):
    choices = candidates(t,fixed,rows,length,style)
    if count<=1 or style=="优先完成":
        return min(choices,key=lambda p:p[0],default=None)
    used = Counter(r["date"] for r in rows)
    first = iso(t["first"])
    span = (iso(t["last"])-first).days+1
    # 均衡和减负优先使用不同日期。均衡方案把复习间隔分散到整个备考期。
    offset = min(span-1,int((len(rows)+0.5)*span/count))
    target = first + timedelta(days=offset)
    def key(pair):
        (cost,day,start),_ = pair
        distance = abs((iso(day)-target).days) if style=="均衡安排" and (t.get("exam") or t.get("suggested")) else 0
        return used[day], distance, cost, day, start
    return min(choices,key=key,default=None)


def padded_windows(t, day, busy, rest):
    """把休息时间同时留给前后相邻的课程、活动和学习任务。"""
    for a,b in free_windows(t,day,busy):
        left = max((x["end"]+rest for x in busy if x["end"]<=a),default=a)
        right = min((x["start"]-rest for x in busy if x["start"]>=b),default=b)
        if max(a,left)<min(b,right):
            yield max(a,left),min(b,right)


def day_batches(t, day, windows, quota, lengths, preferred):
    """对同日多段，枚举能容纳的每个连续前缀，不更换科目或环节的先后顺序。"""
    if t["separate"] or t["at"] is not None or len(lengths)<2:
        return
    for rest,gaps in windows:
        for start_after in dict.fromkeys((preferred,0)):
            rows, earliest, used = [], start_after, 0
            for n in lengths:
                if used+n>quota:
                    break
                start = next((max(a,earliest) for a,b in gaps if max(a,earliest)+n<=b),None)
                if start is None:
                    break
                rows.append(dict(t["template"],date=day,start=start,end=start+n))
                used += n
                earliest = start+n+rest
                if len(rows)>=2:
                    yield rows.copy()


def batch_rank(t, style, busy, batch, offset, target_days):
    """各目标按优先级比较。相同长度前缀的未来可选日期相同，可丢弃较差状态。"""
    total = load_day(batch)
    others = busy+batch
    goal = recovery_goal(t) if style=="轻松减负" else t["rest"]
    deficit = sum(max(0,goal-gap(e,others))**2 for e in batch)
    misses = sum(not ok for e in batch for ok in soft_tests(e,t,others).values())
    clock = sum(e["start"] for e in batch)
    if style=="优先完成":
        # 完成日期由外层按天提前结束保证。同一天先满足休息，再比较结束时刻。
        return deficit, batch[-1]["end"] if len(target_days)==len(batch) else 0, offset*total, clock, misses
    if style=="轻松减负":
        # 缺少的休息越多越不利。优先避免连排，再控制当天所有课业与活动的负担。
        return deficit, len(batch)-1, 2*load_day(busy)*total+total**2, misses, clock
    # 总量固定时，最小化单日分钟数平方和等价于最小化每日新增时长方差。
    distance = sum((offset-target)**2 for target in target_days[:len(batch)])
    if t.get("wellbeing"):
        return misses, 2*load_day(busy)*total+total**2, deficit, distance, clock
    return total**2, distance, deficit, misses, clock


def ordered_sessions(t, fixed, style, lengths=None):
    """对日期、已完成的学习段数动态规划，同一日可以选取多个连续环节。"""
    lengths = lengths or t["advice"]["lengths"]
    count = len(lengths)
    first = iso(t["first"])
    span = (iso(t["last"])-first).days+1
    targets = [int((j+0.5)*span/count) for j in range(count)]
    slots = defaultdict(dict)
    for length in set(lengths):
        for (cost,day,_),entry in candidates(t,fixed,[],length,style):
            # 选单段时间时也要考虑真实间隔。早完成优先选能保留正常休息的最早空档。
            if style=="优先完成":
                cost = (max(0,t["rest"]-gap(entry,fixed[day])),entry["end"])
            if length not in slots[day] or cost<slots[day][length][0]:
                slots[day][length] = (cost,entry)

    states = {0: ((0,0,0,0,0),[])}
    for day, choices in sorted(slots.items()):
        offset = (iso(day)-first).days
        busy = fixed[day]
        quota = t["limit"]-load_day(busy,True) if t["kind"]=="学习安排" else 1440
        goal = recovery_goal(t) if style=="轻松减负" else t["rest"]
        windows = [(r,list(padded_windows(t,day,busy,r))) for r in dict.fromkeys((goal,t["rest"],0))]
        preferred = PERIODS[t["period"]][0]
        upcoming = states.copy()
        for i,(rank,rows) in states.items():
            if i==count or lengths[i] not in choices:
                continue
            batches = [[choices[lengths[i]][1]]]
            batches.extend(day_batches(t,day,windows,quota,lengths[i:],preferred))
            for batch in batches:
                j = i+len(batch)
                extra = batch_rank(t,style,busy,batch,offset,targets[i:])
                score = tuple(a+b for a,b in zip(rank,extra))
                if j not in upcoming or score<upcoming[j][0]:
                    upcoming[j] = (score,rows+batch)
        states = upcoming
        if style=="优先完成" and count in states:
            break
    if count not in states:
        raise RecommendationError(f"{t['first']} 至 {t['last']} 的空档放不下按顺序排列的 {lengths} 分钟。")
    rows = [dict(e,id=uid()) for e in states[count][1]]
    if t.get("advice"):
        for row,focus in zip(rows,t["advice"]["focus"]):
            row["focus"] = focus
    return rows


def daily_capacities(t,fixed):
    """每天最多可用的连续分钟数，已扣除当天现有学习负担。"""
    first,last = iso(t["first"]),iso(t["last"])
    amounts = []
    for i in range((last-first).days+1):
        day = str(first+timedelta(days=i))
        gaps = free_windows(t,day,fixed[day])
        quota = t["limit"]-load_day(fixed[day],True)
        usable = min(quota,max((b-a for a,b in gaps),default=0),t.get("maxSession") or 1440)
        if usable>0:
            amounts.append(usable)
    return amounts


def divide_minutes(total, ceilings):
    """先填满额度不足的日期，把余量尽可能均分，不损失余数。"""
    amounts = [0]*len(ceilings)
    for k,i in enumerate(sorted(range(len(ceilings)),key=ceilings.__getitem__)):
        remaining = len(ceilings)-k
        amounts[i] = min(ceilings[i],(total+remaining-1)//remaining)
        total -= amounts[i]
    return amounts if total==0 else []


def balanced_lengths(t, fixed, lengths):
    """在短空档和多段同日之间调剂建议分钟数，保持总量、顺序和上限。"""
    if t["block"]:
        return lengths
    limits = daily_capacities(t,fixed)
    if not 2<=len(limits)<=len(lengths):
        return lengths
    cap = t["maxSession"] or (max(lengths) if t.get("advice") else 1440)
    if len(limits)==len(lengths) and all(n<=c for n,c in zip(lengths,limits)):
        return lengths
    # 满足单次上限后，剩余段数优先分配到完整空档；最终仍用真实课表逐段验证。
    counts = [1]*len(limits)
    for _ in range(len(lengths)-len(limits)):
        i = min(range(len(counts)),key=lambda i:(counts[i],-limits[i],abs(i-len(counts)//2)))
        counts[i] += 1
    totals = divide_minutes(sum(lengths),[c+(k-1)*cap for c,k in zip(limits,counts)])
    proposed = [n for total,k in zip(totals,counts) for n in divide_minutes(total,[cap]*k)]
    if (len(proposed)!=len(lengths) or min(proposed)<1 or
            (t.get("advice") and any(n*2<old for n,old in zip(proposed,lengths)))):
        return lengths
    return proposed


def study_rows(t, fixed, style):
    """用同一组硬条件比较可执行的时长组合，避免优先完成被较长的分段拖到后几天。"""
    advice = t.get("advice")
    if advice:
        lengths = advice["lengths"]
        if style=="轻松减负":
            lengths = advice.get("lighter",lengths)
        options = [lengths]
    elif t["action"]=="add" and t["kind"]=="学习安排" and t["split"]:
        minutes = t["minutes"]
        count = t["sessions"] or (minutes//t["block"] if t["block"] else 0)
        counts = [count]
        if not count:
            cap = t["maxSession"] or 1440
            minimum = (minutes+cap-1)//cap
            spread = max(minimum,min(32,len(daily_capacities(t,fixed)),max(1,minutes//30)))
            counts = [spread]
            if style=="优先完成":
                counts = [max(minimum,(minutes+89)//90),max(minimum,(minutes+59)//60),spread]
            elif style=="轻松减负":
                # 总量固定、可自由分段时，即使只剩一天也能在长任务中途留出休息。
                counts = [max(spread,(minutes+59)//60),spread]
        options = []
        for count in dict.fromkeys(counts):
            if count<=32:
                n,remainder = divmod(minutes,count)
                options.append([n+1]*remainder+[n]*(count-remainder))
    else:
        return []

    # 保留每个主题的顺序。均衡时尝试调剂不等长的空档，其他方案也能使用这一组合。
    for lengths in options.copy():
        adjusted = balanced_lengths(t,fixed,lengths)
        if adjusted not in options:
            options.append(adjusted)

    feasible = []
    for lengths in options:
        try:
            rows = ordered_sessions(t,fixed,style,lengths)
        except RecommendationError:
            continue
        if style=="轻松减负":
            closest = plan_stats(rows,fixed)["minGap"]
            if closest is None or closest>=recovery_goal(t):
                return rows
            rank = -closest
        elif style=="均衡安排":
            rank = sum(load_day(v)**2 for v in by_date(rows).values())
        else:
            rank = (rows[-1]["date"],rows[-1]["end"])
        feasible.append((rank,rows))
    if feasible:
        return min(feasible,key=lambda pair:pair[0])[1]
    if advice:
        raise RecommendationError(f"{t['first']} 至 {t['last']} 的空档放不下按顺序排列的 {options[0]} 分钟。")
    # 实际空档不等长时，常规任务沿用可行容量分配。
    return []


def selected_task(t, plan):
    """预览、确认和评估使用实际选中方案的建议时长，保留原始硬条件。"""
    if not t.get("advice"):
        return t
    lengths = [e["end"]-e["start"] for e in plan["rows"]]
    return dict(t,minutes=sum(lengths),advice=dict(t["advice"],lengths=lengths))


def plan_stats(rows, fixed):
    groups = by_date(rows)
    daily = {d:load_day(entries) for d,entries in sorted(groups.items())}
    gaps = [gap(e,entries+fixed[d]) for d,entries in groups.items() for e in entries
            if len(entries)+len(fixed[d])>1]
    last = rows[-1]
    return dict(total=sum(daily.values()),daily=daily,peak=max(daily.values()),
                days=len(daily),finish=last["date"],end=hm(last["end"]),
                minGap=min(gaps) if gaps else None)


def explain_styles(t, plans, fixed):
    """所有差异均来自真实排入的时间，不能把目标休息时长当成实际间隔。"""
    for plan in plans:
        plan["stats"] = plan_stats(plan["rows"],fixed)
    baseline = plans[0]["stats"]
    for plan in plans:
        s = plan["stats"]
        name = plan["name"]
        finish = s["finish"][5:].replace("-","/")+" "+s["end"]
        if name=="均衡安排":
            low = min(s["daily"].values())
            span = str(low) if low==s["peak"] else f"{low}–{s['peak']}"
            plan["highlight"] = f"{s['days']} 天 · 每天 {span} 分钟"
            reason = f"尽量平分新增学习时间，分布在 {s['days']} 天，单日最多 {s['peak']} 分钟。"
            constrained = next((d for d,n in s["daily"].items()
                                if n<s["peak"] and load_day(fixed[d],True)+n==t["limit"]),None)
            if constrained:
                reason += (f"{constrained[5:]} 已有 {load_day(fixed[constrained],True)} 分钟学习，"
                           f"当天只能再排 {s['daily'][constrained]} 分钟。")
            if t.get("advice") and t["advice"]["lengths"]!=[r["end"]-r["start"] for r in plan["rows"]]:
                reason += "已调配各次时长，总量和学习顺序不变。"
        elif name=="优先完成":
            earlier = (iso(baseline["finish"])-iso(s["finish"])).days
            plan["highlight"] = f"{finish} 完成"
            reason = f"优先用靠前的空档，预计 {finish} 完成"
            if earlier>0:
                reason += f"，比均衡安排提前 {earlier} 天"
            reason += f"。单日最多 {s['peak']} 分钟。"
        elif name=="轻松减负":
            saved = t["minutes"]-s["total"]
            rest = s["minGap"]
            plan["highlight"] = f"最短间隔 {rest} 分钟" if rest is not None else "当天无其他日程"
            if saved:
                plan["highlight"] += f" · 少 {saved} 分钟"
            reason = f"精简可缩短的环节，少学 {saved} 分钟。" if saved else "保留学习总量，优先选择负担较轻的日期。"
            if rest is None:
                reason += "各次学习当天均无相邻日程。"
            else:
                reason += f"与同日相邻日程的最短间隔为 {rest} 分钟。"
                if rest<recovery_goal(t):
                    reason += f"受空档限制，部分间隔未达到 {recovery_goal(t)} 分钟。"
        else:
            continue
        if "carry" in t:
            reason += plan["reason"]
        if plan.get("equivalent"):
            reason += "在当前条件下，与“"+"、".join(plan["equivalent"])+"”的时段相同，已合并。"
        plan["reason"] = reason
        if t.get("advice"):
            plan["focus"] = [e["focus"] for e in plan["rows"]]
            plan["summary"] = advice_summary(selected_task(t,plan))
    return plans


def generate(term, t):
    if t["action"] == "delete":
        return [dict(name="删除日程", rows=[], reason="已核对原日期和时间，仅移除这一项。",
                     score=evaluate(t,term["events"],[],"delete"))]
    if "carry" in t:
        return explain_styles(t,_carry_plans(term,t),by_date(term["events"]))
    fixed = by_date(remaining(term["events"],t))
    pieces, capped = capacity(t, fixed)
    maximum = sum(p[0] for p in pieces)
    if maximum < t["minutes"]:
        if t.get("advice"):
            raise RecommendationError(str(shortage(t,fixed,maximum,capped)))
        raise shortage(t, fixed, maximum, capped)
    count = preferred_count(t)
    results, seen = [], {}
    styles = [("均衡安排",90,"兼顾完成时间与当天已有负担"),
              ("优先完成",120,"优先使用前几天的空档，减少截止前的压力"),
              ("轻松减负",45,"优先选择日程较少的日期，降低单日负担")]
    for style, size, reason in styles:
        rows = study_rows(t,fixed,style)
        left = 0 if rows else t["minutes"]
        while left and len(rows) < 32:
            if t.get("sessions") and len(rows)>=count:
                break
            remaining_count = max(1,count-len(rows))
            cap = t.get("maxSession") or left
            target = t["block"] or min(cap,(left+remaining_count-1)//remaining_count if count else
                                       (size if t["split"] else left))
            lengths = [min(left,target)]
            if t["split"] and not t["block"]:
                # 避免 140 分钟拆成 90 + 45 + 5 之类的零碎安排。
                if not count and target < left < 2*target:
                    lengths.insert(0, (left+1)//2)
                lengths += [v for v in [left,120,90,60,45,30,15]
                            if v <= min(cap,left-remaining_count+1) and v not in lengths]
            for n in lengths:
                pick = pick_session(t,fixed,rows,n,style,count)
                if pick:
                    break
            if not pick:
                break
            entry = pick[1]
            if t["action"] == "add":
                entry["id"] = uid()
            rows.append(entry)
            left -= n
        if left:
            rows = pack(t, pieces, count)
            reason = "按可用空档的实际长度分配时间"
        rows.sort(key=lambda r:(r["date"],r["start"]))
        fingerprint = tuple((r["date"],r["start"],r["end"]) for r in rows)
        if fingerprint in seen:
            seen[fingerprint].setdefault("equivalent",[]).append(style)
            continue
        score = evaluate(t,term["events"],rows,t["action"])
        if score["failed"]:
            continue
        peak = max(load_day(day_rows) for day_rows in by_date(rows).values())
        end = rows[-1]
        explain = f"{reason}。预计 {end['date'][5:]} {hm(end['end'])} 完成，单日新增最多 {peak} 分钟。"
        if score["softCount"]:
            explain += f"偏好命中 {score['softHits']}/{score['softCount']} 项。"
        plan = dict(name=style, rows=rows, reason=explain, score=score)
        seen[fingerprint] = plan
        results.append(plan)
    if not results:
        if t.get("exam"):
            raise Problem(f"在 {t['exam']} 开考前无法按这些条件安排复习。能否调整次数、时长或可用时段？")
        if t["old"]:
            raise Problem("这个时间和原日程相同，想改到哪一天、几点？")
        raise Problem("当前分段要求无法同时满足。希望每段多长、最晚哪天完成？")
    if len(results) == 1:
        results[0]["name"] = "可行安排"
        if len(results[0].get("equivalent",[]))==2:
            first = results[0]["rows"][0]
            if t["at"] is not None:
                results[0]["reason"] = f"保留指定的 {hm(t['at'])} 开始时间，完整安排 {t['minutes']} 分钟，不占用其他日程。"
            elif first["start"]==t.get("preferredAt"):
                results[0]["reason"] = f"{hm(first['start'])} 有足够的连续空档，可以满足你的时间偏好，无需移动其他日程。"
            else:
                results[0]["reason"] += "各方案时间相同，已合并。"
    if t.get("reserve"):
        reserve = t["reserve"]
        purpose = reserve.get("purpose") or "衔接"
        for plan in results:
            plan["reason"] = (f"{hm(reserve['start'])}–{hm(reserve['end'])} 留作{purpose}时间。"
                              f"确认后只添加「{t['title']}」，「{reserve['title']}」保持不变。")
    if t["action"]=="add" and t["kind"]=="学习安排":
        if len(results)==1 and t.get("advice"):
            results[0].update(focus=t["advice"]["focus"],summary=advice_summary(t))
        return explain_styles(t,results,fixed)
    return results
