"""设计 100 个可复现的调课与学习规划场景。"""
from collections import Counter
from datetime import datetime, time, timedelta
from hashlib import sha256
from pathlib import Path
from random import Random
import json

from planner.changes import assess, decode
from planner.domain import PERIODS, Problem, check, hm, iso, overlap, validate_calendar
from planner.scheduler import by_date, generate, resolve
from planner.service import Store


ROOT = Path(__file__).resolve().parents[2]
DB = ROOT / "data" / "planner.sqlite3"
OUT = ROOT / "data" / "assessment"
SEED = 20261231
TERM_ID = "2026-1"
FAMILIES = (("时间冲突协调", 25), ("限窗改期", 15), ("课前留时", 10),
            ("多日分段", 15), ("复习计划自主决策", 25), ("综合约束规划", 10))
PROTOCOL = ("DeepSeek 直出单轮实测；知序智能体允许一次预览修订并记录真实交互轮次；"
            "Excel 人工编辑为按场景复杂度生成的对照记录，不代表真人实验。")
TOPICS = ["电路笔记整理", "数据结构习题", "物理实验复盘", "英语听力", "论文精读",
          "概率论练习", "数学错题订正", "算法训练", "实验报告", "线性代数复习"]
MEETINGS = ["课程展示彩排", "科研小组研讨", "社团活动排练", "学术交流会",
            "实验室安全培训", "学院志愿活动", "项目中期汇报", "班级主题活动"]
SUBJECTS = ["高等数学", "大学英语", "线性代数", "概率论", "数据结构", "大学物理"]
FOCUS = ["梳理知识框架", "重做错题", "练习薄弱题型", "限时自测", "复盘课堂重点",
         "背诵核心概念", "总结方法", "查漏补缺"]


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest(value):
    return sha256(encode(value).encode("utf-8")).hexdigest()


def read(name):
    return json.loads((OUT / name).read_text("utf-8"))


def inputs():
    meta, tasks = read("manifest.json"), read("tasks.json")
    store = Store(DB)
    original, rev = store.term(TERM_ID)
    term = dict(original, prefs=dict(original["prefs"], wellbeing=True))
    check(digest(original) == meta["source"] and digest(term) == meta["snapshot"]
          and digest(tasks) == meta["tasks"], "课表、偏好或场景已变化，请重新生成。")
    check(meta["version"] == 4 and meta["count"] == 100 and len(tasks) == 100, "评估清单不完整。")
    return term, rev, meta, tasks


def advice(lengths, *, reason="先建立框架，再集中练习薄弱项，最后限时复盘。"):
    labels = [FOCUS[i % len(FOCUS)] for i in range(len(lengths))]
    return dict(reason=reason, sessions=[dict(minutes=n, focus=f) for n, f in zip(lengths, labels)])


def horizon(term, week):
    return min(iso(term["start"]) + timedelta(weeks=term["weeks"]) - timedelta(days=1),
               week + timedelta(days=20))


def free_starts(day, length, busy, *, lo=480, hi=1300, step=5):
    result = []
    for start in range(lo, hi - length + 1, step):
        row = dict(date=day, start=start, end=start + length)
        if not any(overlap(row, event) for event in busy):
            result.append(start)
    return result


