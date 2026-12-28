"""已有日程前的路程、准备时间与实际活动时长分别解析。"""
from datetime import date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from planner import deepseek
from planner.domain import Problem, seed
from planner.scheduler import evaluate, resolve
from planner.service import Store


NOW = datetime(2026,12,27,10,30)
WEEK = date(2026,12,28)
SUNDAY = "2027-01-03"
REQUEST = "18周周日上午，我想出去玩儿，距离我预习的时间得留出一个小时，让我可以回学校，早上我打算10点出门。"
WRONG = dict(action="add",kind="个人生活",title="出去玩",first=SUNDAY,last=SUNDAY,at="10:00",minutes=60)


class ReturnTime(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.term = seed(NOW.date())
        self.study = next(e for e in self.term["events"] if e["date"]==SUNDAY and e["title"]=="下周预习")
        self.raw = dict(WRONG,beforeEvent=self.study["id"],bufferMinutes=60)
        self.raw.pop("minutes")
        self.path = Path(temp.name)/"buffer.sqlite3"
        clock = patch("planner.service.datetime",wraps=datetime)
        clock.start().now.return_value = NOW
        self.addCleanup(clock.stop)
        key = patch.object(deepseek,"read_key",return_value="")
        key.start()
        self.addCleanup(key.stop)
        mock = patch.object(deepseek,"complete",return_value=WRONG)
        self.model = mock.start()
        self.addCleanup(mock.stop)
        self.args = dict(term=self.term["id"],rev=0)
        self.turns = []
        self.previous = None

    def send(self,text):
        if not self.turns:
            with patch("planner.service.seed",return_value=self.term):
                self.store = Store(self.path)
        self.turns.append(dict(role="user",text=text))
        result = self.store.dispatch("chat",dict(self.args,week=str(WEEK),turns=self.turns.copy(),
                                                previous=self.previous,choice=0))
        self.turns.append(dict(role="assistant",text=result["message"]))
        self.previous = result.get("pending") or result.get("draft")
        return result

    def test_reported_misreading_and_quick_selection(self):
        self.model.return_value = dict(WRONG,first="2027-01-10",last="2027-01-10")
        first = self.send(REQUEST)
        self.assertNotIn("draft",first)
        self.assertIn("下周预习",first["message"])
        self.assertIn("15:00–16:00",first["message"])
        self.assertIn("返校",first["message"])
        self.assertIn("10:00–15:00",first["options"][0])
        self.assertEqual(self.store.term(self.term["id"])[0],self.term)
        with self.assertRaises(Problem):
            self.store.dispatch("confirm",dict(self.args,draft=first["pending"],choice=0))
        preview = self.send(first["options"][0])
        self.assertEqual(self.model.call_count,1)
        plan = preview["plans"][0]
        self.assertEqual(len(plan["rows"]),1)
        row = plan["rows"][0]
        self.assertEqual((row["date"],row["start"],row["end"]),(SUNDAY,600,900))
        self.assertIn("15:00–16:00",plan["reason"])
        saved = self.store.dispatch("confirm",dict(self.args,draft=preview["draft"],choice=0))
        self.assertEqual(len(saved["term"]["events"]),len(self.term["events"])+1)
        self.assertIn(self.study,saved["term"]["events"])
        trial,snap = self.store.trial(self.term["id"],preview["draft"])
        self.assertIn("15:00–16:00",trial["rules"])
        score = evaluate(snap["task"],snap["events"],[dict(row,end=901)],"add")
        self.assertIn("日程前预留时间",score["failed"])

    def test_model_decides_question_and_end_time_is_followup(self):
        question = "这次逛到几点比较合适？"
        self.model.side_effect = [dict(question=question,intent=self.raw),
                                  dict(action="add",sameTask=True,endAt="14:00")]
        first = self.send(REQUEST)
        self.assertIn(question,first["message"])
        res = self.send("玩到下午两点")
        self.assertEqual(self.model.call_args.args[1]["已识别需求"]["bufferMinutes"],60)
        self.assertNotIn("minutes",self.model.call_args.args[1]["已识别需求"])
        self.assertEqual(res["plans"][0]["rows"][0]["end"],840)
        self.assertIn("15:00–16:00",res["plans"][0]["reason"])

    def test_actual_hour_can_match_return_hour(self):
        self.model.return_value = dict(self.raw,minutes=60)
        res = self.send("第18周周日10点出门玩一小时，离预习的时间还要留一小时回校。")
        self.assertEqual(res["plans"][0]["rows"][0]["end"],660)
        self.assertIn("预留",res["message"])

    def test_changing_only_buffer_keeps_previous_duration(self):
        self.model.side_effect = [dict(self.raw,minutes=120),
                                  dict(action="add",sameTask=True,minutes=30,bufferMinutes=30)]
        self.send("第18周周日10点出去玩两个小时，预习前要留一个小时回学校")
        res = self.send("回程改成预留半小时就好")
        self.assertEqual(res["plans"][0]["rows"][0]["end"],720)
        self.assertIn("15:30–16:00",res["plans"][0]["reason"])

    def test_maximum_possible_duration_is_not_an_explicit_duration(self):
        self.model.return_value = dict(self.raw,minutes=300,endAt="15:00")
        result = self.send(REQUEST)
        self.assertNotIn("draft",result)
        self.assertIn("10:00–15:00",result["options"][0])

    def test_different_activity_and_interval(self):
        self.study.update(title="社团活动",start=990,end=1080,kind="集体活动")
        self.model.return_value = dict(self.raw,minutes=120,title="参观",bufferMinutes=30)
        res = self.send("周日10点参观两小时，在社团活动前留半小时赶路。")
        self.assertIn("16:00–16:30",res["plans"][0]["reason"])
        self.assertEqual(res["plans"][0]["rows"][0]["end"],720)

    def test_no_anchor_or_ambiguous_reference_never_guessed(self):
        self.term["events"].append(dict(self.study,id="extra",start=1080,end=1140,title="小组预习"))
        self.model.return_value = self.raw
        result = self.send(REQUEST)
        self.assertNotIn("draft",result)
        self.assertFalse(result["options"])
        self.assertIn("哪一项",result["message"])
        self.model.return_value = dict(action="add",sameTask=True,beforeEvent="extra")
        clarified = self.send("指的是18点的小组预习")
        self.assertIn("17:00–18:00",clarified["message"])

    def test_missing_wrong_day_or_conflicting_event(self):
        for raw in [dict(self.raw,beforeEvent="missing"),dict(self.raw,first="2027-01-04"),
                    dict(self.raw,bufferMinutes=-30),dict(self.raw,minutes=301)]:
            with self.assertRaises(Problem):
                resolve(self.term,raw,WEEK,NOW)
        self.term["events"].append(dict(self.study,id="busy",start=920,end=940,title="开会"))
        result = self.send(REQUEST)
        self.assertNotIn("draft",result)
        self.assertIn("开会",result["message"])

    def test_intervening_event_ends_available_window(self):
        self.term["events"].append(dict(self.study,id="busy",start=720,end=820,title="午餐"))
        res = self.send(REQUEST)
        self.assertIn("10:00–12:00",res["options"][0])
        self.assertIn("15:00–16:00",res["message"])

    def test_unrelated_duration_is_unchanged(self):
        res = self.send("18周周日10点出门玩一个小时")
        self.assertEqual(res["plans"][0]["rows"][0]["end"],660)
        self.assertNotIn("预留",res["message"])

    def test_standalone_reservation_is_the_activity_itself(self):
        self.model.return_value = dict(WRONG,title="乘车回家")
        result = self.send("周日十点，留出一小时坐车回家")
        self.assertEqual(result["plans"][0]["rows"][0]["end"],660)

    def test_reserved_study_hour_is_not_an_interval(self):
        self.model.return_value = dict(WRONG,kind="学习安排",title="复习词汇")
        result = self.send("18周周日，在预习前留出一小时复习词汇，10点开始")
        self.assertEqual(result["plans"][0]["rows"][0]["end"],660)
        self.assertNotIn("返校",result["message"])
