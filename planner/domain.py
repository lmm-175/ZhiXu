"""学期、日程和时间段的统一约束，所有写入路径均执行同一套校验。"""
from datetime import date, timedelta
import re
import uuid

KINDS = ("课程", "集体活动", "学习安排", "个人生活")
SLOTS = [[480, 580], [600, 700], [720, 810], [840, 940],
         [960, 1060], [1080, 1170], [1180, 1280]]
DEFAULT_PREFS = dict(early=480, late=1320, limit=240, period="不限", rest=10)
PERIODS = {"不限": (0, 1440), "上午": (0, 720), "下午": (720, 1080), "晚上": (1080, 1440)}


class Problem(ValueError):
    pass


def check(ok, text):
    if not ok:
        raise Problem(text)


def number(x, a, b, label="数值"):
    check(type(x) is int and a <= x <= b, f"{label}应为 {a} 到 {b} 之间的整数")
    return x


def clean(x, label="名称", size=36, required=True):
    check(isinstance(x, str), f"{label}格式错误")
    x = x.strip()
    if required:
        check(x, f"请填写{label}")
    check(len(x) <= size and not any(ord(c) < 32 for c in x), f"{label}应在 {size} 字以内且不能换行")
    return x


def iso(x):
    try:
        value = date.fromisoformat(x)
        check(x == str(value), "日期请使用 YYYY-MM-DD")
        return value
    except (TypeError, ValueError):
        raise Problem("日期请使用 YYYY-MM-DD，例如 2026-09-07") from None


def hm(n):
    return f"{n//60:02d}:{n%60:02d}"


def minute(s):
    m = re.fullmatch(r"([0-9]|[01][0-9]|2[0-3]):([0-5][0-9])(?::00)?", str(s).strip())
    check(m, "时间请使用 24 小时制，例如 08:00")
    return int(m[1])*60 + int(m[2])


def monday(d):
    return d - timedelta(days=d.weekday())


def uid():
    return uuid.uuid4().hex[:16]


def bounds(term):
    start = iso(term["start"])
    return start, start + timedelta(weeks=term["weeks"]) - timedelta(days=1)


def new_term(year, half, start, weeks):
    number(year, 1990, 2180, "学年")
    number(half, 1, 2, "学期")
    number(weeks, 1, 32, "周数")
    d = iso(start)
    check(d.weekday() == 0, "开学日期请选择第一周的周一")
    check(year <= d.year <= year+1, "开学日期应在所选学年内")
    return dict(id=f"{year}-{half}", year=year, half=half, start=start, weeks=weeks,
                name=f"{year}-{year+1}学年第{'一二'[half-1]}学期",
                slots=[s.copy() for s in SLOTS], prefs=DEFAULT_PREFS.copy(), events=[], history=[])


def validate_prefs(p):
    check(isinstance(p, dict) and p.get("period") in PERIODS, "请选择偏好时段")
    lo = number(p.get("early"), 0, 1439, "最早开始时间")
    hi = number(p.get("late"), 0, 1439, "最晚结束时间")
    check(lo < hi, "最晚结束时间必须晚于开始时间")
    return dict(early=lo, late=hi, period=p["period"],
                **({"wellbeing":True} if p.get("wellbeing") is True else {}),
                limit=number(p.get("limit"), 15, 1440, "每天学习上限"),
                rest=number(p.get("rest"), 0, 180, "休息间隔"))


def validate_slots(slots):
    check(isinstance(slots, list) and 1 <= len(slots) <= 16, "每天应有 1 至 16 个时间段")
    last = 0
    for row in slots:
        check(isinstance(row, list) and len(row) == 2, "时段格式错误")
        a, b = [number(n, 0, 1439, "时刻") for n in row]
        check(last <= a < b, "请按先后顺序填写时间段，时间段不能重叠")
        last = b
    return slots


def validate_event(term, e, key=None):
    check(isinstance(e, dict), "日程格式错误")
    day = iso(e.get("date"))
    a, b = bounds(term)
    check(a <= day <= b, f"{day} 不在该学期内（{a} 至 {b}）")
    start = number(e.get("start"), 0, 1439, "开始时间")
    end = number(e.get("end"), 0, 1439, "结束时间")
    check(start < end, "结束时间必须晚于开始时间，请将跨天活动分开录入")
    check(e.get("kind") in KINDS, "类别应为课程、集体活动、学习安排或个人生活")
    title = clean(e.get("title"), "日程名称")
    place = clean(e.get("place", ""), "地点", 50, False)
    event = dict(id=key or uid(), title=title, kind=e["kind"], date=str(day),
                 start=start, end=end, place=place)
    if e.get("focus") and e["kind"]=="学习安排":
        event["focus"] = clean(e["focus"],"学习重点",24)
    return event


def overlap(x, y):
    return x["date"] == y["date"] and x["start"] < y["end"] and y["start"] < x["end"]


def validate_calendar(events):
    check(len(events) <= 3000, "每学期最多保存 3000 条日程")
    ordered = sorted(events, key=lambda x: (x["date"], x["start"]))
    for x, y in zip(ordered, ordered[1:]):
        if overlap(x, y):
            raise Problem(f"{x['date']} {hm(y['start'])} 的「{y['title']}」与「{x['title']}」冲突，请调整时间")
    return ordered


def seed(today=None):
    """只在首次建库时生成可编辑的示例学期。"""
    today = today or date.today()
    half = 2 if 2 <= today.month <= 7 else 1
    year = today.year - (today.month < 8)
    t = new_term(year, half, str(monday(date(today.year if half == 2 else year,
                                             2 if half == 2 else 8, 1))), 28)
    # 以常规开学月为基准，寒暑假也让当前周落在示例学期内。
    first = monday(date(year + (half == 2), 9 if half == 1 else 3, 1))
    first = min(first, monday(today))
    t["start"] = str(first)
    t["weeks"] = max(20, (today-first).days//7+1)
    t["sample"] = True
    rows = [
        (0,0,"高等数学","博学楼 A301",0), (0,1,"大学英语","明德楼 205",0),
        (0,3,"数据结构","信息楼 302",0), (0,5,"校园跑","东操场",3),
        (1,1,"计算机网络","信息楼 401",0), (1,2,"班级例会","明德楼 102",1),
        (1,4,"高数习题练习","图书馆",2), (1,6,"英语听力","自习室",2),
        (2,0,"线性代数","博学楼 B201",0), (2,3,"大学物理","理科楼 301",0),
        (2,4,"小组讨论","研讨室 03",1), (2,6,"整理课堂笔记","图书馆",2),
        (3,1,"数据结构","信息楼 302",0), (3,3,"程序设计实验","机房 202",0),
        (3,5,"羽毛球","体育馆",3), (4,0,"大学英语","明德楼 205",0),
        (4,1,"高等数学","博学楼 A301",0), (4,4,"社团活动","学生活动中心",1),
        (5,1,"本周复盘","图书馆",2), (5,3,"校外摄影","滨河公园",3),
        (6,4,"下周预习","自习室",2)]
    for w in range(t["weeks"]):
        for day, slot, name, room, kind in rows:
            a,b = SLOTS[slot]
            t["events"].append(dict(id=uid(), date=str(first+timedelta(days=7*w+day)), title=name,
                                    start=a, end=b, place=room, kind=KINDS[kind]))
    return t