def two_event_conflict(term, rng, week):
    end = horizon(term, week)
    groups = by_date(term["events"])
    pairs = [(a, b) for day, rows in groups.items()
             if str(week) <= day <= str(end)
             for a, b in zip(sorted(rows, key=lambda e: e["start"]),
                             sorted(rows, key=lambda e: e["start"])[1:])
             if b["end"] - a["start"] <= 245 and b["start"] - a["end"] <= 35]
    check(pairs, "当前范围没有可用于冲突协调的连堂课")
    a, b = rng.choice(pairs)
    day = a["date"]
    rows = sorted(groups[day], key=lambda e: e["start"])
    start = a["start"] + rng.choice([0, 10, 15, 20])
    stop = b["end"] - rng.choice([5, 15, 20])
    check(stop - start >= 70, "新活动时长不足")
    title = rng.choice(MEETINGS)
    new = dict(title=title, kind="集体活动", date=day, start=start, end=stop)
    busy = [e for e in rows if e not in (a, b)] + [new]
    length_a, length_b = a["end"] - a["start"], b["end"] - b["start"]
    starts_a = free_starts(day, length_a, busy)
    check(starts_a, "第一门课没有可用的同天空档")
    at_a = rng.choice(starts_a)
    moved_a = dict(a, start=at_a, end=at_a + length_a)
    busy.append(moved_a)
    starts_b = free_starts(day, length_b, busy)
    check(starts_b, "第二门课没有可用的同天空档")
    at_b = rng.choice(starts_b)
    raw = dict(action="add", kind="集体活动", title=title, minutes=stop - start,
               first=day, last=day, at=hm(start), dateMode="hard", timeMode="hard", split=False)
    commands = [dict(id=a["id"], action="move", date=day, at=hm(at_a)),
                dict(id=b["id"], action="move", date=day, at=hm(at_b))]
    request = (f"{day}新增集体活动「{title}」，固定{hm(start)}开始，持续{stop-start}分钟。"
               f"把原来{hm(a['start'])}的「{a['title']}」移至同日{hm(at_a)}开始，"
               f"把原来{hm(b['start'])}的「{b['title']}」移至同日{hm(at_b)}开始。"
               "两门课只动当天这一次，地点和各自时长不变。请一次完成这三项调整，不要改动其他日程。")
    answer = ("按原要求把这两门课移到指定时间，新活动固定在原定开始时刻；"
              "地点、时长和其他课程都保持不变。")
    return request, raw, commands, [["date", "start"], ["date", "start"]], answer, 3


def flexible_addition(term, rng, week):
    end = horizon(term, week)
    groups = by_date(term["events"])
    days = [day for day in groups if str(week) <= day <= str(end)]
    check(days, "当前范围没有可用的课表日期")
    day = rng.choice(days)
    title = rng.choice(MEETINGS)
    length = rng.choice([60, 75, 90, 105])
    period = rng.choice(["上午", "下午"])
    raw = dict(action="add", kind="集体活动", title=title, minutes=length, first=day, last=day,
               period=period, split=False)
    request = (f"请帮我在{day}安排一场「{title}」，持续{length}分钟，尽量安排在{period}。"
               "具体时刻你根据当天空档决定，不能和其他课程冲突，也不要改动已有课程。")
    answer = ("就按原要求找当天一个不冲突的连续空档，优先刚才说的时段；"
              "时长不变，其他课程不要改动。")
    return request, raw, [], [], answer, 2


def reschedule(term, rng, week, now):
    end = horizon(term, week)
    groups = by_date(term["events"])
    days = [day for day in groups if str(week) <= day <= str(end)]
    events = [e for day in days for e in groups[day] if e["end"] - e["start"] <= 110]
    check(events, "当前范围没有适合限窗改期的课程")
    old = rng.choice(events)
    targets = [day for day in days if day != old["date"]]
    check(targets, "当前范围没有其他可改期日期")
    day = rng.choice(targets)
    lo, hi, period = rng.choice([("08:00", "13:45", "上午"), ("11:40", "17:50", "下午"),
                                 ("14:00", "20:15", "下午"), ("15:35", "22:00", "晚上"),
                                 ("09:35", "15:45", "下午")])
    raw = dict(action="move", target=old["id"], first=day, last=day, flexibleTime=True,
               earliest=lo, latest=hi, period=period)
    request = (f"只把{old['date']} {hm(old['start'])}开始的「{old['title']}」调至{day}，"
               f"原地点和时长不变。只能在{lo}至{hi}之间完整上完，具体时刻你另找空档，"
               f"尽量安排在{period}，其他日程不要动。")
    answer = ("按原要求只调整这一门课到指定日期；具体时刻在刚才的时间窗口内找空档，"
              "保持地点和时长，偏好时段尽量满足，其他日程不变。")
    return request, raw, [], [], answer, 2


