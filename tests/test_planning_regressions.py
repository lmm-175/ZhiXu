"""Guardrails for live preferences, time parsing and experiment history. Offline only."""
import unittest
from datetime import datetime

from planner.domain import iso, new_term, validate_prefs, Problem
from planner.intent import explicit_limits, stated_range, canonical_dates
from planner.scheduler import generate,resolve,soft_tests


class PlanningRegressions(unittest.TestCase):
    def setUp(self):
        self.term=new_term(2026,1,"2026-09-07",17)
        self.now=datetime(2026,9,7,7)
        self.day="2026-09-08"
        self.term["events"]=[dict(id="course",title="实验",kind="课程",place="A",date=self.day,start=840,end=935)]

    def test_flags_and_margins(self):
        p=validate_prefs(dict(self.term["prefs"],wellbeing=True))
        self.term["prefs"]=p
        t=resolve(self.term,dict(action="add",title="复习",minutes=60,first=self.day,last=self.day,
                  period="下午",earliest="12:00",latest="18:00"),iso(self.term["start"]),self.now)
        plan=generate(self.term,t)[0]
        self.assertEqual(plan["score"]["soft"],100)
        row=plan["rows"][0]
        self.assertGreaterEqual(row["start"],945)
        self.assertTrue(soft_tests(row,t,[row])["保留午休"])
        full=[dict(row,start=100,end=400),row]
        self.assertTrue(soft_tests(row,t,full)["当日负荷"])
        full[0]["end"]+=1
        self.assertFalse(soft_tests(row,t,full)["当日负荷"])

    def test_normalize_only_explicit_session_fields(self):
        raw=dict(action="add",minutes=40,split=False,at="11:00")
        r=explicit_limits(self.term,raw,"分三次，每次固定40分钟，合计120分钟。每天最多一次。只能在11:00至16:00之间完成。")
        self.assertEqual((r["sessions"],r["minutes"],r["block"],r["split"],r["separate"]),(3,120,40,True,True))
        self.assertNotIn("at",r)
        with self.assertRaises(Problem):
            explicit_limits(self.term,raw,"分三次，每次固定40分钟，一共150分钟。")
        self.assertEqual(explicit_limits(self.term,raw,"每次最多40分钟，先从11:00开始。"),raw)

    def test_buffer_lower_bound_preserves_a_real_start(self):
        raw=dict(action="add",at="09:00",minutes=25)
        r=explicit_limits(self.term,raw,"2026-09-08 连续45分钟，最早09:00开始，14:00开始的「实验」之前必须预留25分钟转场。")
        self.assertEqual((r["earliest"],r["minutes"],r["beforeEvent"],r["bufferMinutes"]),("09:00",45,"course",25))
        self.assertNotIn("at",r)
        result=explicit_limits(self.term,dict(raw,at="10:00"),"最早09:00开始，但最后定在10:00。")
        self.assertEqual(result["at"],"10:00")

    def test_conflicting_date_stays_invalid(self):
        raw=dict(first="2026-10-01",last="2026-10-04",date="2026-10-01")
        text="2026-10-01至2026-10-04"
        self.assertNotIn("date",stated_range(raw,text))
        with self.assertRaises(Problem):
            canonical_dates(stated_range(dict(raw,date="2026-10-02"),text))
