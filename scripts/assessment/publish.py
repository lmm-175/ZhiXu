"""复核新版实测结果，写入 100 条评估记录并生成 300 行交付明细。"""
from collections import Counter
import csv
from datetime import datetime
import io
import json
from pathlib import Path
from statistics import mean

from planner import deepseek
from planner.domain import check, iso
from planner.scheduler import summarize
from planner.service import Store, describe, encode
from scripts.assessment.design import FAMILIES, OUT, TERM_ID, digest, inputs, read
from scripts.assessment.estimate import estimate_manual
from scripts.assessment.readable import write_readable
from scripts.assessment.runner import actual_time, grade, read_json, write_json


DEST = OUT / "交付"
GROUPS = (("manual", "Excel 人工编辑"), ("direct", "DeepSeek 直出（实测）"),
          ("agent", "知序智能体（实测）"))


def audit(term, meta, task, result, group, log_path):
    check(result["batch"] == meta["batch"] and result["case"] == task["id"]
          and result["snapshot_hash"] == meta["snapshot"], f"{task['id']} {group} 批次或快照不一致")
    events = [json.loads(line) for line in log_path.read_text("utf-8").splitlines() if line.strip()]
    calls = [event for event in events if event.get("event") == "api"]
    check(len(calls) == result.get("api_calls"), f"{task['id']} {group} 调用数不一致")
    check(result["status"] in ("submitted", "no_submission"), f"{task['id']} {group} 状态无效")
    if group == "agent":
        first = next((event for event in events if event.get("event") == "first_plan"), None)
        if first:
            check(grade(term, task, first["plan"]) == first["score"], f"{task['id']} 首案复算不一致")
            check(first["score"] == result["firstScore"], f"{task['id']} 首案记录不一致")
        confirms = [event for event in events if event.get("event") == "agent_confirm"]
        check(bool(confirms) == (result["status"] == "submitted"), f"{task['id']} 确认状态不一致")
    if result["status"] == "submitted":
        check(grade(term, task, result) == result["score"], f"{task['id']} {group} 终稿复算不一致")
        check(result["firstPass"] == (not result["firstScore"]["failed"]),
              f"{task['id']} {group} 首案可用标记不一致")
    else:
        check(result["score"]["failed"] == ["未提交"], f"{task['id']} {group} 未提交说明不一致")
    return result


def build(term, meta, task):
    results = {"manual": estimate_manual(task)}
    manual_path = OUT / "runs" / task["id"] / "manual.json"
    write_json(manual_path, results["manual"])
    for group in ("direct", "agent"):
        path = OUT / "runs" / task["id"] / f"{group}.json"
        check(path.exists(), f"缺少 {task['id']} {group} 实测结果")
        results[group] = audit(term, meta, task, read_json(path), group,
                               OUT / "runs" / task["id"] / f"{group}.jsonl")
    gold = task["gold"]
    rules = summarize(gold)
    if task["allowed_adjustments"]:
        rules += "\n" + "；".join(
            f"{item['before']['title']} {describe(item['before'])} → {describe(item['after'])}"
            if item["after"] else f"删除 {describe(item['before'])}"
            for item in task["allowed_adjustments"])
    evaluation = dict(batch=meta["batch"], version=4, family=task["family"], task=task["id"],
                      seed=meta["seed"], snapshot_hash=meta["snapshot"])
    summary = dict(
        id=f"{meta['batch']}-{task['id']}", created=task["now"], request=task["request"],
        title=gold["title"], action=gold["action"], plan=results["agent"].get("plan") or "未提交",
        rules=rules, target=describe(gold["old"]) if gold["old"] else "",
        targetId=task["fields"].get("target"), scoringVersion=4, model=deepseek.MODEL,
        evaluation=evaluation, **results)
    snapshot = dict(
        context=deepseek.context(term, iso(task["week"]), datetime.fromisoformat(task["now"])),
        task=gold, expected=task["allowed_adjustments"], evaluation=task,
        turns=results["agent"].get("turns", []), events=term["events"], start=term["start"],
        weeks=term["weeks"], slots=term["slots"], prefs=term["prefs"], history=term["history"])
    return summary, snapshot