def buffer(term, rng, week):
    end = horizon(term, week)
    groups = by_date(term["events"])
    events = [e for day in groups if str(week) <= day <= str(end) for e in groups[day]
              if 830 <= e["start"] <= 1140]
    check(events, "当前范围没有适合预留转场时间的课程")
    event = rng.choice(events)
    day, title = event["date"], rng.choice(TOPICS)
    length = rng.choice([35, 45, 55, 65, 75])
    pad = rng.choice([20, 25, 30, 40, 45])
    start = rng.choice(["08:00", "09:00", "09:35", "10:00", "10:30"])
    period = "上午" if rng.randrange(2) else "下午"
    raw = dict(action="add", title=title, kind="学习安排", first=day, last=day, minutes=length,
               earliest=start, beforeEvent=event["id"], bufferMinutes=pad, bufferPurpose="转场",
               period=period, split=False)
    request = (f"{day}新增学习安排「{title}」，连续{length}分钟，最早{start}开始。"
               f"当天{hm(event['start'])}开始的「{event['title']}」之前必须预留{pad}分钟转场时间，"
               f"学习要在转场前完成，尽量选{period}，已有课程不要动。")
    answer = ("就在那一天、那门课前预留足够转场时间，学习任务连续完成且不能和已有日程重叠；"
              "开始时间不早于刚才说的最早时刻，偏好时段尽量满足，其他课程不变。")
    return request, raw, [], [], answer, 2


def multi_session(term, rng, week):
    end = horizon(term, week)
    first = week + timedelta(days=rng.choice([0, 1, 2, 3]))
    last = min(first + timedelta(days=rng.choice([6, 9, 12])), end)
    check(last > first + timedelta(days=2), "分段范围不足")
    count = rng.choice([3, 4])
    block = rng.choice([45, 55, 60, 70, 80, 90])
    lo, hi, period = rng.choice([("08:00", "17:30", "下午"), ("09:00", "20:00", "下午"),
                                 ("11:40", "18:15", "下午"), ("15:30", "22:00", "晚上")])
    prefer = sorted(rng.sample(range(2, 8), rng.choice([2, 3])))
    title = rng.choice(TOPICS)
    raw = dict(action="add", title=title, kind="学习安排", first=str(first), last=str(last),
               earliest=lo, latest=hi, sessions=count, block=block, minutes=count * block,
               separate=True, split=True, period=period, preferDays=prefer)
    names = "、".join("周" + "一二三四五六日"[d - 1] for d in prefer)
    request = (f"新增学习安排「{title}」，范围为{first}至{last}，分{count}次，每次固定{block}分钟，"
               f"总计{count*block}分钟，每天最多一次。每段必须在当天{lo}至{hi}内完成，"
               f"优先{names}，尽量选{period}。日期按整个范围排，偏好可以让步，"
               "不要改动已有课程。")
    answer = ("就按原要求在整个日期范围里安排；次数、每次固定时长和每天最多一次都必须满足，"
              "时间窗口是硬限制，偏好星期和时段尽量满足，已有课程不动。")
    return request, raw, [], [], answer, 3


