"""先核对用户想要的时段。冲突解决方案必须经过整张课表的验证。"""
from datetime import timedelta

from .domain import Problem, check, hm, iso, minute, overlap, uid, validate_calendar
from .changes import assess, decode, linked
from .scheduler import free_windows, remaining, resolve


def slot(e):
    return f"{e['date'][5:]} {hm(e['start'])}–{hm(e['end'])}"


def requested(task):
    if task["action"]=="delete" or task.get("advice"):
        return None
    start = task["at"] if task["at"] is not None else task.get("preferredAt")
    day = task.get("preferredDate")
    if not day:
        first = iso(task["first"])
        span = (iso(task["last"])-first).days+1
        dates = (first+timedelta(days=i) for i in range(span))
        days = [str(d) for d in dates if d.isoweekday() in task["days"]]
        if len(days)==1:
            day = days[0]
    if start is None or not day:
        return None
    return dict(task["template"],date=day,start=start,end=start+task["minutes"])


def clashes(term, task):
    target = requested(task)
    if not target:
        return []
    return [e for e in remaining(term["events"],task) if overlap(e,target)]


def edit_choices(task, hits):
    """仅提供操作入口。用户明确选择前，这些操作不进入自动排程。"""
    if not hits or task["action"]!="add":
        return []
    if len(hits)>1:
        return [dict(label=label,adjustments=[dict(id=e["id"],action=action) for e in hits])
                for action,label in [("move",f"为这 {len(hits)} 项分别另找时间"),
                                     ("delete",f"仅取消这 {len(hits)} 项，安排「{task['title']}」")]]
    old = hits[0]
    return [
        dict(label=f"仅取消这次「{old['title']}」，安排「{task['title']}」",removeConflict=old["id"]),
        dict(label=f"给「{old['title']}」另找时间，保留「{task['title']}」",relocate=dict(id=old["id"]))]


def proposal(term, task, row, name, reason, changes=None):
    plan = dict(name=name,rows=[row],reason=reason)
    if changes:
        plan["adjustments"] = changes
        if len(changes)==1:
            if changes[0]["after"]:
                plan["relocation"] = changes[0]
            else:
                plan["removal"] = changes[0]["before"]
    score,final = assess(task,term["events"],[row],task["action"],
                         task["old"]["id"] if task["old"] else None,changes or [],changes or [],term["prefs"],strict=True)
    validate_calendar(final)
    check(not score["failed"],"候选时段没有满足全部硬约束。")
    plan["score"] = score
    return dict(label=name,reason=reason,task=task,plans=[plan])


def nearby(task, row, events):
    """按与原时刻的距离，分别取前后相邻的可行空档。"""
    day,start = row["date"],row["start"]
    length = row["end"]-start
    busy = [e for e in events if e["date"]==day]
    points = set()
    for a,b in free_windows(dict(task,at=None),day,busy):
        if b-a>=length:
            rest = task["rest"]
            left = max([a]+[e["end"]+rest for e in busy if e["end"]<=a])
            right = min([b]+[e["start"]-rest for e in busy if e["start"]>=b])
            if right-left>=length:
                a,b = left,right
            points.add(min(b-length,max(a,start)))
    return sorted(points,key=lambda x:(abs(x-start),x))


def another_slot(term,task,plan):
    """生成器只找到同一时段时，查找另一个全部硬约束都能满足的时段。"""
    if task["action"]!="add" or len(plan["rows"])!=1 or linked(plan):
        return None
    row = plan["rows"][0]
    length = row["end"]-row["start"]
    first = iso(task["first"])
    for n in range((iso(task["last"])-first).days+1):
        day = str(first+timedelta(days=n))
        busy = [e for e in term["events"] if e["date"]==day]
        for a,b in free_windows(task,day,busy):
            if b-a<length:
                continue
            starts = [task["at"]] if task["at"] is not None else [
                max(a,480),max(a,840),max(a,1080),a,b-length]
            for start in dict.fromkeys(starts):
                if start<a or start+length>b:
                    continue
                if day==row["date"] and abs(start-row["start"])<max(15,length):
                    continue
                candidate = dict(row,date=day,start=start,end=start+length)
                try:
                    return proposal(term,task,candidate,"换个空档",
                                    f"使用 {slot(candidate)} 的连续空档，保留时长和全部原日程。")
                except Problem:
                    continue
    return None


