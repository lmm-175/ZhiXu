"""在第 20 周页面安排第 18 周考试的复习，从模型误读到最终写入的回归测试。"""
from datetime import datetime, date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from planner import deepseek, intent
from planner.domain import Problem, seed, validate_calendar
from planner.scheduler import resolve, generate, evaluate, load_day, NoFit, RecommendationError
from planner.service import Store


REQUEST = "我18周周六要考英语，在考英语之前给我安排一些复习时间，每次不要超过一个小时，让我通过考试"
WRONG = dict(action="add",title="英语复习",kind="学习安排",minutes=60,block=60,
             first="2027-01-11",last="2027-01-16",days=[6],sessions=1,split=False)
NOW = datetime(2026,12,27,0,10)
WEEK = date(2027,1,11)
GOAL = dict(action="add",goal="exam_review",title="英语复习",examWeek=18,examWeekday=6,maxSession=60)


def advice(lengths, focus=None, reason="用较长时间练习薄弱项，最后一次复盘。"):
    labels = focus or [f"重点练习 {i+1}" for i in range(len(lengths))]
    return dict(reason=reason,sessions=[dict(minutes=n,focus=f) for n,f in zip(lengths,labels)])


class ExamConversation(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        term = seed(NOW.date())
        term["history"] = ["晚上"]*4
        with patch("planner.service.seed",return_value=term):
            self.store = Store(Path(tmp.name)/"review.sqlite3")
        self.term = term
        self.request = dict(term=term["id"],rev=0,week=str(WEEK),turns=[],choice=0)
        clock = patch("planner.service.datetime",wraps=datetime)
        clock.start().now.return_value = NOW
        self.addCleanup(clock.stop)
        model = patch.object(deepseek,"complete",return_value=WRONG)
        self.model = model.start()
        self.addCleanup(model.stop)
        key = patch.object(deepseek,"read_key",return_value="")
        key.start()
        self.addCleanup(key.stop)

    def send(self, text):
        self.request["turns"].append(dict(role="user",text=text))
        result = self.store.dispatch("chat",self.request)
        self.request["turns"].append(dict(role="assistant",text=result["message"]))
        self.request["previous"] = result.get("draft") or result.get("pending")
        return result

    def check_preview(self, res, n=3, total=135, cap=60):
        self.assertIn("2027-01-02",res["message"])
        self.assertIn(f"每次最多 {cap} 分钟",res["message"])
        self.assertGreaterEqual(len(res["plans"]),2)
        for plan in res["plans"]:
            rows = plan["rows"]
            self.assertEqual(plan["score"]["failed"],[])
            self.assertEqual(len(rows), n)
            if plan["name"]=="均衡安排":
                self.assertEqual(len({e["date"] for e in rows}), n)
            if plan["name"]=="优先完成":
                self.assertLessEqual(rows[-1]["date"],res["plans"][0]["rows"][-1]["date"])
            self.assertEqual(len(plan["focus"]), n)
            self.assertEqual(load_day(rows),total)
            self.assertTrue(all(0<e["end"]-e["start"]<=cap for e in rows))
            self.assertTrue(all("2026-12-27"<=e["date"]<"2027-01-02" for e in rows))
            validate_calendar(self.term["events"]+rows)
        self.assertEqual(self.store.term(self.term["id"])[0],self.term)

    def test_wrong_week_and_single_hour(self):
        # 即便收到旧错误输出，也不能回退到固定训练量。模型有机会先问再决定。
        question = "离考试还有几天。你最近做英语卷时，哪部分最容易丢分？"
        self.model.side_effect = [WRONG,dict(question=question),
                                  dict(action="add",sameTask=True,recommendation=advice([50,40,30,20]))]
        prompt = self.send(REQUEST)
        self.assertEqual(prompt["message"],question)
        self.assertNotIn("draft",prompt)
        self.assertIn("本地校验反馈",self.model.call_args.args[1])
        with self.assertRaises(Problem):
            self.store.dispatch("confirm",dict(term=self.term["id"],rev=0,draft=prompt["pending"],choice=0))
        result = self.send("主要是阅读和翻译，听力还可以")
        self.check_preview(result,4,140)
        self.assertIn("依次为 50、40、30、20 分钟",result["message"])
        self.assertIn("第 18 周周六",result["message"])
        self.assertEqual(self.model.call_args.args[1]["教学周的周一"]["18"],"2026-12-28")
        self.assertNotIn("总时长",result["plans"][0]["score"]["checks"])
        updated = self.store.dispatch("confirm",dict(term=self.term["id"],rev=0,draft=result["draft"],choice=0))
        self.assertEqual(len(updated["term"]["events"]),len(self.term["events"])+4)
        self.assertEqual(updated["trials"][0]["agent"]["rounds"],2)
        saved = [e for e in updated["term"]["events"] if e.get("focus")]
        self.assertEqual([e["focus"] for e in saved], result["plans"][0]["focus"])

    def test_dynamic_questions_and_followup(self):
        first = "你复习到了哪里？\n最近一次模拟练习感觉如何？"
        second = "你提到写作较弱，困难集中在组织段落还是词汇？"
        self.model.side_effect = [dict(question=first,intent=GOAL),dict(question=second),
            dict(action="add",sameTask=True,recommendation=advice([35,25],["整理写作提纲","限时写一段"]))]
        self.assertEqual(self.send(REQUEST)["message"],first)
        self.assertEqual(self.send("已经复习过两次，总共三小时，写作比较弱")["message"],second)
        self.assertEqual(self.term,self.store.term(self.term["id"])[0])
        res = self.send("组织段落")
        self.check_preview(res,2,60)
        self.assertEqual(self.model.call_count,3)
        payload = self.model.call_args.args[1]
        self.assertEqual(payload["已识别需求"], dict(GOAL,kind="学习安排"))
        self.assertIn(second,str(payload["对话"]))
        self.assertTrue(payload["可用学习时间（日期、剩余总分钟、最长连续分钟）"])
        self.assertEqual(res["plans"][0]["focus"],["整理写作提纲","限时写一段"])

    def test_no_progress_gate_or_fixed_dose(self):
        self.model.return_value = dict(GOAL,recommendation=advice([25,20]))
        self.check_preview(self.send(REQUEST+"，你直接建议吧"),2,45)
        self.assertEqual(self.model.call_count,1)

    def test_questions_in_separate_chats_do_not_share_progress(self):
        self.model.return_value = dict(question="哪些章节还没看？",intent=GOAL)
        self.send(REQUEST)
        self.model.return_value = dict(question="你认为最需要练习哪一类口语题？")
        other = dict(term=self.term["id"],rev=0,week=str(WEEK),turns=[dict(role="user",text="帮我规划口语训练")])
        answer = self.store.dispatch("chat",other)
        self.assertNotEqual(answer["pending"],self.request["previous"])
        self.assertNotIn("已识别需求",self.model.call_args.args[1])
        self.assertNotIn(REQUEST,str(self.model.call_args.args[1]))

    def test_revise_quantity_without_losing_date(self):
        self.model.side_effect = [dict(GOAL,recommendation=advice([40,30])),
            dict(action="add",sameTask=True,sessions=4,recommendation=advice([40,40,30,30])),
            dict(action="add",sameTask=True,maxSession=30,recommendation=advice([30,25,25,20])),
            dict(action="add",sameTask=True,minutes=120,maxSession=40,recommendation=advice([40,30,30,20]))]
        self.send(REQUEST+"，一轮已过")
        self.request["week"] = "2026-12-28"
        self.check_preview(self.send("改成四次"),4,140)
        self.check_preview(self.send("每次最多半小时"),4,100,30)
        result = self.send("总共两小时，每次不超过40分钟")
        self.check_preview(result,4,120,40)
        self.assertEqual(self.model.call_count,4)
        self.assertIn("总时长",result["plans"][0]["score"]["checks"])

    def test_learning_plan_without_exam(self):
        self.model.return_value = dict(action="add",goal="study_plan",title="听力练习",
                                      maxSession=40,recommendation=advice([35,25,20,30]))
        result = self.send("本周给我安排几次听力练习，单次别超过40分钟")
        self.assertNotIn("考试",result["message"])
        for plan in result["plans"]:
            self.assertEqual([r["end"]-r["start"] for r in plan["rows"]],[35,25,20,30])
            self.assertTrue(all("2027-01-11"<=e["date"]<="2027-01-17" for e in plan["rows"]))

    def test_structured_goal_with_calendar_date(self):
        focus = ["自测函数","练习求导","梳理错题"]
        reason = "已过完第一轮，把主要精力留给求导练习。"
        self.model.return_value = dict(action="add",title="高数复习",goal="exam_review",
                                    examDate="2027-01-02",maxSession=35,period="晚上",
                                    recommendation=advice([20,35,15],focus,reason))
        result = self.send("元旦第二天有高数测验，我已经复习过2次，每次1小时，求导不熟，接下来单段最多35分钟")
        self.check_preview(result,3,70,35)
        self.assertIn(reason,result["message"])
        self.assertIn("平分",result["plans"][0]["reason"])
        self.assertEqual(result["plans"][0]["focus"],focus)
        self.assertEqual(self.model.call_count,1)

    def test_model_asks_for_duration(self):
        self.model.return_value = {"question":"总共想复习多长时间？"}
        result = self.send(REQUEST)
        self.assertEqual(result["message"],self.model.return_value["question"])
        self.assertNotIn("draft",result)

    def test_missing_exam_date_then_answer(self):
        self.model.side_effect = [dict(question="考试在哪一天？"),
            dict(action="add",title="英语复习",goal="exam_review",recommendation=advice([30,20]))]
        first = self.send("我快要考英语，帮我安排几次考前复习，每次别超过半小时")
        self.assertNotIn("draft",first)
        self.assertIn("哪一天",first["message"])
        self.check_preview(self.send("第十八周星期六"),2,50,30)

    def test_explicit_total_and_upper_bound(self):
        self.model.return_value = dict(GOAL,minutes=140,recommendation=advice([50,50,40]))
        result = self.send("第十八周周六考英语，复习总共140分钟，每次控制在1小时以内")
        self.check_preview(result,3,140)
        self.assertIn("总时长",result["plans"][0]["score"]["checks"])

    def test_invalid_advice_repaired_without_relaxing_limit(self):
        self.model.side_effect = [dict(GOAL,recommendation=advice([75,30])),
            dict(maxSession=120,examDate="2027-01-15",recommendation=advice([45,30,30]))]
        result = self.send(REQUEST)
        self.check_preview(result,3,105)
        self.assertEqual(self.model.call_count,2)
        self.assertIn("每次不能超过 60", self.model.call_args.args[1]["本地校验反馈"])

    def test_invalid_advice_does_not_fall_back(self):
        self.model.return_value = dict(GOAL,recommendation=advice([75,30]))
        result = self.send(REQUEST)
        self.assertEqual(self.model.call_count,2)
        self.assertNotIn("draft",result)
        self.assertIn("未改动",result["message"])
        self.assertEqual(self.term,self.store.term(self.term["id"])[0])

    def test_invalid_exam_date(self):
        for week in (15,21):
            self.request["turns"] = []
            self.request.pop("previous",None)
            res = self.send(REQUEST.replace("18周",f"{week}周"))
            self.assertNotIn("draft",res)
            self.assertIn("pending",res)
            self.assertGreaterEqual(len(res["examples"]),2)
            self.assertIn("已过" if week==15 else "考试周次",res["message"])

    def test_no_offer_to_roll_past_exam(self):
        self.model.return_value = dict(action="add", title="英语复习", goal="exam_review",examDate="2026-12-28",minutes=300)
        self.request["week"] = "2026-12-21"
        result = self.send("明天考英语，考前复习共5小时，每次不超过1个小时")
        self.assertIn("不会把复习顺延到考后",result["message"])
        self.assertFalse(result["options"])
        self.assertNotIn("draft",result)


class SessionLimits(TestCase):
    def setUp(self):
        self.term = seed(NOW.date())
        self.term["events"] = []

    def task(self, **kw):
        return resolve(self.term,dict(action="add",title="备考",**kw),WEEK,NOW)

    def test_exam_time_not_a_daily_deadline(self):
        t = self.task(goal="exam_review",examDate="2027-01-02",examTime="09:00",
                      reviewStart="2027-01-01",minutes=100,sessions=2,maxSession=60,
                      period="晚上",separate=True)
        rows = generate(self.term,t)[0]["rows"]
        self.assertGreaterEqual(rows[0]["start"],1080)
        self.assertEqual(rows[1]["date"],"2027-01-02")
        self.assertLessEqual(rows[1]["end"],540)

    def test_ordered_lengths_in_tight_windows(self):
        self.term["events"] = [dict(date=str(WEEK),start=505,end=540,kind="课程",title="课")]
        t = self.task(last=str(WEEK),latest="10:00",maxSession=60,
                      recommendation=advice([25,60],["先自测","再订正"]))
        for plan in generate(self.term,t):
            self.assertEqual([(e["start"],e["end"],e["focus"]) for e in plan["rows"]],
                              [(480,505,"先自测"),(540,600,"再订正")])
        for changed in [dict(separate=True),dict(advice=dict(t["advice"],lengths=[60,25]))]:
            with self.assertRaises(RecommendationError):
                generate(self.term,dict(t,**changed))

    def test_suggested_sequence_cannot_change_hard_conditions(self):
        for params in [dict(minutes=90),dict(sessions=4),dict(block=35),dict(maxSession=30)]:
            with self.assertRaises(RecommendationError):
                self.task(recommendation=advice([30,40]),**params)

    def test_fixed_and_capped_are_distinct(self):
        with self.assertRaises(Problem):
            self.task(minutes=140,block=60)
        with self.assertRaises(Problem):
            self.task(minutes=140,maxSession=60,sessions=2)
        fixed = self.task(sessions=4,block=35)
        self.assertEqual(fixed["minutes"],140)
        t = self.task(minutes=140,maxSession=60)
        for plan in generate(self.term,t):
            self.assertEqual(load_day(plan["rows"]),140)
            self.assertTrue(all(r["end"]-r["start"]<=60 for r in plan["rows"]))
        rows = [dict(t["template"],start=480,end=620)]
        self.assertIn("单次上限",evaluate(t,[],rows,"add")["failed"])

    def test_irregular_gaps_and_fallback_obey_cap(self):
        self.term["events"] = [dict(date=str(WEEK),start=553,end=599,kind="课程",title="课")]
        t = self.task(minutes=100,last=str(WEEK),latest="10:26",maxSession=40)
        for p in generate(self.term,t):
            self.assertEqual(sorted(e["end"]-e["start"] for e in p["rows"]),[27,33,40])
        with self.assertRaises(NoFit) as failure:
            generate(self.term,dict(t,separate=True))
        self.assertEqual(failure.exception.maximum,40)

    def test_consultations_and_existing_events(self):
        for raw in (dict(answer="还有空档"),dict(cancel=True),dict(action="delete"),dict(action="move")):
            self.assertEqual(raw,intent.reconcile(raw,[dict(role="user",text=REQUEST)],None))