def stats(label, rows, key):
    gs = [row[key] for row in rows]
    valid_soft = [g["score"]["soft"] for g in gs if g["score"].get("soft") is not None]
    return [label, dict(GROUPS)[key], len(gs),
            round(100 * sum(bool(g["firstPass"]) for g in gs) / len(gs), 1),
            round(mean(g["score"]["hard"] for g in gs), 1),
            round(mean(valid_soft), 1) if valid_soft else None,
            round(mean(g["rounds"] for g in gs), 2),
            round(mean(g["stepsCount"] for g in gs), 2)]


def group_stats(rows):
    families = [name for name, _ in FAMILIES]
    body = []
    for label in ["全部", *families]:
        selected = rows if label == "全部" else [row for row in rows if row["evaluation"]["family"] == label]
        for key, _ in GROUPS:
            body.append(stats(label, selected, key))
    return body


def main():
    term, rev, meta, tasks = inputs()
    store = Store(OUT.parent / "planner.sqlite3")
    pairs = [build(term, meta, task) for task in tasks]
    rows = [item[0] for item in pairs]
    check(len(rows) == 100 and len({row["id"] for row in rows}) == 100, "评估记录数量不正确")
    check(dict(Counter(row["evaluation"]["family"] for row in rows)) ==
          {name: count for name, count in FAMILIES}, "场景类型分布不一致")
    for group, _ in GROUPS:
        check(all(group in row for row in rows), f"{group} 组数据不完整")

    DEST.mkdir(parents=True, exist_ok=True)
    with store.db() as db:
        db.execute("PRAGMA secure_delete=ON")
        db.execute("PRAGMA busy_timeout=15000")
        db.execute("BEGIN IMMEDIATE")
        current = db.execute("SELECT rev,doc FROM terms WHERE id=?", (term["id"],)).fetchone()
        check(current[0] == rev and digest(json.loads(current[1])) == meta["source"],
              "课表已变化，未写入评估记录")
        db.execute("DELETE FROM trials WHERE term=?", (term["id"],))
        for summary, snapshot in pairs:
            db.execute("INSERT INTO trials VALUES (?,?,?,?)",
                       (summary["id"], term["id"], encode(summary), encode(snapshot)))
        check(db.execute("PRAGMA integrity_check").fetchone() == ("ok",), "数据库完整性检查失败")
    with store.db() as db:
        db.execute("PRAGMA temp_store=MEMORY")
        db.execute("VACUUM")

    report = store.report(term["id"], batch=meta["batch"])
    detail = list(csv.DictReader(io.StringIO(report.decode("utf-8-sig"))))
    check(len(detail) == 300 and len({row["实验编号"] for row in detail}) == 100,
          "导出明细不是三组三百行")
    (DEST / "三组评估明细.csv").write_bytes(report)
    from planner.transfer import csv_bytes
    (DEST / "分组统计.csv").write_bytes(csv_bytes(
        ["场景类型", "评估方式", "样本量", "首案可用率(%)", "硬约束均值(%)", "软偏好均值(%)",
         "平均交互轮次", "平均步骤"], group_stats(rows)))
    api_calls = sum(row[group]["api_calls"] for row in rows for group in ("direct", "agent"))
    run_summary = dict(
        batch=meta["batch"], version=4, task_count=len(rows), row_count=len(detail),
        api_calls=api_calls, direct_calls=sum(row["direct"]["api_calls"] for row in rows),
        agent_calls=sum(row["agent"]["api_calls"] for row in rows),
        generated_at=actual_time(), model=deepseek.MODEL,
        groups={dict(GROUPS)[key]: dict(
            firstPass=round(100 * sum(bool(row[key]["firstPass"]) for row in rows) / len(rows), 1),
            hard=round(mean(row[key]["score"]["hard"] for row in rows), 1),
            soft=round(mean(row[key]["score"]["soft"] for row in rows
                            if row[key]["score"].get("soft") is not None), 1),
            rounds=round(mean(row[key]["rounds"] for row in rows), 2),
            steps=round(mean(row[key]["stepsCount"] for row in rows), 2))
            for key, _ in GROUPS})
    write_json(OUT / "run_summary.json", run_summary)
    readme = Path(__file__).with_name("README.md")
    if readme.exists():
        (DEST / "评估说明.md").write_bytes(readme.read_bytes())
    write_readable(rows, tasks, meta)
    print(encode(run_summary), flush=True)


if __name__ == "__main__":
    main()