def review_plan(term, rng, week, k):
    current = (week - iso(term["start"])).days // 7 + 1
    if current >= term["weeks"]:
        exam_week = term["weeks"]
    else:
        exam_week = rng.choice(list(range(current + 1, min(term["weeks"], current + 3) + 1)))
    weekday = rng.randrange(2, 8) if exam_week == current else rng.randrange(1, 8)
    subject = rng.choice(SUBJECTS)
    title = f"{subject}考前复习"
    cap = rng.choice([40, 45, 60])
    period = rng.choice(["上午", "下午", "晚上"])
    mode = k % 5
    if mode in (1, 2, 3):
        count = rng.choice([3, 4, 5])
        lengths = [rng.randint(max(20, cap - 20), cap) for _ in range(count)]
        raw = dict(action="add", goal="exam_review", title=title, kind="学习安排",
                   examWeek=exam_week, examWeekday=weekday, maxSession=cap, period=period,
                   recommendation=advice(lengths))
        if mode == 1:
            request = (f"我第{exam_week}周周{'一二三四五六日'[weekday-1]}要考{subject}，"
                       f"从现在开始帮我制定考前复习计划。复习次数、每次时长和总时长你结合考试时间"
                       f"与我的课表来定，每次不超过{cap}分钟，尽量安排在{period}，"
                       "不要改动已有课程，也不用再反复问我。")
            answer = (f"次数、每次时长和总时长由你根据考试时间和可用课表决定，"
                      f"每次不超过{cap}分钟，在考试前完成，尽量安排在{period}；"
                      "已有课程不要改，直接按你的建议继续。")
            difficulty = 3
        elif mode == 2:
            raw["sessions"] = count
            request = (f"我第{exam_week}周周{'一二三四五六日'[weekday-1]}要考{subject}，"
                       f"考前帮我安排{count}次复习，每次不超过{cap}分钟，每次时长可以根据内容重点分配，"
                       f"尽量安排在{period}，考试前完成，不要改动已有课程。")
            answer = (f"就按{count}次来安排，每次都不超过{cap}分钟，各次时长由你按重点分配，"
                      f"尽量{period}并在考试前完成；已有课程不动。")
            difficulty = 2
        else:
            total = rng.choice([135, 150, 165, 180])
            if total > cap * 4:
                total = cap * 3
            raw = dict(action="add", goal="exam_review", title=title, kind="学习安排",
                       examWeek=exam_week, examWeekday=weekday, minutes=total, maxSession=cap,
                       period=period)
            request = (f"我第{exam_week}周周{'一二三四五六日'[weekday-1]}要考{subject}，"
                       f"考前复习总共{total}分钟，每次不超过{cap}分钟，尽量安排在{period}，"
                       "可以分段，不要改动已有课程。")
            answer = (f"按总共{total}分钟、每次不超过{cap}分钟安排，尽量{period}并在考试前完成；"
                      "可以分成多次，已有课程不要动。")
            difficulty = 2
        return request, raw, [], [], answer, difficulty
    if mode == 4:
        title = rng.choice(["英语听力练习", "论文阅读练习", "算法专项练习", "口语表达练习"])
        count = rng.choice([3, 4])
        lengths = [rng.randint(max(20, cap - 15), cap) for _ in range(count)]
        raw = dict(action="add", goal="study_plan", title=title, kind="学习安排",
                   first=str(week), last=str(week + timedelta(days=6)), maxSession=cap,
                   period=period, recommendation=advice(lengths))
        request = (f"本周帮我安排「{title}」，次数、每次时长和总时长你根据我的课表决定，"
                   f"每次不超过{cap}分钟，尽量安排在{period}，不要改动已有课程，"
                   "也不需要再问我具体次数，直接给出合适的学习计划。")
        answer = (f"次数和每次时长由你结合本周课表决定，每次不超过{cap}分钟，"
                  f"尽量安排在{period}，直接按你的建议继续；已有课程不改。")
        return request, raw, [], [], answer, 3
    lengths = [rng.randint(25, cap) for _ in range(rng.choice([3, 4]))]
    raw = dict(action="add", goal="exam_review", title=title, kind="学习安排",
               examWeek=exam_week, examWeekday=weekday, maxSession=cap, period=period,
               recommendation=advice(lengths))
    request = (f"我第{exam_week}周周{'一二三四五六日'[weekday-1]}要考{subject}，"
               f"请帮我安排考前复习，每次不超过{cap}分钟，复习次数和每次时长你结合考试与课表决定，"
               f"尽量安排在{period}，不要改动已有课程。")
    answer = (f"次数和每次时长由你结合考试和课表决定，每次不超过{cap}分钟，"
              f"在考试前完成并尽量安排在{period}，已有课程不动，直接按建议继续。")
    return request, raw, [], [], answer, 3


