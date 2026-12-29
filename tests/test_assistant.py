"""模拟 DeepSeek 的不同判断，验证对话上限、冲突协商和真实写入。"""
import json
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from planner.domain import Problem, seed, validate_calendar, hm
from planner.service import Store
from planner.transfer import dump_csv

NOW = datetime(2026,12,27,9,30)
SAT = "2027-01-02"
FRI = "2027-01-01"
MEETING = dict(action="add",title="生物会议",kind="集体活动",first=FRI,last=FRI,
               at="08:00",minutes=120,timeMode="hard",dateMode="hard")
REQUEST = "我周五上午八点必须去参加一个很重要的生物会议，要两个小时，英语课我可以请假，你调整一下课表"
REPLACE = "英语课请假，直接取消，改成生物会议"
SINGLE_DAY = dict(action="add",title="生物会议",kind="集体活动",date=FRI,at="08:00",minutes=120,
                  timeMode="hard",dateMode="hard")
BALL = dict(action="add",title="打球",kind="个人生活",first=SAT,last=SAT,at="11:00",
            minutes=60,dateMode="soft",timeMode="soft",constraintReason="目前只是个人意愿，时间可以商量。")
MATH = dict(BALL,title="线性代数",kind="课程",dateMode="hard",timeMode="hard",
            constraintReason="学校已确定上课时刻。")
UNCLEAR = dict(question="这次打算练多久？",examples=["只练半小时","练满一小时"],
               intent=dict(action="add",title="打球",kind="个人生活",first=SAT,last=SAT,
                           at="11:00",timeMode="soft",dateMode="hard"))


