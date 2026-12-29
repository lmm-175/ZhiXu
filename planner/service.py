"""本机持久化、草稿确认和实验管理。"""
import json
import sqlite3
from contextlib import contextmanager, closing
from datetime import datetime, timedelta

from . import deepseek, dialogue
from .assistant import Assistant, DRAFT_VERSION, describe
from .changes import assess, decode, linked
from .domain import (Problem, check, clean, number, new_term, validate_event, validate_slots,
                     validate_calendar, validate_prefs, iso, minute, seed, uid, bounds, hm)
from .scheduler import summarize, selected_task, period_of, learned
from .transfer import parse_csv, csv_bytes


def encode(x):
    return json.dumps(x, ensure_ascii=False)


def stamp():
    return datetime.now().isoformat(timespec="seconds")


def describe_changes(changes):
    return "\n".join("同时移动 "+describe(c["before"])+" 至 "+describe(c["after"])
                     if c["after"] else "同时删除本次 "+describe(c["before"]) for c in changes)


def submission_rows(term, raw):
    check(isinstance(raw.get("rows"),list) and len(raw["rows"])<=32,"直出结果格式错误")
    rows = []
    for e in raw["rows"]:
        check(isinstance(e,dict), "直出结果格式错误")
        rows.append(validate_event(term,dict(e,start=minute(e.get("start")),end=minute(e.get("end")))))
    return rows


