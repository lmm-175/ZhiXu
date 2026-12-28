"""同一份原始快照、三组独立的变更清单、同一个评分入口。"""
from .domain import Problem, check, minute, overlap, validate_calendar, validate_event
from .scheduler import evaluate, load_day, remaining


def linked(plan):
    """兼容单项预览及原实验记录。每个变更保留完整原项，删除时 after 为空。"""
    if "adjustments" in plan:
        return plan["adjustments"]
    if plan.get("removal"):
        return [dict(before=plan["removal"],after=None)]
    if plan.get("relocation"):
        return [plan["relocation"]]
    return []


def decode(term,events,commands):
    check(isinstance(commands,list) and len(commands)<=len(events),"联动操作列表无效。")
    originals = {e["id"]:e for e in events}
    result = []
    for cmd in commands:
        check(isinstance(cmd,dict) and isinstance(cmd.get("id"),str),"请指定联动日程。")
        old = originals.pop(cmd["id"],None)
        check(old,"联动目标不存在或被重复指定。")
        action = cmd.get("action")
        check(action in ("move","delete"),"联动操作只能是改期或删除。")
        after = None
        if action=="move":
            start = minute(cmd.get("at"))
            after = validate_event(term,dict(old,date=cmd.get("date") or old["date"],
                                   start=start,end=start+old["end"]-old["start"]),old["id"])
        result.append(dict(before=old,after=after))
    return result


def apply_changes(events, rows, changes):
    if not changes:
        return events
    by_id = {e["id"]:e for e in events}
    moved = []
    for change in changes:
        before,after = change["before"],change["after"]
        check(by_id.pop(before["id"],None)==before,"联动日程已改变或被重复指定。")
        check(any(overlap(before,row) for row in rows),"联动目标没有与新增日程冲突。")
        if after:
            check(after==dict(before,date=after["date"],start=after["start"],end=after["end"])
                  and after["end"]-after["start"]==before["end"]-before["start"],
                  "改期必须保留原日程的内容与时长。")
            moved.append(after)
    return list(by_id.values())+moved


def validate_moves(task,events,rows,changes,prefs):
    """同时移出旧项再核验最终状态，允许多个原项一起腾出时间。"""
    if not changes:
        return
    check(task["action"]=="add","只有新增活动可以联动调整其他日程。")
    final = validate_calendar(events+rows)
    for item in changes:
        new = item["after"]
        if not new:
            continue
        day,start = new["date"],new["start"]
        check(day>task["today"] or day==task["today"] and start>=task["clock"],"不能将日程移到过去。")
        check(not task.get("reserve") or not overlap(new,task["reserve"]),"改期会占用预留时间。")
        if new["kind"]=="学习安排":
            check(prefs["early"]<=start and new["end"]<=prefs["late"],"改期超出了学习作息范围。")
            check(load_day([e for e in final if e["date"]==day],True)<=prefs["limit"],"改期超出当天学习上限。")


def matches(changes,expected):
    """只比较用户确定的目标与要求，自动推荐的空档允许有其他可行解。"""
    actual = {c["before"]["id"]:c["after"] for c in changes}
    if actual.keys()!={c["before"]["id"] for c in expected}:
        return False
    for item in expected:
        row = actual[item["before"]["id"]]
        if bool(row)!=bool(item["after"]):
            return False
        if row and any(row[k]!=item["after"][k] for k in item.get("fixed",[])):
            return False
    return True


def assess(task,events,rows,action,target,changes,expected,prefs,*,strict=False):
    """对照组只使用自己提交的操作。遗漏、错误目标和额外改动均不能得到满分。"""
    valid = True
    try:
        adjusted = apply_changes(events,rows,changes)
        validate_moves(task,adjusted,rows,changes,prefs)
    except Problem:
        if strict:
            raise
        valid = False
        adjusted = events
    score = evaluate(task,adjusted,rows,action)
    checks = score["checks"]
    if task["old"] and target!=task["old"]["id"]:
        checks["操作正确"] = False
        if task["action"]=="delete":
            checks["移除指定日程"] = False
    if changes or expected:
        checks["联动操作与目标"] = valid and matches(changes,expected)
        if not valid and "无冲突" in checks:
            checks["无冲突"] = False
    score.update(failed=[k for k,v in checks.items() if not v],
                 hard=round(100*sum(checks.values())/len(checks),1))
    return score,remaining(adjusted,task)+rows