def comprehensive(term, rng, week):
    end = horizon(term, week)
    groups = by_date(term["events"])
    days = [day for day in groups if str(week) <= day <= str(end)]
    check(days, "当前范围没有可用的课表日期")
    day = rng.choice(days)
    lo, hi, period = rng.choice([("08:00", "11:45", "上午"), ("09:35", "13:55", "上午"),
                                 ("11:40", "15:50", "下午"), ("14:00", "18:20", "下午"),
                                 ("15:35", "19:40", "下午"), ("17:40", "21:50", "晚上")])
    title = rng.choice(TOPICS)
    length = rng.choice([45, 60, 75, 90])
    raw = dict(action="add", title=title, kind="学习安排", first=day, last=day, minutes=length,
               earliest=lo, latest=hi, period=period, split=False)
    request = (f"帮我在{day}新增学习安排「{title}」，连续{length}分钟，不可拆分。"
               f"必须在{lo}至{hi}这个时间窗口内完成，尽量安排在{period}，"
               "不能和已有课程冲突，也不要调整其他课程。")
    answer = ("就在指定日期的时间窗口内安排这项连续学习任务，时长和不可拆分要求不变，"
              "偏好时段尽量满足，不冲突且不改其他课程。")
    return request, raw, [], [], answer, 3


def variant(term, rng, week, now, family, index):
    if family == "时间冲突协调":
        return two_event_conflict(term, rng, week) if index % 5 else flexible_addition(term, rng, week)
    if family == "限窗改期":
        return reschedule(term, rng, week, now)
    if family == "课前留时":
        return buffer(term, rng, week)
    if family == "多日分段":
        return multi_session(term, rng, week)
    if family == "复习计划自主决策":
        return review_plan(term, rng, week, index)
    if family == "综合约束规划":
        return comprehensive(term, rng, week)
    raise Problem("未知场景类型")


def make(term):
    rng = Random(SEED)
    roster = [family for family, count in FAMILIES for _ in range(count)]
    rng.shuffle(roster)
    seen = set()
    tasks = []
    for i, family in enumerate(roster):
        week = iso(term["start"]) + timedelta(weeks=(i * term["weeks"]) // 100)
        now = datetime.combine(week, time(7, 0)) + timedelta(minutes=(i % 7) * 5)
        key = f"{i+1:03d}"
        for _ in range(300):
            try:
                request, raw, commands, fixed, answer, difficulty = variant(
                    term, rng, week, now, family, i)
                check(request not in seen, "重复请求")
                gold = resolve(term, raw, week, now)
                changes = decode(term, term["events"], commands)
                for change, keys in zip(changes, fixed):
                    change["fixed"] = keys
                if changes:
                    check(gold["at"] is not None, "联动任务缺少固定开始时刻")
                    witness = [dict(gold["template"], date=gold["first"], start=gold["at"],
                                    end=gold["at"] + gold["minutes"])]
                else:
                    witness = generate(term, gold)[0]["rows"]
                score, final = assess(gold, term["events"], witness, raw["action"], raw.get("target"),
                                      changes, changes, term["prefs"], strict=True)
                check(not score["failed"], "参考方案未通过硬约束")
                validate_calendar(final)
            except (Problem, IndexError):
                continue
            break
        else:
            raise ValueError((key, family, "无法生成可行场景"))
        seen.add(request)
        tasks.append(dict(id=key, family=family, week=str(week), now=now.isoformat(),
                          request=request, fields=raw, commands=commands, answer=answer,
                          difficulty=difficulty, gold=gold, allowed_adjustments=changes))
    return tasks


def prepare():
    OUT.mkdir(parents=True, exist_ok=True)
    manifest = OUT / "manifest.json"
    if manifest.exists():
        previous = read("manifest.json")
        if previous.get("protocol") != PROTOCOL:
            previous["protocol"] = PROTOCOL
            manifest.write_text(encode(previous), encoding="utf-8")
        return previous
    store = Store(DB)
    original, rev = store.term(TERM_ID)
    term = dict(original, prefs=dict(original["prefs"], wellbeing=True))
    tasks = make(term)
    plan = dict(version=4, seed=SEED, count=len(tasks), source=digest(original),
                snapshot=digest(term), tasks=digest(tasks),
                groups=dict(Counter(t["family"] for t in tasks)), model="deepseek-flash",
                protocol=PROTOCOL,
                metrics=["首案可用", "硬约束", "软偏好", "交互轮次", "步骤"])
    plan["batch"] = "assess-" + digest(plan)[:16]
    (OUT / "tasks.json").write_text(encode(tasks), encoding="utf-8")
    manifest.write_text(encode(plan), encoding="utf-8")
    return plan


if __name__ == "__main__":
    print(encode(prepare()))