class Store:
    def __init__(self, path, *, clock=None):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.clock = clock
        with self.db() as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS terms (id TEXT PRIMARY KEY, rev INTEGER, doc TEXT);
            CREATE TABLE IF NOT EXISTS drafts (id TEXT PRIMARY KEY, term TEXT, rev INTEGER, doc TEXT, created TEXT);
            CREATE TABLE IF NOT EXISTS trials (id TEXT PRIMARY KEY, term TEXT, summary TEXT, snapshot TEXT);
            """)
            if not db.execute("SELECT 1 FROM terms LIMIT 1").fetchone():
                t = seed()
                db.execute("INSERT INTO terms VALUES (?,0,?)",(t["id"],encode(t)))

    @contextmanager
    def db(self):
        with closing(sqlite3.connect(self.path, timeout=8)) as conn, conn:
            yield conn

    def term(self, key=None, rev=None):
        with self.db() as db:
            if key:
                row = db.execute("SELECT rev,doc FROM terms WHERE id=?", (key,)).fetchone()
            else:
                row = db.execute("SELECT rev,doc FROM terms ORDER BY rowid LIMIT 1").fetchone()
        check(row, "没有找到这份课表")
        check(rev is None or row[0] == rev, "课表已在其他页面更新，请刷新后重试")
        return json.loads(row[1]), row[0]

    def state(self, key):
        t, rev = self.term(key)
        with self.db() as db:
            terms = [json.loads(x[0]) for x in db.execute("SELECT doc FROM terms ORDER BY id DESC")]
            trials = [json.loads(x[0]) for x in db.execute("""
                SELECT summary FROM trials WHERE term=? AND
                (json_extract(summary,'$.evaluation.version')=4
                 OR json_extract(summary,'$.evaluation.batch') IS NULL)
                ORDER BY rowid DESC""",(t["id"],))]
        return dict(term=t,rev=rev,terms=[dict(id=s["id"], name=s["name"], start=s["start"],
                     weeks=s["weeks"],sample=s.get("sample",False)) for s in terms],
                    ready=bool(deepseek.read_key()), trials=trials, learned=learned(t))

    def write(self, db, term, rev):
        term["events"] = validate_calendar(term["events"])
        cursor = db.execute("UPDATE terms SET doc=?, rev=rev+1 WHERE id=? AND rev=?",
                            (encode(term),term["id"],rev))
        check(cursor.rowcount == 1, "课表已更新，旧操作已失效，请刷新后重试")
        db.execute("DELETE FROM drafts WHERE term=?", (term["id"],))

    def dispatch(self, op, data):
        if op == "create":
            term = new_term(data["year"],data["half"],data["start"],data["weeks"])
            with self.db() as db:
                try:
                    db.execute("INSERT INTO terms VALUES (?,0,?)", (term["id"],encode(term)))
                except sqlite3.IntegrityError:
                    raise Problem("该学期已存在，请切换到该学期。示例学期可在切换课表中重新设置。")
            return self.state(term["id"])
        rev = number(data["rev"],0,10**9,"版本号")
        term,_ = self.term(data["term"], rev)
        if op == "chat":
            return self.chat(term,rev,data)
        if op == "discard":
            with self.db() as db:
                db.execute("DELETE FROM drafts WHERE id=? AND term=? AND rev=?",(data["draft"],term["id"],rev))
            return dict(discarded=True)
        if op == "confirm":
            self.confirm(term,rev,data)
        elif op in ("manual","direct","feedback"):
            self.experiment(term, op, data)
        else:
            events = term["events"]
            if op == "resetSample":
                check(term.get("sample"), "只允许重设示例学期")
                term = new_term(term["year"],term["half"],data["start"],data["weeks"])
            elif op in ("save","remove"):
                key = data.get("id")
                if key or op == "remove":
                    check(any(e["id"] == key for e in events), "没有找到该日程")
                    term["events"] = [e for e in events if e["id"] != key]
                if op == "save":
                    e = validate_event(term,data["event"],key)
                    term["events"].append(e)
                    repeat = number(data.get("repeat",1),1,32,"重复周数")
                    check(not key or repeat == 1, "仅新增时可按周重复")
                    for n in range(1,repeat):
                        copy = dict(e, date=str(iso(e["date"])+timedelta(weeks=n)))
                        term["events"].append(validate_event(term,copy))
            elif op == "slots":
                term["slots"] = validate_slots(data["slots"])
            elif op == "prefs":
                term["prefs"] = validate_prefs(data["prefs"])
                if data.get("clear"):
                    term["history"] = []
            elif op in ("preview","import"):
                rows = parse_csv(term,data["csv"])
                replacing = data.get("replace") is True
                merged = validate_calendar(([] if replacing else events)+rows)
                if op == "preview":
                    return dict(rows=rows[:6],count=len(rows),total=len(merged),first=rows[0]["date"])
                term["events"] = merged
                if replacing:
                    term.pop("sample",None)
                    term["history"] = []
            else:
                raise Problem("未知操作")
            with self.db() as db:
                self.write(db,term,rev)
        return self.state(term["id"])

    def chat(self,term,rev,data):
        week = iso(data["week"])
        start, finish = bounds(term)
        check(start<=week<=finish and week.weekday()==0,"请选择学期内的周次")
        prior = None
        if data.get("previous"):
            with self.db() as db:
                found = db.execute("SELECT doc FROM drafts WHERE id=? AND term=? AND rev=?",
                                   (data["previous"],term["id"],rev)).fetchone()
            check(found,"原草稿已失效，请重新开始。")
            prior = json.loads(found[0])
            check(prior.get("version")==DRAFT_VERSION,"助手已更新，请刷新页面后重新安排。")
        supplied = data.get("turns") or [dict(role="user",text=data.get("message"))]
        check(isinstance(supplied,list) and 1<=len(supplied)<=24,"请检查输入消息")
        for m in supplied:
            check(isinstance(m,dict) and m.get("role") in ("user","assistant") and
                  isinstance(m.get("text"),str) and 0<len(m["text"].strip())<=2000,"输入应为 1–2000 字")
        check(supplied[-1]["role"]=="user","请先输入需求")
        turns = prior["turns"]+[supplied[-1]] if prior else supplied
        changes = prior["changes"]+int(bool(prior["plans"])) if prior else number(data.get("changes",0),0,1000,"修改次数")
        now = self.clock() if self.clock else datetime.now()
        session = Assistant(term,week,now,turns,prior,data.get("choice",0),changes)
        reply = session.run()
        if reply.get("done"):
            if prior and not reply.get("retain"):
                with self.db() as db:
                    db.execute("DELETE FROM drafts WHERE id=? AND term=? AND rev=?",(data["previous"],term["id"],rev))
            return reply
        doc = session.doc
        doc["turns"] = turns+[dict(role="assistant",text=reply["message"])]
        key = uid()
        with self.db() as db:
            db.execute("DELETE FROM drafts WHERE date(created) < date(?,'-1 day')",(str(now.date()),))
            created = now.isoformat(timespec="seconds") if self.clock else stamp()
            db.execute("INSERT INTO drafts VALUES (?,?,?,?,?)",(key,term["id"],rev,encode(doc),created))
            if prior:
                db.execute("DELETE FROM drafts WHERE id=?",(data["previous"],))
        reply["draft" if doc["plans"] else "pending"] = key
        reply["asked"] = doc["asked"]
        reply["limit"] = dialogue.LIMIT
        raw = doc["raw"]
        tags = []
        if raw.get("first") and raw.get("first")==raw.get("last") and isinstance(raw["first"],str):
            fixed = raw.get("dateMode")!="soft" or bool(raw.get("beforeEvent") or raw.get("due"))
            tags.append(dict(hard=fixed,label=("固定日期 " if fixed else "偏好日期 ")+raw["first"][5:]))
        if raw.get("at") and isinstance(raw["at"],str):
            fixed = raw.get("timeMode")!="soft" or bool(raw.get("beforeEvent") or raw.get("endAt"))
            tags.append(dict(hard=fixed,label=("硬约束 " if fixed else "软偏好 ")+raw["at"]+" 开始"))
        reply["constraints"] = tags
        reason = doc["raw"].get("constraintReason")
        if isinstance(reason,str):
            reply["constraintReason"] = reason[:160]
        return reply

    def confirm(self, term, rev, data):
        key = data["draft"]
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT doc,created FROM drafts WHERE id=? AND term=? AND rev=?",
                             (key,term["id"],rev)).fetchone()
            check(row,"草稿已失效，请重新生成方案")
            doc = json.loads(row[0])
            check(doc.get("version")==DRAFT_VERSION and doc["plans"], "请先生成新版助手的可确认方案。")
            index = number(data["choice"],0,len(doc["plans"])-1,"方案")
            plan = doc["plans"][index]
            t = selected_task(doc["tasks"][index],plan)
            before = term["events"]
            changes = linked(plan)
            now = self.clock() if self.clock else datetime.now()
            cutoff = (str(now.date()), now.hour*60+now.minute+int(bool(now.second or now.microsecond)))
            scheduled = plan["rows"]+[c["after"] for c in changes if c["after"]]
            # 不允许预览期间已开课的原项被悄悄删除或移走。主动整理历史记录仍然可用。
            originals = [c["before"] for c in changes]+([t["old"]] if t["old"] else [])
            scheduled += [e for e in originals if e["date"]+"T"+hm(e["start"])+":00">=row[1]]
            check(all((e["date"],e["start"])>=cutoff for e in scheduled),
                  "方案已过期，有日程已经开始。请补充新的时间重新安排，原课表未改动。")
            target = t["old"]["id"] if t["old"] else None
            score,final = assess(t,before,plan["rows"],t["action"],target,changes,changes,term["prefs"],strict=True)
            check(not score["failed"],"方案违反硬约束，请重新生成。")
            term["events"] = final
            if t["kind"] == "学习安排":
                term["history"] = (term["history"]+[period_of(e) for e in plan["rows"]])[-12:]
            self.write(db,term,rev)
            created = now.isoformat(timespec="seconds") if self.clock else stamp()
            trial = dict(id=key,created=created,title=t["title"],action=t["action"],plan=plan["name"],
                         request=doc["turns"][0]["text"],rules=summarize(t),
                         target=describe(t["old"]) if t["old"] else "", model=deepseek.MODEL,
                         targetId=target,scoringVersion=2,
                         agent=dict(adjustments=changes,rounds=sum(m["role"]=="user" for m in doc["turns"]),
                            edits=doc["changes"], score=score, rows=plan["rows"]))
            if changes:
                trial["rules"] += "\n"+describe_changes(changes)
            for field in ("relocation","removal"):
                if plan.get(field):
                    trial["agent"][field] = plan[field]
            snapshot = dict(context=doc["context"],events=before,task=t,turns=doc["turns"],
                            start=term["start"],weeks=term["weeks"],slots=term["slots"],prefs=term["prefs"])
            db.execute("INSERT INTO trials VALUES (?,?,?,?)",
                       (key,term["id"],encode(trial),encode(snapshot)))

    def trial(self,term,key):
        with self.db() as db:
            row = db.execute("SELECT summary,snapshot FROM trials WHERE id=? AND term=?", (key,term)).fetchone()
        check(row,"没有该次实验")
        return json.loads(row[0]),json.loads(row[1])

    def trial_calendar(self, term, key):
        """按需读取实验前的课表，不向页面返回对话和模型上下文。"""
        _, snap = self.trial(term, key)
        events = snap.get("events")
        # CSV 导入的模拟记录用空数组占位。真实实验的空课表必须保留。
        if not events and "sourceRows" in snap:
            events = None
        return dict(events=events, start=snap.get("start"), slots=snap.get("slots"),
                    old=snap.get("task", {}).get("old"))

    def experiment(self,term,op,data):
        trial,snap = self.trial(term["id"],data["id"])
        check(not trial.get("evaluation"),"批量模拟实验的记录不可编辑。")
        t = snap["task"]
        term = dict(term,start=snap.get("start",term["start"]),weeks=snap.get("weeks",term["weeks"]))
        if op == "feedback":
            result = dict(stars=number(data["stars"],1,5,"满意度"),
                          note=clean(data.get("note",""),"备注",300,False))
        else:
            if op == "direct":
                check(not trial.get("direct"),"该次直出已经记录")
                raw = deepseek.complete(deepseek.DIRECT,dict(snap["context"],原始请求=trial["request"]))
                action = raw.get("action")
                target = raw.get("target")
                rows = submission_rows(term,raw)
                rounds,edits = 1,0
            else:
                rows = parse_csv(term,data["csv"],True)
                action = data["action"]
                target = data.get("target")
                rounds,edits = 0,number(data["edits"],0,10000,"修改次数")
            check(action in ("add","move","delete"),"请选择对照组实际操作")
            commands = (raw if op=="direct" else data).get("adjustments",[])
            changes = decode(term,snap["events"],commands)
            score,_ = assess(t,snap["events"],rows,action,target,changes,linked(trial["agent"]),
                             snap.get("prefs",snap["context"].get("设置",term["prefs"])))
            result = dict(rounds=rounds,edits=edits,rows=rows,score=score,action=action,
                          target=target,adjustments=changes,scoringVersion=2)
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            latest = json.loads(db.execute("SELECT summary FROM trials WHERE id=?", (trial["id"],)).fetchone()[0])
            check(op != "direct" or not latest.get(op), "该次直出已经记录")
            latest[op] = result
            db.execute("UPDATE trials SET summary=? WHERE id=?", (encode(latest),trial["id"]))

    def report(self,term,*,batch=None):
        with self.db() as db:
            trials = [json.loads(r[0]) for r in db.execute(
                "SELECT summary FROM trials WHERE term=? ORDER BY rowid DESC",(term,))]
        lines = []
        for t in trials:
            evaluation = t.get("evaluation", {})
            if evaluation.get("version") != 4:
                continue
            if batch is not None and evaluation.get("batch") != batch:
                continue
            for key, label in [("manual","Excel 人工编辑"),("direct","DeepSeek 直出（实测）"),
                               ("agent","知序智能体（实测）")]:
                result = t.get(key)
                if not result:
                    continue
                score = result["score"]
                source = result.get("source") or ("Excel 人工编辑" if key=="manual" else "实测")
                note = result.get("note") or result.get("error") or "、".join(score.get("failed",[]))
                lines.append([t["id"], evaluation.get("task",""), evaluation.get("family",""),
                              t["request"], t["title"], label, "是" if result.get("firstPass") else "否",
                              score.get("hard"), score.get("soft"), result.get("rounds"),
                              result.get("stepsCount"), source,
                              "人工编辑" if key=="manual" else result.get("model") or t.get("model",""),
                              note])
        return csv_bytes(["实验编号","任务编号","场景类型","原始请求","任务","组别","首案可用",
                          "硬约束(%)","软偏好(%)","交互轮次","步骤","数据来源","模型","备注"],lines)