class AssistantFlow(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.term = seed(NOW.date())
        self.path = Path(tmp.name)/"session.sqlite3"
        self.args = dict(term=self.term["id"],rev=0)
        self.previous = None
        self.fixed = next(e for e in self.term["events"] if e["date"]==SAT and e["start"]==600)
        self.english = next(e for e in self.term["events"] if e["date"]==FRI and e["start"]==480)
        for key,value in [("planner.service.datetime",dict(wraps=datetime)),
                          ("planner.deepseek.read_key",dict(return_value="")),
                          ("planner.deepseek.complete",dict(return_value=BALL))]:
            active = patch(key,**value)
            obj = active.start()
            self.addCleanup(active.stop)
            if key.endswith("datetime"):
                self.clock = obj.now
                obj.now.return_value = NOW
        self.model = obj

    def send(self,text,choice=0):
        if not hasattr(self,"store"):
            with patch("planner.service.seed",return_value=self.term):
                self.store = Store(self.path)
        result = self.store.dispatch("chat",dict(self.args,week="2026-12-28",message=text,
                                  previous=self.previous,choice=choice,asked=0))
        self.previous = result.get("draft") or result.get("pending")
        return result

    def confirm(self,choice=0):
        return self.store.dispatch("confirm",dict(self.args,draft=self.previous,choice=choice))

    def test_edit_only_specified_fields(self):
        for change,day,start,end in [
            (dict(place="线上"),FRI,480,580),(dict(title="英语精读"),FRI,480,580),
            (dict(minutes=45),FRI,480,525),(dict(date=SAT),SAT,480,580),
            (dict(at="14:00"),FRI,840,940)]:
            with self.subTest(change=change):
                self.previous = None
                self.model.return_value = dict(action="move",target=self.english["id"],**change)
                result = self.send("只改这一项")
                for plan in result["plans"]:
                    self.assertEqual(plan["rows"],[dict(self.english,date=day,start=start,end=end,
                        **{k:v for k,v in change.items() if k in ("place","title")})])

    def test_expiry_after_preview_is_atomic(self):
        self.meeting_conflict()
        self.send(REPLACE)
        for when in [datetime(2027,1,1,8,0,1),datetime(2027,1,2,0,0)]:
            self.clock.return_value = when
            with self.assertRaisesRegex(Problem,"已过期"):
                self.confirm()
            self.assertEqual(self.store.term(self.term["id"]),(self.term,0))
            self.assertEqual(self.store.state(self.term["id"])["trials"],[])

    def test_relocated_event_expired_before_main_event(self):
        self.meeting_conflict()
        self.model.return_value = dict(action="move",target=self.english["id"],date=FRI,at="06:00")
        self.assertIn("draft",self.send("英语提前至六点"))
        self.clock.return_value = datetime(2027,1,1,7)
        with self.assertRaisesRegex(Problem,"已过期"):
            self.confirm()
        self.assertEqual(self.store.term(self.term["id"]),(self.term,0))

    def test_original_course_started_after_preview(self):
        self.model.return_value = dict(action="move",target=self.english["id"],at="14:00")
        self.assertIn("draft",self.send("把英语课挪到下午两点"))
        self.clock.return_value = datetime(2027,1,1,9)
        with self.assertRaisesRegex(Problem,"已过期"):
            self.confirm()
        self.assertEqual(self.store.term(self.term["id"]),(self.term,0))

    def double_conflict(self):
        self.model.return_value = dict(MEETING,minutes=240)
        question = self.send("周五上午八点到十二点安排生物会议")
        self.assertIn("高等数学",question["message"])
        self.assertIn("大学英语",question["message"])
        self.assertTrue(question["conflict"])
        self.assertNotIn("draft",question)
        self.math = next(e for e in self.term["events"] if e["date"]==FRI and e["start"]==600)
        return question["examples"]

    def test_move_all_conflicts(self):
        move,_ = self.double_conflict()
        result = self.send(move)
        self.assertEqual(self.model.call_count,1)
        self.assertEqual(self.store.term(self.term["id"]),(self.term,0))
        edits = result["plans"][0]["adjustments"]
        self.assertEqual([c["before"] for c in edits],[self.english,self.math])
        saved = self.confirm()["term"]["events"]
        self.assertEqual(validate_calendar(saved),saved)
        for change in edits:
            self.assertIn(change["after"],saved)
            self.assertEqual(change["after"]["id"],change["before"]["id"])
            self.assertEqual(change["after"]["end"]-change["after"]["start"],100)

    def test_delete_all_conflicts_only_for_this_occurrence(self):
        _,delete = self.double_conflict()
        self.send(delete)
        saved = self.confirm()["term"]["events"]
        self.assertEqual([e for e in saved if e["title"]!="生物会议"],
                         [e for e in self.term["events"] if e not in (self.english,self.math)])

    def test_forbid_missing_duplicate_unrelated_or_unauthorized_batch(self):
        self.double_conflict()
        for ids,msg in [([self.english],"删除这次英语"),([self.math]*2,"删除两项"),
                        ([self.math,self.fixed],"删除这两项"),([self.math,self.english],"可以请假吗？")]:
            self.model.return_value = dict(adjustments=[dict(action="delete",id=e["id"]) for e in ids])
            q = self.send(msg)
            self.assertNotIn("draft",q)
        self.assertEqual(self.store.term(self.term["id"]),(self.term,0))

    def compare(self,changes):
        saved = self.confirm()
        trial = saved["trials"][0]
        row, = trial["agent"]["rows"]
        args = dict(self.args,rev=1,id=trial["id"])
        manual = dict(args,csv=dump_csv([row]).decode("utf-8-sig"),action="add",edits=1)
        incomplete = self.store.dispatch("manual",manual)["trials"][0]["manual"]
        self.assertIn("联动操作与目标",incomplete["score"]["failed"])
        self.assertLess(incomplete["score"]["hard"],100)
        self.store.dispatch("manual",dict(manual,adjustments=changes))
        self.model.return_value = dict(action="add",rows=[dict(row,start=hm(row["start"]),end=hm(row["end"]))],
                                       adjustments=changes)
        report = self.store.dispatch("direct",args)["trials"][0]
        self.assertEqual(report["scoringVersion"],2)
        for key in ("direct","manual","agent"):
            self.assertEqual(report[key]["score"]["hard"],100)
            self.assertEqual(report[key]["score"],report["agent"]["score"])
        self.assertEqual(self.store.term(self.term["id"]),(saved["term"],1))
        exported = self.store.report(self.term["id"]).decode("utf-8-sig")
        self.assertIn("首案可用",exported)
        self.assertIn("硬约束(%)",exported)
        self.assertIn("软偏好(%)",exported)
        self.assertIn("交互轮次",exported)
        self.assertIn("步骤",exported)
        self.assertNotIn("修改次数",exported)

    def test_same_scoring_for_single_delete_and_add(self):
        self.meeting_conflict()
        self.send(REPLACE)
        self.compare([dict(action="delete",id=self.english["id"])])

    def test_same_scoring_for_mixed_conflicts(self):
        self.double_conflict()
        changes = [dict(action="delete",id=self.english["id"]),
                   dict(action="move",id=self.math["id"],date=FRI,at="14:00")]
        self.model.return_value = dict(adjustments=changes)
        plan = self.send("英语课取消，高数改到下午两点")["plans"][0]
        self.assertIsNone(plan["adjustments"][0]["after"])
        self.assertEqual(plan["adjustments"][1]["after"]["start"],840)
        self.compare(changes)
        manual = dict(self.args,rev=1,id=self.previous,action="add",edits=2,
                      csv=dump_csv(plan["rows"]).decode("utf-8-sig"),
                      adjustments=[changes[0],dict(changes[1],at="12:10")])
        report = self.store.dispatch("manual",manual)["trials"][0]
        self.assertEqual(report["manual"]["score"]["failed"],["联动操作与目标"])

    def meeting_conflict(self):
        self.model.return_value = MEETING
        q = self.send(REQUEST)
        self.assertTrue(q["conflict"])
        self.assertIn("大学英语",q["message"])
        self.assertIn("取消这次",q["examples"][0])
        self.assertIn("另找时间",q["examples"][1])
        self.assertNotIn("draft",q)
        return q

    def test_screenshot_cancel_only_friday_english_and_add_meeting(self):
        self.meeting_conflict()
        self.model.return_value = dict(answer="已确认。两项操作需要分别提交。")
        result = self.send("2027-01-01，英语课直接取消",None)
        self.assertEqual(self.model.call_count,1)
        self.assertEqual(result["stage"],"preview")
        plan, = result["plans"]
        self.assertEqual(plan["removal"],self.english)
        self.assertIn("大学英语",plan["reason"])
        meeting, = plan["rows"]
        self.assertEqual((meeting["title"],meeting["date"],meeting["start"],meeting["end"]),
                         ("生物会议",FRI,480,600))
        self.assertEqual(self.store.term(self.term["id"]),(self.term,0))
        saved = self.confirm()
        events = saved["term"]["events"]
        self.assertEqual(saved["rev"],1)
        self.assertEqual(events,validate_calendar([e for e in self.term["events"] if e!=self.english]+[meeting]))
        self.assertEqual(saved["trials"][0]["agent"]["removal"],self.english)
        self.assertIn("同时删除本次",saved["trials"][0]["rules"])
        with self.assertRaises(Problem):
            self.confirm()

    def test_actual_single_date_contract_recognizes_fri_and_keeps_other_days(self):
        self.model.return_value = dict(SINGLE_DAY,removeConflict=self.english["id"])
        q = self.send(REQUEST)
        self.assertIn("大学英语",q["message"])
        self.assertEqual(q["constraints"][0]["label"],"固定日期 01-01")
        self.assertNotIn("draft",q)
        self.model.side_effect = AssertionError("明确的冲突短答无需再调用模型")
        result = self.send(REPLACE,None)
        self.assertEqual(result["stage"],"preview")
        self.assertEqual(result["asked"],1)
        plan, = result["plans"]
        new, = plan["rows"]
        self.assertEqual(plan["removal"],self.english)
        self.assertEqual((new["date"],new["start"],new["end"]),(FRI,480,600))
        self.assertEqual(self.confirm()["term"]["events"],
                         validate_calendar([e for e in self.term["events"] if e!=self.english]+[new]))

    def test_model_single_date_in_followup_and_question(self):
        self.model.return_value = dict(question="原来的课程如何处理？",intent=SINGLE_DAY)
        q = self.send(REQUEST)
        self.assertTrue(q["conflict"])
        self.model.return_value = dict(SINGLE_DAY,sameTask=True,removeConflict=self.english["id"])
        preview = self.send("这次有冲突的课删掉，会议照常",None)
        self.assertEqual(preview["plans"][0]["removal"],self.english)
        self.assertEqual(preview["plans"][0]["rows"][0]["date"],FRI)

    def test_old_unresolved_draft_restores_conflict_without_extra_call(self):
        self.meeting_conflict()
        with self.store.db() as db:
            doc = json.loads(db.execute("SELECT doc FROM drafts WHERE id=?",(self.previous,)).fetchone()[0])
            doc.update(version=8,asked=2,raw=dict(SINGLE_DAY,sameTask=True,removeConflict=self.english["id"]),
                       alternatives=[],task=None,conflicts=[],edits=[])
            doc["turns"] += [dict(role="user",text=REPLACE),
                             dict(role="assistant",text="没有匹配的冲突，原日程未改动。请核对日期和名称。")]
            db.execute("UPDATE drafts SET doc=? WHERE id=?",(json.dumps(doc),self.previous))
        self.model.side_effect = AssertionError("恢复旧草稿应直接核对课表")
        result = self.send(REPLACE,None)
        self.assertEqual(result["asked"],2)
        self.assertEqual(result["stage"],"preview")
        self.assertEqual(result["plans"][0]["removal"],self.english)
        self.assertEqual(self.store.term(self.term["id"]),(self.term,0))

    def test_date_in_followup_replaces_both_old_boundaries(self):
        self.meeting_conflict()
        self.model.return_value = dict(sameTask=True,date=SAT)
        result = self.send("改成周六同一时段，不取消英语课",None)
        self.assertEqual(result["constraints"][0]["label"],"固定日期 01-02")
        self.assertTrue(all(p["rows"][0]["date"]==SAT and "removal" not in p for p in result["plans"]))

    def test_single_date_relocation_does_not_change_meeting_day(self):
        self.meeting_conflict()
        self.model.return_value = dict(action="move",target=self.english["id"],date=SAT,at="08:00")
        result = self.send("英语课挪到周六早上八点",None)
        plan = result["plans"][0]
        self.assertEqual(plan["relocation"]["after"]["date"],SAT)
        self.assertEqual(plan["rows"][0]["date"],FRI)

    def test_single_date_soft_and_hard_still_differ(self):
        self.model.return_value = dict(SINGLE_DAY,dateMode="soft")
        q = self.send("尽量在周五八点安排会议")
        self.assertEqual(q["constraints"][0],dict(hard=False,label="偏好日期 01-01"))
        self.assertTrue(any("另一天" in o for o in q["options"]))

    def test_cancel_button_discard_preserves_original(self):
        q = self.meeting_conflict()
        preview = self.send(q["examples"][0])
        self.assertEqual(preview["plans"][0]["removal"],self.english)
        self.store.dispatch("discard",dict(self.args,draft=preview["draft"]))
        with self.assertRaises(Problem):
            self.confirm()
        self.assertEqual(self.store.term(self.term["id"]),(self.term,0))

    def test_model_can_link_two_edits_in_one_message(self):
        self.model.return_value = dict(MEETING,removeConflict=self.english["id"])
        result = self.send("周五八点到十点安排生物会议，删掉冲突的大学英语。")
        self.assertEqual(result["plans"][0]["removal"],self.english)
        self.assertEqual(result["plans"][0]["rows"][0]["title"],"生物会议")

    def test_leave_is_not_consent_to_remove_even_when_model_assumes_it(self):
        self.model.return_value = dict(MEETING,removeConflict=self.english["id"])
        q = self.send(REQUEST)
        self.assertTrue(q["conflict"])
        self.assertNotIn("draft",q)
        self.model.return_value = dict(action="delete",target=self.english["id"])
        for text in ("不要取消英语课","2027-01-08，英语课直接取消"):
            q = self.send(text)
            self.assertNotIn("draft",q)
        preview = self.send("第二个")
        self.assertIn("relocation",preview["plans"][0])
        self.assertNotIn("removal",preview["plans"][0])

    def test_replace_pending_removal_with_move_keeps_the_meeting(self):
        q = self.meeting_conflict()
        first = self.send(q["examples"][0])
        self.model.return_value = dict(action="move",target=self.english["id"],first=FRI,at="14:00")
        preview = self.send("先别删，改到下午两点",None)
        plan = preview["plans"][0]
        self.assertNotIn("removal",plan)
        self.assertEqual(plan["relocation"]["after"]["start"],840)
        self.assertEqual(plan["rows"][0]["title"],"生物会议")
        with self.assertRaises(Problem):
            self.store.dispatch("confirm",dict(self.args,draft=first["draft"],choice=0))

    def test_link_model_delete_to_prior_request_and_validate_target(self):
        self.meeting_conflict()
        self.model.return_value = dict(action="delete",target=self.fixed["id"])
        refused = self.send("把挡着的那门课删了")
        self.assertNotIn("draft",refused)
        self.assertIn("不符",refused["message"])
        self.model.return_value = dict(action="delete",target=self.english["id"])
        preview = self.send("我确认把当天冲突的课删掉")
        self.assertIn("当前冲突",self.model.call_args.args[1])
        self.assertEqual(preview["plans"][0]["removal"],self.english)
        self.assertEqual(preview["plans"][0]["rows"][0]["title"],"生物会议")

    def test_cannot_remove_unrelated_or_multiple_events(self):
        self.model.return_value = dict(MEETING,removeConflict=self.fixed["id"])
        self.assertNotIn("draft",self.send("取消另一节课"))
        self.model.return_value = dict(MEETING,minutes=200,removeConflict=self.english["id"])
        q = self.send("会议改为200分钟，删除这次英语课")
        self.assertIn("高等数学",q["message"])
        self.assertNotIn("draft",q)
        self.assertEqual(self.store.term(self.term["id"]),(self.term,0))

    def test_course_reschedule_button_is_actionable_and_preserves_duration(self):
        q = self.meeting_conflict()
        result = self.send(q["examples"][1])
        self.assertEqual(self.model.call_count,1)
        self.assertGreaterEqual(len(result["plans"]),1)
        for plan in result["plans"]:
            self.assertEqual(plan["relocation"]["before"],self.english)
            after = plan["relocation"]["after"]
            self.assertEqual(after["id"],self.english["id"])
            self.assertEqual(after["end"]-after["start"],100)
            self.assertGreaterEqual(after["start"],700)
            self.assertEqual(plan["rows"][0]["start"],480)
        saved = self.confirm()
        self.assertIn(result["plans"][0]["relocation"]["after"],saved["term"]["events"])
        self.assertNotIn(self.english,saved["term"]["events"])
        validate_calendar(saved["term"]["events"])

    def test_course_change_to_busy_slot_then_valid_custom_time(self):
        self.meeting_conflict()
        self.model.return_value = dict(action="move",target=self.english["id"],first=FRI,at="10:00")
        blocked = self.send("英语挪到周五十点",None)
        self.assertIn("高等数学",blocked["message"])
        self.assertNotIn("draft",blocked)
        self.model.return_value = dict(action="move",target=self.english["id"],first=FRI,at="14:00")
        plan = self.send("那把英语课挪到十四点",None)["plans"][0]
        self.assertEqual(plan["relocation"]["after"]["start"],840)
        self.assertEqual(plan["rows"][0]["title"],"生物会议")

    def test_canned_answer_cannot_claim_save_or_loop_forever(self):
        self.meeting_conflict()
        self.model.return_value = dict(answer="已确认，两项操作需要分别提交。")
        for n in range(4):
            q = self.send("请按上面的要求安排")
            self.assertEqual(q["asked"],n+2)
            self.assertNotIn("已确认",q["message"])
        decision = self.send("请继续")
        self.assertEqual(decision["stage"],"decision")
        self.assertEqual(decision["asked"],5)
        result = self.send(decision["examples"][0])
        self.assertEqual(result["plans"][0]["removal"],self.english)
        self.assertEqual(self.store.term(self.term["id"]),(self.term,0))

    def test_conflict_buttons_survive_model_question_after_limit(self):
        self.meeting_conflict()
        self.model.return_value = dict(question="如何处理？")
        for _ in range(5):
            result = self.send("还在考虑")
        self.assertEqual(result["stage"],"decision")
        self.assertEqual(result["asked"],5)
        preview = self.send(result["examples"][0])
        self.assertEqual(preview["plans"][0]["removal"],self.english)

    def test_calendar_change_invalidates_the_whole_replacement(self):
        q = self.meeting_conflict()
        self.send(q["examples"][0])
        with self.store.db() as db:
            self.store.write(db,dict(self.term,events=[e for e in self.term["events"] if e!=self.fixed]),0)
        self.args["rev"] = 1
        with self.assertRaises(Problem):
            self.confirm()
        saved,rev = self.store.term(self.term["id"])
        self.assertEqual(rev,1)
        self.assertIn(self.english,saved["events"])
        self.assertFalse(any(e["title"]=="生物会议" for e in saved["events"]))

    def test_standalone_delete_and_move_have_previews(self):
        self.model.return_value = dict(action="move",target=self.english["id"],first=FRI,last=FRI,at="14:00")
        preview = self.send("把周五大学英语改到下午两点")
        self.assertEqual(preview["old"],self.english)
        self.assertEqual(preview["plans"][0]["rows"][0]["start"],840)
        self.model.return_value = dict(action="delete",target=self.english["id"])
        deletion = self.send("还是取消这次大学英语")
        self.assertEqual(deletion["action"],"delete")
        self.assertEqual(deletion["old"],self.english)
        self.assertEqual(self.confirm()["term"]["events"],[e for e in self.term["events"] if e!=self.english])

    def test_soft_conflict_is_not_silently_moved(self):
        question = self.send("周六早上十一点想打球一小时")
        self.assertEqual(question["stage"],"question")
        self.assertIn("本周复盘",question["message"])
        self.assertIn("11:00",question["message"])
        self.assertFalse(question["constraints"][-1]["hard"])
        self.assertGreaterEqual(len(question["options"]),2)
        self.assertEqual(self.store.term(self.term["id"])[0],self.term)
        with self.assertRaises(Problem):
            self.confirm()
        preview = self.send(question["options"][0])
        self.assertEqual(self.model.call_count,1)
        plan = preview["plans"][0]
        self.assertNotEqual(plan["rows"][0]["start"],660)
        self.assertIn("偏好",preview["message"])
        self.assertTrue(plan["reason"])
        self.assertEqual(plan["score"]["hard"],100)
        updated = self.confirm()["term"]
        self.assertIn(self.fixed,updated["events"])
        validate_calendar(updated["events"])

    def test_hard_conflict_previews_both_and_commits_atomically(self):
        self.model.return_value = MATH
        q = self.send("周六上午十一点要上线性代数，时长一小时")
        self.assertTrue(q["constraints"][-1]["hard"])
        self.assertGreaterEqual(len(q["options"]),2)
        preview = self.send(q["options"][0])
        plan = preview["plans"][0]
        self.assertEqual(plan["rows"][0]["start"],660)
        self.assertEqual(plan["relocation"]["before"],self.fixed)
        self.assertEqual(self.store.term(self.term["id"])[0],self.term)
        saved = self.confirm()
        events = saved["term"]["events"]
        self.assertIn(plan["relocation"]["after"],events)
        self.assertNotIn(self.fixed,events)
        self.assertIn(plan["rows"][0],events)
        self.assertEqual(len(events),len(self.term["events"])+1)
        validate_calendar(events)
        self.assertIn("同时移动",saved["trials"][0]["rules"])

    def test_model_can_make_the_same_sport_time_fixed(self):
        self.model.return_value = dict(BALL,timeMode="hard",dateMode="hard",constraintReason="已预约场地。")
        result = self.send("我想打球，但场地已预约在周六十一点，不能改时间")
        self.assertTrue(result["constraints"][-1]["hard"])
        self.assertTrue(all("本周复盘" in s for s in result["options"]))
        self.assertNotIn("draft",result)

    def test_missing_duration_still_exposes_conflict_and_keeps_soft_time(self):
        self.model.return_value = UNCLEAR
        q = self.send("周六早上十一点想打球")
        self.assertIn("本周复盘",q["message"])
        self.assertTrue(q["conflict"])
        self.assertEqual(q["examples"],UNCLEAR["examples"])
        self.model.return_value = dict(sameTask=True,minutes=30)
        continued = self.send(q["examples"][0])
        self.assertEqual(continued["asked"],2)
        self.assertGreaterEqual(len(continued["options"]),2)
        self.assertFalse(continued["constraints"][-1]["hard"])

    def test_reject_invalidates_draft_without_a_calendar_write(self):
        self.term["events"] = []
        result = self.send("周六上午打球")
        self.assertEqual(result["plans"][0]["rows"][0]["date"],SAT)
        self.store.dispatch("discard",dict(self.args,draft=self.previous))
        with self.assertRaises(Problem):
            self.confirm()
        self.assertEqual(self.store.term(self.term["id"]),(self.term,0))

    def test_model_proposals_cannot_change_hard_times(self):
        self.term["events"] = []
        raw = dict(UNCLEAR["intent"],timeMode="hard")
        self.model.return_value = dict(UNCLEAR,intent=raw)
        for _ in range(5):
            self.send("还在考虑")
        self.model.return_value = dict(intent=raw,proposals=[
            dict(assumptions=dict(minutes=45,at="15:00"),reason="短时热身。"),
            dict(assumptions=dict(minutes=90,at="16:00"),reason="充分训练。")])
        result = self.send("帮我推荐")
        self.assertEqual(result["asked"],5)
        self.assertGreaterEqual(len(result["plans"]),2)
        self.assertTrue(all(p["rows"][0]["start"]==660 for p in result["plans"]))
        self.assertEqual([p["rows"][0]["end"] for p in result["plans"][:2]],[705,750])
        saved = self.confirm(1)
        self.assertIn("90 分钟",saved["trials"][0]["rules"])

    def test_custom_response_moves_one_old_event(self):
        self.model.return_value = MATH
        self.send("周六十一点要上课")
        self.model.return_value = dict(action="add",sameTask=True,relocate=dict(id=self.fixed["id"],at="17:00"))
        result = self.send("把本周复盘改到周六下午五点",None)
        self.assertEqual(result["plans"][0]["relocation"]["after"]["start"],1020)
        self.assertEqual(result["plans"][0]["rows"][0]["start"],660)

    def test_five_questions_then_solutions_even_if_model_keeps_asking(self):
        self.term["events"] = []
        self.model.return_value = UNCLEAR
        for i in range(5):
            q = self.send("帮忙安排" if i==0 else "我还没有想好")
            self.assertEqual(q["asked"],i+1)
            self.assertEqual(q["examples"],UNCLEAR["examples"])
            self.assertNotIn("draft",q)
        result = self.send("按照已有信息推荐吧")
        self.assertEqual(result["asked"],5)
        self.assertEqual(result["stage"],"preview")
        self.assertEqual(self.model.call_args.args[1]["剩余追问次数"],0)
        self.assertGreaterEqual(len(result["plans"]),2)
        self.assertTrue(all(p["reason"] for p in result["plans"]))
        self.assertEqual(self.store.term(self.term["id"])[0],self.term)
        revised = self.send("我还想再补充",None)
        self.assertIn("补充要求",self.model.call_args.args[1])
        self.assertEqual(revised["asked"],5)
        self.assertEqual(revised["stage"],"preview")
        saved = self.confirm(1)
        self.assertEqual(saved["trials"][0]["agent"]["rows"],revised["plans"][1]["rows"])
        self.assertEqual(saved["trials"][0]["agent"]["rounds"],7)

    def test_after_five_custom_detail_updates_constraints_without_new_question(self):
        self.term["events"] = []
        self.model.return_value = UNCLEAR
        for _ in range(5):
            self.send("还没确定")
        old = self.send("先看看建议")
        self.model.return_value = dict(action="add",sameTask=True,at="16:00",timeMode="hard",minutes=45)
        revised = self.send("我补充一下，周六只能16点，45分钟",None)
        self.assertEqual(revised["stage"],"preview")
        self.assertEqual(revised["asked"],5)
        self.assertEqual(self.model.call_args.args[1]["剩余追问次数"],0)
        self.assertTrue(revised["plans"])
        for plan in revised["plans"]:
            self.assertTrue(plan["reason"])
            row = plan["rows"][0]
            self.assertEqual((row["date"],row["start"],row["end"]),(SAT,960,1005))
        self.assertNotEqual(old["draft"],revised["draft"])
        with self.assertRaises(Problem):
            self.store.dispatch("confirm",dict(self.args,draft=old["draft"],choice=0))
        self.assertEqual(self.store.term(self.term["id"])[0],self.term)

    def test_free_text_cannot_bypass_five_questions(self):
        self.term["events"] = []
        self.model.return_value = dict(answer="大约想练多久？可以说一个范围。",intent=UNCLEAR["intent"])
        for i in range(5):
            q = self.send("暂时不清楚")
            self.assertEqual(q["asked"],i+1)
            self.assertGreaterEqual(len(q["examples"]),2)
        self.model.return_value = dict(answer="请再给我一个大致时长。")
        result = self.send("按你建议的来")
        self.assertEqual(result["stage"],"preview")
        self.assertGreaterEqual(len(result["plans"]),2)
        self.assertNotIn("请再给我",result["message"])
        self.assertEqual(result["asked"],5)

    def test_early_model_proposals_still_require_conflict_negotiation(self):
        self.model.return_value = dict(intent=BALL,proposals=[dict(assumptions={})])
        q = self.send("周六11点想打球一小时，给我几个方案")
        self.assertTrue(q["conflict"])
        self.assertIn("本周复盘",q["message"])
        self.assertGreaterEqual(len(q["options"]),2)
        self.assertNotIn("draft",q)

    def test_fixed_course_conflict_never_overwrites_or_sixth_question(self):
        self.fixed["kind"] = "课程"
        self.model.return_value = MATH
        for n in range(5):
            q = self.send("两个时间都不能变")
            self.assertTrue(q["conflict"])
            self.assertGreaterEqual(len(q["examples"]),2)
        result = self.send("仍然不能改时间")
        self.assertEqual(result["stage"],"decision")
        self.assertGreaterEqual(len(result["routes"]),2)
        self.assertTrue(all(r["reason"] for r in result["routes"]))
        with self.assertRaises(Problem):
            self.confirm()
        self.assertEqual(self.store.term(self.term["id"])[0],self.term)

    def test_missing_intent_after_five_offers_real_free_windows_only(self):
        self.model.return_value = dict(question="还想怎么安排？")
        for i in range(5):
            self.assertEqual(self.send("暂时不确定")["asked"],i+1)
        result = self.send("先看看时间")
        self.assertEqual(result["stage"],"decision")
        self.assertEqual(len(result["routes"]),2)
        self.assertTrue(all("–" in item["label"] and item["reason"] for item in result["routes"]))
        self.assertNotIn("draft",result)
        self.assertEqual(self.store.term(self.term["id"])[0],self.term)

    def test_more_information_generates_new_draft_without_selecting_previous(self):
        self.term["events"] = []
        first = self.send("想打球")
        self.assertEqual(first["plans"][0]["rows"][0]["start"],660)
        self.model.return_value = dict(action="add",sameTask=True,at="16:00",timeMode="hard")
        changed = self.send("只能下午四点开始",None)
        self.assertFalse(any(p["选中"] for p in self.model.call_args.args[1]["备选方案"]))
        self.assertTrue(all(p["rows"][0]["start"]==960 for p in changed["plans"]))
        with self.assertRaises(Problem):
            self.store.dispatch("confirm",dict(self.args,draft=first["draft"],choice=0))
        self.assertEqual(self.store.term(self.term["id"])[0],self.term)
