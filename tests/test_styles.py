"""比较同一任务的三种排法、展示指标、确认写入与限制条件。"""
from datetime import date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from planner.domain import seed, validate_calendar
from planner.scheduler import by_date, gap, generate, load_day, resolve
from planner.service import Store


NOW = datetime(2026,12,27,9,30)
MONDAY = date(2026,12,28)
FOCUS = ["核心词汇","听力精听","阅读限时训练","写作练习","整套模拟","错题整理"]


def scenario():
    term = seed(NOW.date())
    term["events"].append(dict(id="extra",date="2026-12-29",title="约会",place="",
                               kind="个人生活",start=480,end=540))
    sessions = [dict(minutes=n,lightMinutes=short,focus=focus) for n,short,focus in
                zip([50,50,60,50,60,50],[45,40,55,45,60,45],FOCUS)]
    request = dict(action="add",goal="exam_review",title="英语考试复习",examWeek=18,
                   examWeekday=6,maxSession=60,reviewStart=str(MONDAY),
                   recommendation=dict(reason="考前复习基础和错题，保留整套模拟练习。",sessions=sessions))
    return term,request


class Styles(TestCase):
    def compare(self, term, raw, expected=("均衡安排","优先完成","轻松减负")):
        task = resolve(term,raw,MONDAY,NOW)
        plans = generate(term,task)
        self.assertEqual([p["name"] for p in plans],list(expected))
        self.assertEqual(len({tuple((r["date"],r["start"],r["end"]) for r in p["rows"])
                              for p in plans}),len(plans))
        for p in plans:
            rows = p["rows"]
            validate_calendar(term["events"]+rows)
            self.assertEqual(p["score"]["failed"],[])
            self.assertEqual(p["stats"]["total"],load_day(rows))
            self.assertEqual(p["stats"]["finish"],rows[-1]["date"])
            self.assertEqual(p["stats"]["peak"],max(map(load_day,by_date(rows).values())))
            busy = by_date(term["events"]+rows)
            gaps = [gap(e,busy[e["date"]]) for e in rows if len(busy[e["date"]])>1]
            self.assertEqual(p["stats"]["minGap"],min(gaps,default=None))
            self.assertIn("highlight",p)
        return plans

    def test_six_sessions_five_days(self):
        term,request = scenario()
        plans = self.compare(term,request)
        balanced,early,easy = [p["stats"] for p in plans]
        self.assertEqual(balanced["days"],5)
        self.assertEqual(balanced["daily"]["2026-12-29"],40)
        self.assertEqual(balanced["peak"],100)
        self.assertEqual(balanced["total"],320)
        self.assertIn("当天只能再排 40 分钟",plans[0]["reason"])
        self.assertEqual(early["total"],320)
        self.assertLessEqual(early["finish"],"2026-12-30")
        self.assertGreater(early["peak"],balanced["peak"])
        self.assertEqual(easy["total"],290)
        self.assertGreaterEqual(easy["minGap"],30)
        self.assertGreater(easy["minGap"],balanced["minGap"])
        for p in plans:
            self.assertEqual([r["focus"] for r in p["rows"]],FOCUS)
            self.assertTrue(all(r["date"]<"2027-01-02" and r["end"]-r["start"]<=60
                                for r in p["rows"]))

    def test_explicit_total_cannot_be_shortened(self):
        term,request = scenario()
        plans = self.compare(term,dict(request,minutes=320))
        for p in plans:
            self.assertEqual(load_day(p["rows"]),320)
            self.assertTrue(p["score"]["checks"]["总时长"])
        self.assertGreaterEqual(plans[-1]["stats"]["minGap"],30)

    def test_fixed_sessions_and_separate_days(self):
        term,request = scenario()
        term["prefs"]["rest"] = 20
        for e in request["recommendation"]["sessions"]:
            e.update(minutes=35,lightMinutes=25)
        # 仅有六天且一天一次，早完成与均衡使用同样的时间，合并相同的备选项。
        plans = self.compare(term,dict(request,block=35,sessions=6,reviewStart="2026-12-27",separate=True),
                             expected=("均衡安排","轻松减负"))
        self.assertEqual(plans[0]["equivalent"],["优先完成"])
        self.assertGreaterEqual(plans[-1]["stats"]["minGap"],40)
        for p in plans:
            self.assertEqual(p["stats"]["days"],6)
            self.assertEqual(p["stats"]["total"],210)
            self.assertTrue(all(r["end"]-r["start"]==35 for r in p["rows"]))

    def test_standard_study_task(self):
        term,_ = scenario()
        plans = self.compare(term,dict(action="add",title="自习",minutes=180,split=True))
        self.assertEqual(plans[0]["stats"]["peak"],30)
        self.assertEqual(plans[1]["stats"]["finish"],str(MONDAY))
        self.assertGreaterEqual(plans[2]["stats"]["minGap"],30)

    def test_specified_count_and_total_can_use_short_day(self):
        term,raw = scenario()
        raw.pop("recommendation")
        plans = self.compare(term,dict(raw,minutes=320,sessions=6))
        self.assertEqual(plans[0]["stats"]["days"],5)
        self.assertEqual(plans[0]["stats"]["peak"],100)
        self.assertTrue(all(len(p["rows"])==6 and p["stats"]["total"]==320 for p in plans))

    def test_early_can_use_several_short_windows(self):
        term,_ = scenario()
        term["events"] = [dict(id=str(i),date=str(MONDAY),kind="课程",title="课",start=a,end=b,place="")
                          for i,(a,b) in enumerate([(550,600),(680,720),(790,1320)])]
        task = resolve(term,dict(action="add",title="自习",minutes=180,split=True),MONDAY,NOW)
        plans = generate(term,task)
        early = next(p for p in plans if p["name"]=="优先完成")
        self.assertEqual(early["stats"]["finish"],str(MONDAY))
        self.assertEqual(early["stats"]["total"],180)
        self.assertTrue(all(r["end"]-r["start"]<=80 for r in early["rows"]))

    def test_light_retains_fixed_total_and_adds_breaks_with_one_day(self):
        term,_ = scenario()
        term["events"] = []
        raw = dict(action="add",title="自习",minutes=180,split=True,last=str(MONDAY))
        plans = generate(term,resolve(term,raw,MONDAY,NOW))
        light = next(p for p in plans if p["name"]=="轻松减负")
        self.assertEqual(light["stats"]["total"],180)
        self.assertGreater(len(light["rows"]),1)
        self.assertGreaterEqual(light["stats"]["minGap"],30)

    def test_save_exactly_selected_advice(self):
        term,raw = scenario()
        with TemporaryDirectory() as tmp, patch("planner.service.seed",return_value=term), \
             patch("planner.service.datetime",wraps=datetime) as clock, \
             patch("planner.deepseek.complete",return_value=raw), patch("planner.deepseek.read_key",return_value=""):
            clock.now.return_value = NOW
            store = Store(Path(tmp)/"styles.sqlite3")
            args = dict(term=term["id"],rev=0)
            turns = [dict(role="user",text="第18周周六考英语，帮我安排一些复习，每次不要超过一个小时")]
            result = store.dispatch("chat",dict(args,week=str(MONDAY),turns=turns))
            preview = result["plans"][2]
            self.assertNotIn("合计 320 分钟",result["message"])
            self.assertIn("合计 290 分钟",preview["summary"])
            with patch("planner.deepseek.complete",return_value=dict(answer="共 290 分钟。")) as model:
                turns.extend([dict(role="assistant",text=result["message"]),dict(role="user",text="这个方案要多久？")])
                store.dispatch("chat",dict(args,week=str(MONDAY),turns=turns,previous=result["draft"],choice=2))
                selected = model.call_args.args[1]["备选方案"][2]
                self.assertTrue(selected["选中"])
                self.assertEqual(selected["各段分钟数"],[45,40,55,45,60,45])
                self.assertEqual(selected["总分钟数"],290)
            saved = store.dispatch("confirm",dict(args,draft=result["draft"],choice=2))
            trial,snapshot = store.trial(term["id"],result["draft"])
            self.assertIn("290 分钟",trial["rules"])
            self.assertEqual(snapshot["task"]["minutes"],290)
            self.assertEqual(trial["agent"]["rows"],preview["rows"])
            self.assertTrue(all(e in saved["term"]["events"] for e in preview["rows"]))
