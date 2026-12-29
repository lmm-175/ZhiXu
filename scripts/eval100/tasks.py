"""Seeded scenarios with a verified, pre-model feasibility witness."""
from collections import Counter
from datetime import datetime, time, timedelta
import hashlib
import json
from random import Random

from planner.changes import assess, decode
from planner.domain import Problem, bounds, check, hm, iso, overlap, validate_calendar
from planner.scheduler import generate, resolve

DEFAULT_SEED = 20261228
WEEKDAYS = "一二三四五六日"
TOPICS = {
    "备考": ("学习安排", ["概率论错题复盘", "英语听力练习", "电路期末复习", "线代计算训练", "程序设计模拟题"]),
    "作业": ("学习安排", ["离散数学作业", "微积分习题订正", "算法题整理", "机械制图作业", "数据结构练习"]),
    "实验报告": ("学习安排", ["物理实验报告", "电路实验数据整理", "化学实验记录", "测量误差分析", "光学实验报告"]),
    "个人生活": ("个人生活", ["操场慢跑", "整理宿舍", "游泳练习", "去图书馆还书", "校园散步"]),
    "集体活动": ("集体活动", ["社团例会", "小组排练", "志愿活动分工会", "班委碰头会", "课程展示彩排"]),
    "分段学习": ("学习安排", ["考前错题复盘", "英语阅读练习", "力学题整理", "统计学刷题", "实验报告分段整理"]),
    "联动": ("集体活动", ["项目进度会", "比赛分工会", "小组录制", "班级讨论会", "社团彩排"]),
}
OPENINGS = [
    "帮我加一项{kind}「{title}」", "想在课表上记一下{kind}「{title}」",
    "课表里能加个{kind}「{title}」吗", "麻烦留一段时间做「{title}」，归到{kind}",
    "我想把「{title}」排进去，类别选{kind}",
]
MOVE = [
    "把{old}挪到{when}", "{old}这项帮我改到{when}",
    "我想给{old}换个时间，改在{when}", "{old}要调一下，安排到{when}",
    "帮我重新排一下{old}，新时间是{when}",
]
DELETE = [
    "课表里{old}帮我删掉，只动这一条。", "{old}不用去了，取消这一次就行。",
    "我想把{old}从课表上去掉，其他照旧。", "麻烦取消{old}。",
    "{old}这场取消了，把这一条划掉吧。",
]


