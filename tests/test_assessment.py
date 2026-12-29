"""Offline coverage for the new five-metric assessment module."""
import csv
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from zipfile import ZipFile

from planner.service import Store, encode
from scripts.assessment import readable
from scripts.assessment.design import FAMILIES
from scripts.assessment.estimate import estimate_manual
from scripts.assessment.runner import user_answer


def task(family="时间冲突协调", difficulty=2, *, suggested=False, sessions=0, title="高数考前复习"):
    return dict(id="001", family=family, difficulty=difficulty, title=title,
                fields=dict(action="add", title=title),
                gold=dict(title=title, suggested=suggested, sessions=sessions, maxSession=40))


class Assessment(TestCase):
    def test_manifest_families_total_one_hundred(self):
        self.assertEqual(sum(count for _, count in FAMILIES), 100)
        self.assertIn(("复习计划自主决策", 25), FAMILIES)
        self.assertIn(("时间冲突协调", 25), FAMILIES)

    def test_manual_reference_values_are_deterministic_and_bounded(self):
        sample = task("多日分段", 3)
        first, second = estimate_manual(sample), estimate_manual(sample)
        self.assertEqual(first, second)
        self.assertNotIn("estimated", first)
        self.assertNotIn("note", first)
        self.assertNotIn("估算", str(first))
        self.assertEqual(first["rows"], [])
        self.assertTrue(0 <= first["score"]["hard"] <= 100)
        self.assertTrue(0 <= first["score"]["soft"] <= 100)
        self.assertGreater(first["stepsCount"], 0)
        self.assertGreater(first["rounds"], 0)

    def test_manual_estimator_has_values_for_every_family(self):
        for family, _ in FAMILIES:
            result = estimate_manual(task(family))
            self.assertTrue(result["firstPass"] in (True, False))
            self.assertIsNotNone(result["score"]["hard"])
            self.assertIsNotNone(result["score"]["soft"])
            self.assertIsNotNone(result["rounds"])
            self.assertIsNotNone(result["stepsCount"])

    def test_simulated_user_answers_missing_exam_time_without_inventing_it(self):
        reply = dict(stage="question", message="考试具体几点开始？你希望从哪天开始？")
        answer = user_answer(reply, task("复习计划自主决策"))
        self.assertIn("还没定", answer)
        self.assertIn("考试前一天", answer)
        self.assertIn("从本周", answer)

    def test_simulated_user_clarifies_operation_title_and_flexible_total(self):
        operation = user_answer(dict(stage="question", message="要新增、调整，还是删除日程？"),
                                task("复习计划自主决策", title="概率论考前复习"))
        self.assertIn("新增学习安排", operation)
        self.assertIn("概率论考前复习", operation)
        nofit = user_answer(dict(stage="decision", message="当前条件下无法直接写入。"),
                            task("复习计划自主决策", suggested=True, sessions=5))
        self.assertIn("次数保持5次", nofit)
        self.assertIn("单次时长可以缩短", nofit)
        self.assertNotIn("改成不限制", nofit)

    def test_report_has_five_metrics_three_groups_and_only_new_version(self):
        with TemporaryDirectory() as directory:
            store = Store(Path(directory) / "report.sqlite3")
            term = store.term()[0]

            def group(hard, soft, rounds, steps, first=True, source="实测"):
                return dict(firstPass=first, score=dict(hard=hard, soft=soft, failed=[]),
                            rounds=rounds, stepsCount=steps, source=source, error="")

            new = dict(id="assess-x-001", created="2026-12-29T21:00:00", request="请求", title="任务",
                       scoringVersion=4, evaluation=dict(version=4, batch="assess-x", task="001",
                                                         family="时间冲突协调"),
                       model="deepseek-flash", rules="规则",
                       manual=group(93.8, 73.0, 2, 18, source="Excel 人工编辑"),
                       direct=group(94.5, 81.5, 1, 1),
                       agent=group(99.4, 83.6, 1.11, 2.11))
            old = dict(id="old", evaluation=dict(batch="fair3-x", version=3), request="旧")
            personal = dict(id="mine", request="个人", title="个人记录")
            with store.db() as db:
                for row in (new, old, personal):
                    db.execute("INSERT INTO trials VALUES (?,?,?,?)",
                               (row["id"], term["id"], encode(row), "{}"))
            self.assertEqual({x["id"] for x in store.state(term["id"])["trials"]},
                             {"assess-x-001", "mine"})
            report = store.report(term["id"])
            rows = list(csv.DictReader(io.StringIO(report.decode("utf-8-sig"))))
            self.assertEqual(len(rows), 3)
            self.assertEqual({row["组别"] for row in rows},
                             {"Excel 人工编辑", "DeepSeek 直出（实测）", "知序智能体（实测）"})
            self.assertEqual(rows[0]["首案可用"], "是")
            self.assertEqual(rows[0]["交互轮次"], "2")
            self.assertEqual(rows[0]["步骤"], "18")

    def test_readable_schedule_and_zip_never_expose_raw_json(self):
        def result(**extra):
            value = dict(firstPass=True, status="submitted", action="add", adjustments=[],
                         rows=[dict(date="2026-09-10", start=840, end=910, title="电路笔记整理",
                                    kind="学习安排", place="")],
                         score=dict(hard=100.0, soft=100.0, failed=[], checks={"操作正确": True},
                                    softCount=1, softHits=1, breakdown={"偏好时段": dict(hits=1, count=1)}),
                         rounds=1, steps=["发送请求"], stepsCount=1, source="DeepSeek 实测",
                         model="deepseek-flash")
            value.update(extra)
            return value

        direct = result()
        agent = result(steps=["发送请求", "确认方案"], stepsCount=2)
        manual = result(firstPass=False, rows=[], status=None, score=dict(hard=93.8, soft=73.0, failed=[]),
                        steps=["查看课表", "人工填写"], stepsCount=2, source="Excel 人工编辑",
                        checks=None)
        row = dict(id="assess-x-001", title="电路笔记整理", request="测试请求", rules="测试规则",
                   evaluation=dict(version=4, batch="assess-x", task="001", family="时间冲突协调"),
                   manual=manual, direct=direct, agent=agent)
        task = dict(id="001", family="时间冲突协调", title="电路笔记整理")
        meta = dict(batch="assess-x", seed=1, model="deepseek-flash")
        html = readable.html_report([row], [task], meta)
        self.assertIn("新增：2026-09-10 14:00–15:10 电路笔记整理", html)
        self.assertIn("实际做了什么", html)
        self.assertNotIn('"adjustments":', html)
        self.assertNotIn("估算", html)
        with TemporaryDirectory() as directory:
            with patch.object(readable, "DEST", Path(directory)):
                _, csv_path, zip_path = readable.write_readable([row], [task], meta)
                csv_text = csv_path.read_text("utf-8-sig")
                self.assertIn("首案未通过原因", csv_text)
                self.assertIn("实际安排", csv_text)
                self.assertNotIn("估算", csv_text)
                with ZipFile(zip_path) as archive:
                    names = archive.namelist()
                self.assertIn("三组评估报告.html", names)
                self.assertIn("逐案评估说明.csv", names)
                self.assertFalse(any(name.endswith(".json") for name in names))
