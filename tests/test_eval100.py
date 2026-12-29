"""Offline coverage for the batch evaluator. No API key or production fixture."""
from collections import Counter
import csv
from datetime import datetime, timedelta
import io
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from planner import deepseek
from planner.changes import assess
from planner.domain import iso, new_term, validate_event
from planner.service import Store, encode
from scripts.eval100.__main__ import backup_database, committed, http_report, insert_completed, verify_originals
from scripts.eval100.runner import EXCEL, GROUPS, execute
from scripts.eval100.tasks import digest, distribution, make_tasks, probes_for


def fixture():
    term = new_term(2026,1,"2026-08-31",20)
    for n in range(20):
        for offset,start in ((1,480),(2,850),(3,1080),(5,600)):
            day = iso(term["start"])+timedelta(days=n*7+offset)
            term["events"].append(validate_event(term,dict(date=str(day),start=start,end=start+90,
                                  title=f"课程{offset}",kind="课程"),f"week-{n}-day-{offset}"))
    return term


class BatchEvaluation(unittest.TestCase):
    def test_seeded_distribution_conflicts_deduplication_and_time(self):
        term = fixture()
        tasks = make_tasks(term,20261228,100)
        d = distribution(tasks)
        self.assertEqual(d["action"], {"add":60,"move":25,"delete":15})
        self.assertEqual(d["conflict"], {"True":45,"False":55})
        self.assertEqual(d["need_clarification"], {"True":40,"False":60})
        self.assertEqual(d["difficulty"], {"简单":30,"中等":50,"困难":20})
        self.assertEqual(d["linked"],20)
        self.assertLessEqual(max(d["template"].values()),10)
        self.assertEqual(len({t["request"] for t in tasks}),100)
        self.assertEqual(digest(tasks),digest(make_tasks(term,20261228,100)))
        self.assertNotEqual(digest(tasks),digest(make_tasks(term,20261229,100)))
        self.assertEqual(make_tasks(term,20261228,1),tasks[:1])
        self.assertTrue(all(t["snapshot_hash"]==digest(term) for t in tasks))
        for a,b in zip(tasks,tasks[1:]):
            self.assertGreaterEqual((datetime.fromisoformat(b["now"])-datetime.fromisoformat(a["now"]))
                                    .total_seconds(),180)
        for t in tasks:
            old = t["gold"]["old"]
            events = [e for e in term["events"] if e!=old]
            self.assertEqual(probes_for(events,t["probes"]),t["conflict_targets"])
            self.assertEqual(bool(t["conflict_targets"]),t["conflict"])
            self.assertTrue(all(term["start"]<=d<=str(iso(term["start"])+timedelta(days=139))
                                and d>=t["now"][:10] for d in t["target_dates"]))

    def test_real_paths_with_fake_transport_scoring_export_resume_and_isolation(self):
        term = fixture()
        tasks = make_tasks(term,20261228,1)
        task = tasks[0]
        raw = task["brief"]["raw"]
        contexts, audit = [],[]
        base_row = dict(date=raw["first"],start=raw["at"],end="09:00",
                        title=raw["title"],kind=raw["kind"],place="")
        start = task["probes"][0]["start"]
        end = start+raw["minutes"]
        base_row["end"] = f"{end//60:02d}:{end%60:02d}"

        def model(prompt,payload):
            contexts.append((prompt,payload))
            if prompt==deepseek.PARSE:
                if len(payload["对话"])==1:
                    return dict(raw)
                return dict(raw,removeConflict=task["brief"]["commands"][0]["id"])
            if prompt==deepseek.DIRECT:
                return dict(action="add",rows=[dict(base_row,title="直出独立提交")],adjustments=[])
            self.assertEqual(prompt,EXCEL)
            self.assertNotIn("brief",payload)
            if "当前提交" in payload:
                return dict(verdict="accept",note="核对完成")
            return dict(action="add",rows=[dict(base_row,title="模拟者独立提交")],
                        adjustments=task["brief"]["commands"])

        with patch.object(deepseek,"complete",side_effect=model),patch("scripts.eval100.runner.assess",wraps=assess) as score:
            result,snapshot = execute(term,0,task,"test",lambda **r:audit.append(r))
        self.assertEqual(score.call_count,3)
        for call in score.call_args_list:
            self.assertEqual(call.args[0],task["gold"])
            self.assertEqual(call.args[6],task["allowed_adjustments"])
        self.assertTrue(all(result[k]["status"]=="submitted" for k in GROUPS))
        self.assertEqual(result["manual"]["rows"][0]["title"],"模拟者独立提交")
        self.assertEqual(result["direct"]["rows"][0]["title"],"直出独立提交")
        self.assertEqual(result["agent"]["rows"][0]["title"],raw["title"])
        self.assertEqual(result["direct"]["adjustments"],[])
        self.assertTrue(result["manual"]["adjustments"])
        self.assertEqual(result["manual"]["edits"],0)
        self.assertEqual(result["direct"]["rounds"],1)
        self.assertEqual(result["agent"]["score"]["failed"],[])
        self.assertEqual(result["created"],task["now"])
        direct_contexts = [payload for prompt,payload in contexts if prompt==deepseek.DIRECT]
        self.assertEqual(len(direct_contexts),1)
        direct_context = direct_contexts[0]
        self.assertEqual(contexts[0][1]["当前时间"],direct_context["当前时间"])
        self.assertEqual(contexts[0][1]["课表"],direct_context["课表"])
        self.assertEqual(direct_context["原始请求"],task["request"])
        self.assertNotIn("对话",direct_context)
        self.assertEqual(sum(r["event"]=="excel_submit" for r in audit),1)

        with TemporaryDirectory() as folder:
            root = Path(folder)
            path = root/"db.sqlite3"
            store = Store(path)
            with store.db() as db:
                db.execute("DELETE FROM terms")
                db.execute("INSERT INTO terms VALUES (?,?,?)",(term["id"],0,encode(term)))
                db.execute("INSERT INTO drafts VALUES (?,?,?,?,?)",("existing",term["id"],0,"{}",task["now"]))
            backup = backup_database(path,root)
            self.assertTrue(insert_completed(store,term,0,result,snapshot))
            self.assertFalse(insert_completed(store,term,0,result,snapshot))
            self.assertEqual([t["id"] for _,t in committed(store,term["id"],tasks,"test")],[task["id"]])
            rows = list(csv.DictReader(io.StringIO(http_report(store,term["id"],"test").decode("utf-8-sig"))))
            self.assertEqual(len(rows),3)
            self.assertEqual(Counter(row["执行方式"] for row in rows),{"simulated":1,"real_model":2})
            self.assertEqual(store.state(term["id"])["trials"][0]["id"],result["id"])
            verify_originals(path,backup)


if __name__=="__main__":
    unittest.main()