def json_text(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest(value):
    return hashlib.sha256(json_text(value).encode()).hexdigest()


def designation(day, week, rng):
    day = iso(day) if isinstance(day, str) else day
    weekday = WEEKDAYS[day.weekday()]
    if (day-week).days in range(7) and rng.randrange(3) == 0:
        return f"本周{weekday}"
    if (day-week).days in range(7, 14) and rng.randrange(3) == 0:
        return f"下周{weekday}"
    return f"{day.month}月{day.day}日"


def probes_for(events, probes):
    return sorted({e["id"] for e in events if any(overlap(e, p) for p in probes)})


def window(rng, events, dates, length, *, ignore=(), existing=None):
    candidates = []
    for day in dates:
        for start in range(480, 1320-length+1, 15):
            row = dict(date=str(day), start=start, end=start+length)
            if existing and (str(day), start)==(existing["date"], existing["start"]):
                continue
            if not any(e["id"] not in ignore and overlap(e,row) for e in events):
                candidates.append(row)
    check(candidates, "没有可用空档")
    return rng.choice(candidates)


def design(seed):
    # The first task exercises the real linked-confirmation path.
    rows = [("linked", i) for i in range(20)] + [("busy_add", i) for i in range(18)]
    rows += [("free_add", i) for i in range(22)] + [("busy_move", i) for i in range(7)]
    rows += [("free_move", i) for i in range(18)] + [("delete", i) for i in range(15)]
    first, rest = rows[0], rows[1:]
    Random(seed).shuffle(rest)
    return [first]+rest


def candidate(term, rng, week, now, typ, n, variant):
    events = term["events"]
    begin, end = bounds(term)
    dates = [week+timedelta(days=i) for i in range(1, 7) if week+timedelta(days=i)<=end]
    nearby = [e for e in events if dates[0]<=iso(e["date"])<=min(end,week+timedelta(days=13))]
    family = {
        "linked":"联动", "busy_add":["个人生活","集体活动","作业"][n%3],
        "free_add":(["分段学习"]*8+["备考","作业","实验报告","个人生活","集体活动"]*3)[n],
        "free_move":"改期", "busy_move":"改期", "delete":"删除",
    }[typ]
    action = "delete" if typ=="delete" else "move" if typ.endswith("move") else "add"
    answers, commands, revision, probes = {}, [], None, []
    old = rng.choice(nearby) if action!="add" and nearby else None
    length = rng.choice([30, 40, 45, 50, 60, 75])
    format_no = variant
    if action!="add":
        check(old, "模拟周附近没有原日程")
        length = old["end"]-old["start"]
        raw = dict(action=action, target=old["id"])
        original = f"{designation(old['date'],week,rng)} {hm(old['start'])} 的「{old['title']}」"
    else:
        kind, names = TOPICS[family]
        title = rng.choice(names)
        raw = dict(action=action, title=title, kind=kind, minutes=length, split=False)
        opening = OPENINGS[format_no].format(kind=kind,title=title)

    if action=="delete":
        return raw, DELETE[format_no].format(old=original), family, answers, commands, revision, probes

    if family=="分段学习":
        length = rng.choice([30, 40, 45, 50])
        last = dates[-1]
        raw.update(first=str(dates[0]),last=str(last),due="21:00",minutes=2*length,
                   split=True,sessions=2,maxSession=length,separate=True,period="晚上")
        ask = n<4
        if ask:
            answers["sessions"] = f"分成 2 次，总共 {2*length} 分钟，每天最多一次。"
        quantity = "" if ask else f"，总共 {2*length} 分钟，分两次"
        request = (f"{opening}，从{designation(dates[0],week,rng)}起到"
                   f"{designation(last,week,rng)} 21:00 前完成{quantity}。"
                   f"每次最多 {length} 分钟，每天最多一次，尽量晚上。")
        return raw, request, family, answers, commands, revision, probes

    busy = typ in ("linked","busy_add","busy_move")
    if busy:
        eligible = [e for e in nearby if e!=old and e["start"]>=480 and e["start"]+length<=1320]
        check(eligible, "模拟周附近没有可用的冲突目标")
        anchor = rng.choice(eligible)
        row = dict(date=anchor["date"], start=anchor["start"], end=anchor["start"]+length)
        hits = probes_for([e for e in events if e!=old],[row])
        check(len(hits)==1,"目标时段撞上多条原日程")
    else:
        # Keep both the initial and revised durations feasible.
        row = window(rng,events,dates,length+(15 if typ=="free_add" and 8<=n<14 else 0),
                     ignore=(old["id"],) if old else (),existing=old)
        row["end"] = row["start"]+length

    day = row["date"]
    at = hm(row["start"])
    when = f"{designation(day,week,rng)} {at}"
    raw.update(first=day,last=day,at=at,dateMode="hard",timeMode="hard")
    probes.append(row)
    if busy and typ!="linked":
        raw["timeMode"] = "soft"

    if typ=="linked":
        operation = "delete" if n%2==0 else "move"
        command = dict(id=anchor["id"],action=operation)
        if operation=="delete":
            reply = f"仅取消{day} {at} 的这一次「{anchor['title']}」，新活动按原时间安排。"
        else:
            slot = window(rng,events,[iso(day)],anchor["end"]-anchor["start"])
            command.update(date=day,at=hm(slot["start"]))
            reply = f"把{day} {at} 的「{anchor['title']}」改到同日 {command['at']}，保留时长。"
        commands.append(command)
        request = f"{opening}，固定在{when}开始，安排 {length} 分钟。"
        if n in range(1, 11):
            answers["conflict"] = reply
        else:
            request += reply

    elif old:
        if typ=="free_move" and n<6:
            answers["time"] = f"改到 {day} {at}，时长和地点都照旧。"
            when = f"{designation(day,week,rng)}，具体几点还没写"
        request = MOVE[format_no].format(old=original,when=when)+"，时长和地点照旧。"
        if busy:
            request += "这个时刻如果占用，当天找个空档就好。"

    else:
        ask = (typ=="busy_add" and n<12) or (typ=="free_add" and n>=14)
        revision = (f"预览看过了，把「{raw['title']}」改成 {length+15} 分钟，开始时间照旧。"
                    if typ=="free_add" and 8<=n<14 else None)
        if ask:
            answers["duration"] = f"安排 {length} 分钟，连续完成。"
        quantity = "，时长我还没写" if ask else f"，安排 {length} 分钟"
        request = f"{opening}，{when}开始{quantity}。"
        if busy:
            request += "这个点要是占着，当天换个空档，别动原日程。"
        if revision:
            raw["minutes"] += 15
            row["end"] += 15
    return raw, request, family, answers, commands, revision, probes


def make_tasks(term, seed, count, record=lambda **_: None):
    check(1<=count<=100,"--count 必须在 1–100")
    validate_calendar(term["events"])
    start, end = bounds(term)
    events = term["events"]
    occupied_weeks = max((iso(e["date"])-start).days//7+1 for e in events) if events else term["weeks"]
    roster = design(seed)
    rng = Random(seed)
    snapshot_hash = digest(term)
    tasks, seen = [], set()
    previous = None
    for i, (typ,n) in enumerate(roster[:count]):
        # Spread the full design across the semester; prefixes retain their original clock.
        week = start+timedelta(weeks=i*occupied_weeks//100)
        earliest = datetime.combine(week,time(7))
        now = max(earliest,previous+timedelta(seconds=rng.randint(180,600))) if previous else earliest
        previous = now
        variant = n%5
        for attempt in range(1,151):
            try:
                raw,request,family,answers,commands,revision,probes = candidate(term,rng,week,now,typ,n,variant)
                check(request not in seen,"请求重复")
                gold = resolve(term,raw,week,now)
                task_id = f"task-{i+1:03d}"
                if gold.get("template") and not gold["old"]:
                    gold["template"]["id"] = task_id
                old = gold["old"]
                event_base = [e for e in events if e!=old]
                if not probes and raw["action"]!="delete":
                    probes = [{k:e[k] for k in ("date","start","end")}
                              for e in generate(term,gold)[0]["rows"]]
                hits = probes_for(event_base,probes)
                conflict = typ in ("linked","busy_add","busy_move")
                check(bool(hits)==conflict,"冲突标签核对失败")
                changes = decode(term,events,commands)
                for c in changes:
                    if c["after"]:
                        c["fixed"] = ["date","start"]
                if commands:
                    rows = [dict(gold["template"],**probes[0])]
                else:
                    rows = generate(term,gold)[0]["rows"]
                score, final = assess(gold,events,rows,raw["action"],raw.get("target"),changes,changes,
                                      term["prefs"],strict=True)
                validate_calendar(final)
                check(not score["failed"], "可行方案未通过硬约束")
                dated = rows+probes+([old] if old else [])
                dated += [e for c in changes for e in (c["before"],c["after"]) if e]
                check(all(start<=iso(e["date"])<=end and
                          datetime.combine(iso(e["date"]),time(e["start"]//60,e["start"]%60))>now
                          for e in dated), "时间晚于模拟时钟或学期范围的检查失败")
                if revision:
                    generate(term,resolve(term,dict(raw,minutes=raw["minutes"]-15),week,now))
            except Problem as error:
                record(event="resample",task=i+1,attempt=attempt,reason=str(error))
                continue
            break
        else:
            raise Problem(f"任务 {i+1} 无法生成可行场景（{typ}），详见生成日志。")
        seen.add(request)
        difficulty = ("困难" if typ=="linked" else "简单" if typ=="delete" or
                      typ=="free_move" and n>=6 or typ=="free_add" and n in range(4,7) else "中等")
        tasks.append(dict(id=task_id,seed=seed,request=request,now=now.isoformat(),
                          week=str(week),snapshot_hash=snapshot_hash,
                          action=raw["action"],conflict=conflict,need_clarification=bool(answers),
                          family=family,difficulty=difficulty,template=f"{typ}:{variant}",
                          brief=dict(raw=raw,answers=answers,after_preview=revision,commands=commands),
                          gold=gold,allowed_adjustments=changes,probes=probes,conflict_targets=hits,
                          target_dates=sorted({e["date"] for e in dated}),
                          chosen_starts=sorted({e["start"] for e in (probes or dated)})))
    return tasks


def distribution(tasks):
    result = {k:dict(Counter(str(t[k]) for t in tasks))
              for k in ("action","conflict","need_clarification","family","difficulty","template","week")}
    result["linked"] = sum(bool(t["allowed_adjustments"]) for t in tasks)
    result["target_days"] = dict(Counter("周末" if iso(d).weekday()>=5 else "工作日"
                                          for t in tasks for d in t["target_dates"]))
    result["target_periods"] = dict(Counter("上午" if a<720 else "下午" if a<1080 else "晚上"
                                             for t in tasks for a in t["chosen_starts"]))
    return result
