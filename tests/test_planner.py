"""不使用真实密钥和正式数据库的回归测试。"""
from datetime import date, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch
from io import BytesIO
import json
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/".deps"))
from planner import deepseek
from planner.domain import Problem, seed, hm, validate_event, validate_calendar, monday, bounds, iso
from planner.service import Store
from planner.scheduler import generate, resolve, learned, evaluate, load_day
from planner.transfer import dump_csv, parse_csv, pdf_bytes


class Engine(TestCase):
    def setUp(self):
        self.now = datetime(2026,12,21,7)
        self.week = monday(self.now.date())
        self.term = seed(self.now.date())

    def task(self, **overrides):
        return resolve(self.term,dict({"action":"add","minutes":180,"title":"复习","period":"晚上",
                                      "split":True}, **overrides), self.week,self.now)

    def test_plans(self):
        task = self.task()
        plans = generate(self.term,task)
        self.assertEqual(len(plans),3)
        for p in plans:
            self.assertEqual(load_day(p["rows"]),180)
            self.assertEqual(p["score"]["hard"],100)
            self.assertFalse(p["score"]["failed"])
            validate_calendar(self.term["events"]+p["rows"])
        self.assertGreater(plans[0]["score"]["soft"],plans[1]["score"]["soft"])

    def test_conflict_and_deadline(self):
        with self.assertRaisesRegex(Problem,"高等数学"):
            generate(self.term,self.task(last="2026-12-21",at="08:00",minutes=60,split=False))
        t = self.task(last="2026-12-21",due="14:00",minutes=60,split=False)
        self.assertTrue(all(p["rows"][0]["end"]<=840 for p in generate(self.term,t)))

    def test_non_standard_start(self):
        task = self.task(first="2026-12-24",last="2026-12-24",at="08:13",minutes=47,split=False)
        plans = generate(self.term,task)
        self.assertEqual(len(plans),1)
        self.assertEqual(plans[0]["rows"][0]["end"],540)

    def test_existing_workload(self):
        task = self.task(first="2026-12-22",last="2026-12-22",at="08:13",minutes=47,split=False)
        with self.assertRaisesRegex(Problem,"还能安排 40 分钟"):
            generate(self.term,task)

    def test_habits(self):
        self.term["history"]=["晚上","下午","晚上","晚上"]
        self.assertEqual(learned(self.term)[0],"晚上")
        self.assertEqual(self.task(period="上午")["period"],"上午")
        self.term["prefs"]["period"]="下午"
        self.assertEqual(self.task(period=None)["period"],"下午")

    def test_block_limit(self):
        t=self.task(block=60,separate=True,days=[1,3,7])
        for p in generate(self.term,t):
            self.assertEqual({iso(e["date"]).isoweekday() for e in p["rows"]},{1,3,7})
            self.assertTrue(all(e["end"]-e["start"]==60 for e in p["rows"]))
        with self.assertRaises(Problem):
            generate(self.term,self.task(minutes=300,last="2026-12-21"))

    def test_move_delete(self):
        old=next(e for e in self.term["events"] if e["date"]=="2026-12-21" and e["start"]==480)
        t=resolve(self.term,dict(action="move",target=old["id"],first="2026-12-22",last="2026-12-22",
                            at="08:00"),self.week,self.now)
        new=generate(self.term,t)[0]["rows"][0]
        self.assertEqual(new["id"],old["id"])
        self.assertEqual(new["title"],old["title"])
        self.assertEqual(new["date"],"2026-12-22")
        self.assertEqual(generate(self.term,self.task(action="delete",target=old["id"]))[0]["rows"],[])
        with self.assertRaises(Problem):
            self.task(action="delete",target="invalid")

    def test_safety(self):
        for fields in [dict(minutes=None),dict(first="invalid"),dict(minutes=-30),dict(action="overwrite"),
                       dict(last="2025-05-01"),dict(days=[8]),dict(block=55)]:
            with self.assertRaises(Problem):
                self.task(**fields)

    def test_score_bad_baseline(self):
        t=self.task(first="2026-12-21",last="2026-12-21",minutes=60)
        wrong=dict(t["template"],date="2026-12-22",start=600,end=720)
        s=evaluate(t, self.term["events"],[wrong],"add")
        self.assertLess(s["hard"],100)
        self.assertEqual(s["soft"],0)
        self.assertTrue({"总时长","无冲突","日期与时间"}.issubset(set(s["failed"])))

    def test_csv(self):
        rows=self.term["events"]
        rows[0].update(title="=A3",place="B,201")
        data=dump_csv(rows).decode("utf-8-sig")
        self.assertIn("'=A3",data)
        self.assertEqual(dump_csv(parse_csv(self.term,data)),dump_csv(rows))
        with self.assertRaises(Problem):
            parse_csv(self.term,data.replace("08:00","08:98",1))

    @skipUnless(all((Path("C:/Windows/Fonts")/name).is_file() for name in ("msyh.ttc","msyhbd.ttc")),
                "中文 PDF 需要微软雅黑及其粗体")
    def test_pdf(self):
        self.assertTrue(pdf_bytes(self.term,self.week).startswith(b"%PDF"))
        self.assertGreater(len(pdf_bytes(self.term)),10000)

    def test_response(self):
        result=json.dumps({"choices":[{"message":{"content":'{"answer":"可以"}'}}]}).encode()
        with patch.object(deepseek,"read_key",return_value="unit-test"),patch.object(
                deepseek,"urlopen",return_value=BytesIO(result)) as request:
            self.assertEqual(deepseek.complete("json",{})["answer"],"可以")
            body=json.loads(request.call_args.args[0].data)
            self.assertEqual(body["model"],"deepseek-flash")
        with patch.object(deepseek,"read_key",return_value=""), self.assertRaisesRegex(Problem,"API_key"):
            deepseek.complete("json",{})
        with patch.object(deepseek,"read_key",return_value="test"),patch.object(
                deepseek,"urlopen",return_value=BytesIO(b"{}")),self.assertRaises(Problem):
            deepseek.complete("json",{})