def alternatives(term, task, hits, week, now, relocation=None, remove_id=None):
    """只能挪动用户允许浮动的时间。原日程的调整始终单独展示，等待选择和确认。"""
    result = []
    target = requested(task)
    fixed = remaining(term["events"],task)
    if relocation or remove_id:
        check(task["action"]=="add" and len(hits)==1,"请逐项确认冲突日程，暂未修改课表。")
        check(not (relocation and remove_id),"同一条日程只能选择改期或取消其中一种。")
    if remove_id:
        old = hits[0]
        check(remove_id==old["id"],"要取消的日程与当前冲突不符，请核对日期和名称。")
        return [proposal(term,task,target,f"取消本次「{old['title']}」并新增「{task['title']}」",
                         f"为「{task['title']}」保留 {slot(target)}，只移除 {slot(old)} 的这一次「{old['title']}」，其余日程不变。",
                         changes=[dict(before=old,after=None)])]
    if task.get("preferredAt") is not None and not relocation:
        for start in nearby(task,target,fixed):
            row = dict(target,start=start,end=start+task["minutes"])
            if task["action"]=="add":
                row["id"] = uid()
            if row==task["old"]:
                continue
            try:
                result.append(proposal(term,task,row,f"改到 {slot(row)}",
                    f"保留原课表，将「{task['title']}」{'提前' if start<target['start'] else '推迟'}"
                    f" {abs(start-target['start'])} 分钟，避开冲突。"))
            except Problem:
                continue
            if len(result)==2:
                break
    if task.get("preferredDate") and not relocation:
        for i in range(1,7):
            for n in (i,-i):
                day = str(iso(target["date"])+timedelta(days=n))
                if task["first"]<=day<=task["last"]:
                    row = dict(target,date=day)
                    try:
                        result.append(proposal(term,task,row,f"另一天 {slot(row)}",
                            f"保留 {hm(row['start'])} 的开始时间，换到没有冲突的日期。"))
                    except Problem:
                        continue
                    break
            if result and result[-1]["label"].startswith("另一天"):
                break
    if len(hits)!=1 or task["action"]!="add" or len(result)>=3:
        return result
    old = hits[0]
    if relocation:
        check(isinstance(relocation,dict) and relocation.get("id")==old["id"],"请明确需要移动的冲突日程。")
        day = str(iso(relocation.get("date") or old["date"]))
    else:
        # 既有课程只有在用户选择改期后才寻找候选时间。
        if old["kind"]=="课程" or old["end"]<=task["clock"] and old["date"]==task["today"]:
            return result
        day = old["date"]
    exact = relocation and relocation.get("at")
    if exact:
        starts = [minute(exact)]
    else:
        moving = resolve(term,dict(action="move",target=old["id"],first=day,last=day,flexibleTime=True),week,now)
        if old["kind"]=="课程":
            moving.update(early=term["prefs"]["early"],late=term["prefs"]["late"])
        starts = nearby(moving,dict(old,date=day),remaining(fixed,moving)+[target])
    for start in starts:
        try:
            change, = decode(term,fixed,[dict(id=old["id"],action="move",date=day,at=hm(start))])
            change["fixed"] = ["date","start"] if exact else ["date"]
            label = f"将「{old['title']}」移到 {slot(change['after'])}"
            result.append(proposal(term,task,target,label,
                f"保留「{task['title']}」的 {hm(target['start'])} 开始时间，原日程从 {slot(old)} 整体移开，时长不变。",[change]))
        except Problem:
            if exact:
                raise
            continue
        if len(result)>=3:
            break
    return result


def batch(term,task,hits,commands,week,now):
    """先预留固定去向，再从剩余空档中为其余原项选择时间。只返回完整的操作集。"""
    originals = {e["id"]:e for e in hits}
    check(task["action"]=="add" and isinstance(commands,list) and len(commands)==len(hits)
          and all(isinstance(c,dict) and isinstance(c.get("id"),str)
                  and c.get("action") in ("move","delete") for c in commands)
          and {c["id"] for c in commands}==set(originals),
          "请为每项冲突分别指定取消或改期，不能重复或遗漏。")
    target = requested(task)
    busy = [e for e in term["events"] if e["id"] not in originals]+[target]
    if task.get("reserve"):
        busy.append(task["reserve"])
    ordered = sorted(commands,key=lambda c:(c["action"]=="move" and not c.get("at"),
                    originals[c["id"]]["start"]-originals[c["id"]]["end"]))
    paths = [[]]
    for cmd in ordered:
        old = originals[cmd["id"]]
        flexible = cmd["action"]=="move" and not cmd.get("at")
        if flexible:
            day = str(iso(cmd.get("date") or old["date"]))
            moving = resolve(term,dict(action="move",target=old["id"],first=day,last=day,
                                       flexibleTime=True),week,now)
            moving.update(early=term["prefs"]["early"],late=term["prefs"]["late"])
        candidates = []
        for path in paths:
            occupied = busy+[item["after"] for item in path if item["after"]]
            options = [cmd]
            if flexible:
                options = [dict(cmd,date=day,at=hm(start))
                           for start in nearby(moving,dict(old,date=day),occupied)]
            for option in options[:16]:
                change, = decode(term,[old],[option])
                if change["after"]:
                    change["fixed"] = ["date"] if flexible else ["date","start"]
                if change["after"] and any(overlap(change["after"],e) for e in occupied):
                    continue
                candidates.append(path+[change])
        paths = candidates[:16]
        check(paths,"无法同时放下这些日程，请为其中一项指定其他可用时间。")
    results = []
    count = sum(c["action"]=="delete" for c in commands)
    for path in paths:
        edits = sorted(path,key=lambda c:c["before"]["start"])
        name = f"取消 {count} 项 · 改期 {len(edits)-count} 项"
        if len(paths)>1:
            name += f" · 方案 {len(results)+1}"
        reason = f"保留「{task['title']}」的 {slot(target)}，只调整本次冲突的日程。"
        moves = [f"「{c['before']['title']}」改至 {slot(c['after'])}" for c in edits if c["after"]]
        if moves:
            reason += "，".join(moves)+"，时长不变。"
        try:
            results.append(proposal(term,task,target,name,reason,edits))
        except Problem:
            continue
        if len(results)>=3:
            break
    check(results,"这些改动无法同时满足课表与作息要求，请调整改期时间。")
    return results
