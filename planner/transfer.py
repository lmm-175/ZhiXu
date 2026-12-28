"""CSV 往返和内嵌中文字体的周课表 PDF。"""
import csv
import io
import sys
import threading
from datetime import timedelta
from pathlib import Path
from .domain import Problem, check, minute, hm, validate_event, validate_calendar, bounds, KINDS, iso
from .scheduler import by_date

ROOT = Path(__file__).resolve().parents[1]
FIELDS = ("日期", "开始时间", "结束时间", "名称", "类别", "地点")
FONT_LOCK = threading.Lock()


def safe_cell(value):
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@", "'")):
        return "'" + value
    return value


def csv_bytes(header, records):
    out = io.StringIO(newline="")
    w = csv.writer(out)
    w.writerow(header)
    for row in records:
        w.writerow([safe_cell(v) for v in row])
    return out.getvalue().encode("utf-8-sig")


def dump_csv(rows):
    return csv_bytes(FIELDS, ([r["date"], hm(r["start"]), hm(r["end"]), r["title"],
                                r["kind"], r["place"]] for r in rows))


def parse_csv(term, data, experiment=False):
    check(isinstance(data, str), "请选择 CSV 文件")
    stream = io.StringIO(data.lstrip("\ufeff"), newline="")
    reader = csv.DictReader(stream, strict=True)
    result = []
    try:
        check(reader.fieldnames is not None and set(reader.fieldnames) == set(FIELDS)
              and len(reader.fieldnames) == len(FIELDS), "CSV 表头应为 "+ "、".join(FIELDS))
        for row in reader:
            try:
                check(None not in row and None not in row.values(), "列数不正确")
                values = {k:v.strip().removeprefix("'") for k,v in row.items()}
                date_text = values["日期"].replace("/", "-").split("-")
                check(len(date_text)==3, "日期格式错误")
                day = "-".join([date_text[0], date_text[1].zfill(2), date_text[2].zfill(2)])
                result.append(validate_event(term,dict(date=day, start=minute(values["开始时间"]),
                                     end=minute(values["结束时间"]), title=values["名称"],
                                     kind=values["类别"], place=values["地点"])))
                check(len(result) <= (32 if experiment else 3000), "条目过多")
            except Problem as e:
                raise Problem(f"第 {reader.line_num} 行：{e}") from None
    except csv.Error:
        raise Problem(f"第 {reader.line_num} 行的 CSV 格式错误") from None
    check(result or experiment, "文件中没有日程")
    return result if experiment else validate_calendar(result)


def pdf_bytes(term, week=None):
    # 字体子集化和注册使用进程内共享对象，序列化导出。
    with FONT_LOCK:
        return _draw(term, week)


def _draw(term, week):
    from reportlab.pdfgen.canvas import Canvas
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.lib.colors import HexColor
    from reportlab.lib.pagesizes import A4, landscape

    fonts = [Path("C:/Windows/Fonts")/n for n in ("msyh.ttc", "msyhbd.ttc")]
    check(all(p.is_file() for p in fonts), "导出需要本机的微软雅黑字体")
    for name,p in zip(("regular","bold"),fonts):
        if name not in pdfmetrics.getRegisteredFontNames():
            pdfmetrics.registerFont(TTFont(name, str(p)))
    out = io.BytesIO()
    w,h = landscape(A4)
    c = Canvas(out,pagesize=(w,h))
    c.setTitle(term["name"])
    colors = [("#E8F1FF","#265DB2"),("#FFF1DF","#A65B18"),
              ("#DFF6F0","#107566"),("#F2EBFF","#7846AF")]
    left, cw, top = 26,(w-52)/7,h-104
    start,finish = bounds(term)
    days = by_date(term["events"])
    weeks = [week] if week else [start+timedelta(weeks=i) for i in range(term["weeks"])]
    def label(x,y,s,size=10,color="#283450",font="regular"):
        c.setFillColor(HexColor(color))
        c.setFont(font,size)
        c.drawString(x,y,s)
    def wrap(s,font,size):
        lines, line = [],""
        for ch in s:
            if pdfmetrics.stringWidth(line+ch, font,size)>cw-20:
                lines.append(line)
                line = ""
            line += ch
        return lines + ([line] if line else [])
    for mon in weeks:
        check(start<=mon<=finish and mon.weekday()==0, "周次错误")
        weekno = (mon-start).days//7+1
        cols = [sorted(days[str(mon+timedelta(days=i))], key=lambda r:r["start"]) for i in range(7)]
        page = 0
        while page == 0 or any(cols):
            page += 1
            label(left,h-42, f"第 {weekno} 周  ·  课程学习计划"+("（续）" if page>1 else ""),19,"#222841","bold")
            label(left,h-61,term["name"]+"     "+str(mon)+"   –   "+str(mon+timedelta(days=6)),10,"#606989")
            for i,kind in enumerate(KINDS):
                x = w-345+i*80
                c.setFillColor(HexColor(colors[i][1]))
                c.circle(x,h-46,3,stroke=0,fill=1)
                label(x+7,h-49,kind,9)
            for i,items in enumerate(cols):
                x,y = left+i*cw,top
                day = mon+timedelta(days=i)
                c.setFillColor(HexColor("#F3F4FA"))
                c.roundRect(x,top+5,cw-4,24,4,fill=1,stroke=0)
                label(x+11,top+13,"周"+"一二三四五六日"[i]+"    "+day.strftime("%m/%d"),10,"#424F71","bold")
                while items:
                    e = items[0]
                    bg,fg = colors[KINDS.index(e["kind"])]
                    names, places = wrap(e["title"],"bold",10),wrap(e["place"],"regular",8.5)
                    height = 31+len(names)*14+len(places)*12
                    if y-height < 42:
                        break
                    c.setFillColor(HexColor(bg))
                    c.roundRect(x,y-height,cw-4,height,5,stroke=0,fill=1)
                    label(x+8,y-15,hm(e["start"])+" – "+hm(e["end"]),9,fg)
                    cursor = y-30
                    for line in names:
                        label(x+8,cursor,line,10,fg,"bold")
                        cursor -= 14
                    for line in places:
                        label(x+8,cursor,line,8.5,"#505F79")
                        cursor -= 12
                    y -= height+6
                    items.pop(0)
            label(left,21,"知序   /   课程学习计划",9,"#747C98")
            label(w-84,21,f"第 {c.getPageNumber()} 页",9,"#747C98")
            c.showPage()
    c.save()
    return out.getvalue()