class Workflow(TestCase):
    def setUp(self):
        self.tmp=TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store=Store(Path(self.tmp.name)/"test.sqlite3")
        # 使用下周开始的空白学期，消除周末/深夜对测试可用时段的影响。
        mon=monday(date.today())+timedelta(weeks=1)
        self.week=str(mon)
        self.state=self.store.dispatch("create",dict(year=mon.year,half=2 if mon.month>=8 or mon.month==1 else 1,
                                        start=self.week,weeks=10))
        self.key=self.state["term"]["id"]
        self.base=dict(term=self.key,rev=0)

    def request(self,op,**kwargs):
        return self.store.dispatch(op,{**self.base,**kwargs})

    def test_manual_and_revision(self):
        event=dict(date=self.week,title="示例",kind="课程",start=600,end=680)
        added=self.request("save",event=event,repeat=3)
        self.assertEqual(len(added["term"]["events"]),3)
        with self.assertRaises(Problem):
            self.request("slots",slots=[[0,20]])
        with self.assertRaises(Problem):
            self.request("save",event=event,rev=1)
        self.assertEqual(self.store.term(self.key)[1],1)
        key=added["term"]["events"][0]["id"]
        updated=self.request("save",rev=1,event=dict(event,end=710),id=key)
        self.assertEqual(updated["term"]["events"][0]["end"],710)
        removed=self.request("remove",id=key,rev=2)
        self.assertEqual(len(removed["term"]["events"]),2)
        with self.assertRaises(Problem):
            self.request("slots",slots=[[400,500],[490,570]],rev=3)

    def test_import_atomic(self):
        csv="日期,开始时间,结束时间,名称,类别,地点\n"+self.week+",08:00,10:00,数学,课程,201"
        self.assertEqual(self.request("preview",csv=csv)["count"],1)
        self.request("import",csv=csv)
        with self.assertRaises(Problem):
            self.request("import",csv=csv,rev=1)
        with self.assertRaises(Problem):
            self.request("import",csv=csv.replace("08:00","22:00"),replace=True,rev=1)
        self.assertEqual(len(self.store.term(self.key)[0]["events"]),1)

    @patch.object(deepseek,"complete")
    def test_conversation_and_evaluation(self,model):
        turns=[dict(role="user",text="我想复习数学")]
        model.return_value=dict(question="需要多长时间？")
        q=self.request("chat",week=self.week,turns=turns)
        turns.extend([dict(role="assistant",text=q["message"]),dict(role="user",text="两小时")])
        model.return_value=dict(action="add",title="数学复习",minutes=120,split=True,period="晚上")
        reply=self.request("chat",week=self.week,turns=turns,changes=1)
        self.assertFalse(self.store.term(self.key)[0]["events"])
        key=reply["draft"]
        saved=self.request("confirm",draft=key,choice=0)
        trial=saved["trials"][0]
        self.assertEqual(self.store.trial_calendar(self.key,key),
                         dict(events=[],start=self.week,slots=saved["term"]["slots"],old=None))
        with self.assertRaisesRegex(Problem,"没有该次实验"):
            self.store.trial_calendar("another-term",key)
        self.assertEqual(trial["agent"]["rounds"],2)
        self.assertEqual(trial["agent"]["edits"],1)
        self.assertNotIn("direct",trial)
        self.assertNotIn("manual",trial)
        with self.assertRaises(Problem):
            self.request("confirm",draft=key,choice=0)
        model.return_value=dict(action="add",rows=[dict(title="数学复习",kind="学习安排",date=self.week,
                                                           start="09:00",end="10:00")])
        direct=self.request("direct",id=key,rev=1)["trials"][0]["direct"]
        self.assertIn("总时长",direct["score"]["failed"])
        self.assertNotIn("两小时",str(model.call_args.args[1]))
        rows=trial["agent"]["rows"]
        baseline=self.request("manual",id=key,rev=1,csv=dump_csv(rows).decode(),edits=3,action="add")
        self.assertEqual(baseline["trials"][0]["manual"]["score"],trial["agent"]["score"])
        self.request("feedback",id=key,rev=1,stars=4,note="方便")
        self.assertEqual(self.store.term(self.key)[0]["events"],rows)
        report=self.store.report(self.key).decode("utf-8-sig")
        for word in ["首案可用","硬约束(%)","软偏好(%)","交互轮次","步骤"]:
            self.assertIn(word,report)
        self.assertNotIn("修改次数",report)

    def test_trial_calendar_legacy_snapshots(self):
        old=dict(id="a",title="原课程",date=self.week,start=480,end=570,kind="课程",place="")
        legacy=dict(events=[old],task=dict(old=old),context={"示例":"不应返回"},turns=[])
        imported=dict(events=[],sourceRows=[{"场景编号":"001"}])
        with self.store.db() as db:
            for key,snapshot in [("legacy",legacy),("csv",imported)]:
                db.execute("INSERT INTO trials VALUES (?,?,?,?)",
                           (key,self.key,"{}",json.dumps(snapshot)))
        self.assertEqual(self.store.trial_calendar(self.key,"legacy"),
                         dict(events=[old],old=old,start=None,slots=None))
        self.assertIsNone(self.store.trial_calendar(self.key,"csv")["events"])
        self.assertEqual(self.store.term(self.key),(self.state["term"],0))

    @patch.object(deepseek,"complete")
    def test_followup_references_selected_plan(self,model):
        turns=[dict(role="user",text="本周复习180分钟，允许分段")]
        model.return_value=dict(action="add",title="复习",minutes=180,split=True)
        first=self.request("chat",week=self.week,turns=turns)
        turns.extend([dict(role="assistant",text=first["message"]),dict(role="user",text="选中的方案怎么排的？")])
        model.return_value=dict(answer="当前选择了第二个方案。")
        answer=self.request("chat",week=self.week,turns=turns,previous=first["draft"],choice=1)
        self.assertTrue(answer["retain"])
        plans=model.call_args.args[1]["备选方案"]
        self.assertTrue(plans[1]["选中"])
        self.assertFalse(plans[0]["选中"])
        self.assertIn("复习",plans[1]["时段"][0])
        self.assertFalse(self.store.term(self.key)[0]["events"])

    @patch.object(deepseek,"complete")
    def test_stale_draft(self,model):
        model.return_value=dict(action="add",title="复习",minutes=60)
        reply=self.request("chat",week=self.week,turns=[dict(role="user",text="复习一小时")])
        self.request("slots",slots=[[520,620]])
        with self.assertRaises(Problem):
            self.request("confirm",draft=reply["draft"],choice=0,rev=1)
        self.assertFalse(self.store.term(self.key)[0]["events"])
