"""以固定的周六夜间复现短答与剩余学习额度问题。全程不访问网络。"""
from datetime import datetime, date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import app
from planner import deepseek, dialogue
from planner.domain import Problem, seed, monday, validate_calendar
from planner.scheduler import resolve, generate, load_day, NoFit, capacity, by_date
from planner.service import Store

QUESTION = "本周安排 3 小时复习高数，可以分段，尽量放在晚上。"
PARSED = {"action":"add","title":"复习高数","kind":"学习安排","minutes":180,
          "period":"晚上","split":True}


class Launch(TestCase):
    def test_launcher_skips_old_assistant(self):
        with patch.object(app.sys,"argv",["app.py","--open"]), \
             patch.object(app,"LocalServer",side_effect=OSError), \
             patch.object(app,"running_service",side_effect=[{"app":"zhixu-planner"},app.APP_INFO]), \
             patch.object(app.webbrowser,"open") as browser:
            app.serve()
            browser.assert_called_once_with("http://127.0.0.1:8766/")


class Conversation(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        now = datetime(2026,12,26,23,25)
        self.week = monday(now.date())
        with patch("planner.service.seed", return_value=seed(now.date())):
            self.db = Store(Path(tmp.name)/"test.sqlite3")
        clock = patch("planner.service.datetime", wraps=datetime)
        clock.start().now.return_value = now
        self.addCleanup(clock.stop)
        model = patch.object(deepseek, "complete", return_value=dict(PARSED))
        self.model = model.start()
        self.addCleanup(model.stop)
        self.turns = []
        self.pending = None
        self.base = dict(term="2026-1", rev=0)
        self.before = self.db.term("2026-1")[0]

    def send(self, text):
        self.turns.append(dict(role="user",text=text))
        request = dict(self.base,turns=self.turns.copy(),week=str(self.week),previous=self.pending)
        reply = self.db.dispatch("chat",request)
        self.turns.append(dict(role="assistant",text=reply["message"]))
        self.pending = reply.get("pending")
        return reply

    def test_screenshot_followup_and_rollover(self):
        result = self.send(QUESTION)
        self.assertIn("已安排学习 100 分钟",result["message"])
        self.assertIn("还差 40 分钟",result["message"])
        self.assertNotIn("允许分段吗",result["message"])
        self.assertNotIn("draft",result)
        self.assertEqual(len(result["options"]),3)
        with self.assertRaises(Problem):
            self.db.dispatch("confirm",dict(self.base,draft=self.pending,choice=0))
        second = self.send("可以分段")
        self.assertNotEqual(second["message"], result["message"])
        self.assertIn("已按可分段计算",second["message"])
        self.assertIn("140 分钟",second["message"])
        self.assertEqual(self.model.call_count,1)
        self.assertEqual(self.before,self.db.term("2026-1")[0])
        preview = self.send(second["options"][0])
        self.assertEqual(self.model.call_count,1)
        self.assertEqual(self.before,self.db.term("2026-1")[0])
        for p in preview["plans"]:
            self.assertEqual(p["score"]["hard"],100)
            self.assertEqual(load_day(p["rows"]),180)
            self.assertEqual(load_day([r for r in p["rows"] if r["date"]=="2026-12-27"]),140)
            self.assertTrue(all(r["date"]>="2026-12-27" for r in p["rows"]))
            validate_calendar(self.before["events"]+p["rows"])
        rows = preview["plans"][0]["rows"]
        updated = self.db.dispatch("confirm",dict(self.base,draft=preview["draft"],choice=0))
        self.assertEqual(len(updated["term"]["events"]), len(self.before["events"])+len(rows))
        self.assertEqual(updated["trials"][0]["agent"]["rounds"],3)

    def test_number_selects_next_week(self):
        res = self.send(QUESTION)
        self.assertIn("移到下周",res["options"][1])
        p = self.send("第二个")["plans"][0]
        self.assertTrue(all("2026-12-28"<=r["date"]<="2027-01-03" for r in p["rows"]))
        self.assertEqual(load_day(p["rows"]),180)

    def test_shorten_only_with_explicit_choice(self):
        self.send(QUESTION)
        p = self.send("只排140分钟吧")["plans"][0]
        self.assertEqual(load_day(p["rows"]),140)
        self.assertTrue(all(r["date"]=="2026-12-27" for r in p["rows"]))
        self.assertTrue(all(r["start"]>=1080 for r in p["rows"]))

    def test_strict_deadline(self):
        self.model.return_value=dict(PARSED,due="19:00",earliest="18:00")
        first = self.send("只能晚上复习高数三小时，可以分段，周日19点前完成")
        self.assertIn("还差 120 分钟",first["message"])
        self.assertFalse(any("下周" in opt for opt in first["options"]))
        p = self.send("第一种")["plans"][0]
        self.assertEqual(load_day(p["rows"]),60)
        self.assertEqual(p["rows"][0]["start"],1080)

    def test_non_short_followup_carries_task(self):
        self.send(QUESTION)
        self.model.return_value=dict(PARSED, minutes=100, earliest="15:00")
        self.send("改成一百分，下午三点以后")
        payload=self.model.call_args.args[1]
        self.assertEqual(payload["已识别需求"]["minutes"],180)
        self.assertEqual(payload["已识别需求"]["period"],"晚上")
        self.assertIn("上轮可选调整", payload)

    def test_foreign_or_stale_pending_token(self):
        self.send(QUESTION)
        self.pending="unknown"
        with self.assertRaises(Problem):
            self.send("可以分段")
        self.assertEqual(self.model.call_count,1)


class Constraints(TestCase):
    def setUp(self):
        self.now=datetime(2026,12,21,7,0)
        self.week=monday(self.now.date())
        self.term=seed(self.now.date())
        self.term["events"]=[]
        self.day=str(self.week)

    def task(self, **kwargs):
        return resolve(self.term,{**PARSED,"first":self.day,"last":self.day,**kwargs},self.week,self.now)

    def test_soft_period_is_not_hard(self):
        raw=dialogue.normalize(dict(PARSED, earliest="18:00",latest="22:00",block=60,
                                    separate=True,split=False),[dict(role="user",text=QUESTION)])
        self.assertEqual(raw,PARSED)
        self.term["prefs"]["late"]=1020
        task=resolve(self.term,raw,self.week,self.now)
        p=generate(self.term,task)[0]
        self.assertEqual(load_day(p["rows"]),180)
        self.assertTrue(all(e["end"]<=1020 for e in p["rows"]))

    def test_explicit_hard_boundaries(self):
        raw=dict(PARSED,earliest="18:00",latest="20:00",block=60,separate=True)
        self.assertEqual(dialogue.normalize(raw,[dict(role="user",
            text="可以分段，尽量晚上，每天最多一次，每次60分钟，必须18点以后20点前。")]),raw)
        self.assertFalse(dialogue.normalize(PARSED,[dict(role="user",text="不可以分段")])["split"])

    def test_irregular_windows_are_not_lost(self):
        self.term["events"]=[dict(date=self.day,start=527,end=610,kind="课程",title="课"),
                             dict(date=self.day,start=663,end=1320,kind="课程",title="课")]
        # 午前仅有 47 和 53 分钟，旧贪心不断选择标准片段时可能吞掉余量。
        task=self.task(minutes=100)
        plans=generate(self.term,task)
        self.assertEqual(load_day(plans[0]["rows"]),100)
        self.assertEqual(plans[0]["score"]["hard"],100)
        with self.assertRaises(NoFit) as fail:
            generate(self.term,self.task(minutes=101))
        self.assertEqual(fail.exception.maximum,100)
        with self.assertRaises(NoFit) as fail:
            generate(self.term,self.task(minutes=100,split=False))
        self.assertEqual(fail.exception.maximum,53)

    def test_split_when_it_helps(self):
        self.term["events"]=[dict(date=self.day,start=540,end=600,kind="课程",title="课")]
        with self.assertRaises(NoFit) as fail:
            one=self.task(minutes=120,latest="11:00",split=False)
            generate(self.term,one)
        choices=dialogue.options(self.term,one,fail.exception,self.week)
        self.assertEqual(choices[0]["code"],"split")
        self.assertTrue(choices[0]["task"]["split"])

    def test_fixed_duration_and_one_start_per_day(self):
        self.term["prefs"]["limit"]=140
        for overrides,minutes in [(dict(block=60),120),(dict(block=60,separate=True),60),
                                  (dict(block=60,at="09:00"),60)]:
            pieces,_=capacity(self.task(**overrides),by_date([]))
            self.assertEqual(sum(p[0] for p in pieces),minutes)

    def test_end_of_term_stops_rollover(self):
        self.term["weeks"]=(self.week-date.fromisoformat(self.term["start"])).days//7+1
        self.term["prefs"]["limit"]=15
        t=self.task(last=str(self.week+timedelta(days=6)))
        with self.assertRaises(NoFit) as failure:
            generate(self.term,t)
        choices=dialogue.options(self.term,t,failure.exception,self.week)
        self.assertEqual([o["code"] for o in choices],["reduce"])
