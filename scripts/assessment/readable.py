"""把评估结果整理成面向读者的中文报告，不向读者暴露原始审计 JSON。"""
from html import escape
from pathlib import Path
from shutil import rmtree
from statistics import mean
from zipfile import ZIP_DEFLATED, ZipFile
from datetime import datetime

from planner.changes import linked
from planner.service import describe
from planner.transfer import csv_bytes
from scripts.assessment.design import FAMILIES, OUT


DEST = OUT / "交付"
GROUPS = (("manual", "Excel 人工编辑"), ("direct", "DeepSeek 直出（实测）"),
          ("agent", "知序智能体（实测）"))
TAGS = {"direct": "实测", "agent": "实测"}
ACTIONS = {"add": "新增", "move": "调整", "delete": "删除", "none": "未提交"}


def percent(value):
    return "—" if value is None else f"{value:.1f}%"


def number(value):
    return "—" if value is None else f"{value:.1f}"


def first_reason(result):
    score = result.get("firstScore") or {}
    if result.get("firstPass"):
        return "通过（硬约束全部满足）" if score else "通过"
    failed = score.get("failed") or []
    if failed:
        return "未通过：" + "、".join(failed)
    return "未通过" if score else "未通过（未提供逐项原因）"


def hard_summary(result):
    score = result.get("score") or {}
    checks = score.get("checks") or {}
    if not checks:
        return "未提供逐项硬约束检查。" if result.get("firstPass") is not None else "未提交方案，因此没有可评分的安排。"
    passed = sum(bool(value) for value in checks.values())
    text = f"{passed}/{len(checks)} 项硬约束通过"
    failed = score.get("failed") or []
    return text + ("；未通过：" + "、".join(failed) if failed else "，全部通过")


def soft_summary(result):
    score = result.get("score") or {}
    count, hits = score.get("softCount"), score.get("softHits")
    if not count:
        return "未提供逐项软偏好明细。" if score.get("soft") is not None else "不适用或没有可评分的软偏好。"
    detail = "、".join(f"{name} {item['hits']}/{item['count']}"
                       for name, item in (score.get("breakdown") or {}).items())
    return f"命中 {hits}/{count} 项" + (f"（{detail}）" if detail else "")


def plan_items(result):
    if result.get("status") == "no_submission":
        return [result.get("error") or "没有提交可确认的方案。"]
    items = []
    action = result.get("action")
    for row in result.get("rows") or []:
        prefix = {"add": "新增", "move": "调整后"}.get(action, "提交")
        items.append(f"{prefix}：{describe(row)}")
    for change in linked(result):
        before, after = change["before"], change.get("after")
        if after:
            items.append(f"联动改期：{describe(before)} → {describe(after)}")
        else:
            items.append(f"联动删除：{describe(before)}")
    if not items and action == "delete":
        items.append("删除指定日程。")
    return items or ["这组没有可展示的日程安排。"]


def step_summary(result):
    steps = result.get("steps") or []
    return " → ".join(steps) if steps else "未记录流程"


def metric_cells(result):
    return [
        ("首案可用", "通过" if result.get("firstPass") else "未通过"),
        ("最终硬约束", percent(result.get("score", {}).get("hard"))),
        ("最终软偏好", percent(result.get("score", {}).get("soft"))),
        ("交互轮次", f"{result['rounds']} 轮"),
        ("步骤", f"{result['stepsCount']} 步"),
    ]


def detail_rows(rows):
    body = []
    for row in sorted(rows, key=lambda item: item["evaluation"]["task"]):
        evaluation = row["evaluation"]
        for key, label in GROUPS:
            result = row[key]
            score = result["score"]
            body.append([
                evaluation["task"], evaluation["family"], row["request"], label,
                "通过" if result.get("firstPass") else "未通过", first_reason(result),
                score.get("hard"), "、".join(score.get("failed") or []) or "无",
                score.get("soft"), soft_summary(result), result.get("rounds"),
                result.get("stepsCount"), "；".join(plan_items(result)),
                step_summary(result), result.get("source") or ("Excel 人工编辑" if key == "manual" else "实测"),
                result.get("note") or result.get("error") or "",
            ])
    return body


FIELD_GUIDE = """# 评估记录字段说明

正常阅读请直接打开 `三组评估报告.html` 或 `逐案评估说明.csv`，不需要看原始 JSON。原始 JSON 只用于程序复核、追查调用和重新计算分数，保留在项目的 `data/assessment/runs/` 内部目录，不放进给读者的交付包。

## 原始 JSON 中每个字段是什么意思

| 字段 | 含义 |
| --- | --- |
| `action` | 这组提交了什么操作：`add` 新增、`move` 改期、`delete` 删除 |
| `target` | 被改期或删除的原日程编号；新增时为空 |
| `rows` | 模型实际给出的新日程或调整后的日程，包含日期、开始分钟、结束分钟、名称、类别和地点 |
| `adjustments` | 同时联动改期或删除的原日程列表；没有联动时为空数组 |
| `status` | 是否形成可评分方案：`submitted` 已提交，`no_submission` 未提交 |
| `firstPass` | 首案是否可用：第一次完整方案的硬约束是否全部通过 |
| `firstScore` | 首案的评分，含硬约束、软偏好、未通过项和逐项检查 |
| `score` | 最终方案的评分，字段含义与首案评分相同 |
| `score.checks` | 逐项硬约束检查，`true` 表示这一项通过 |
| `score.failed` | 最终未通过的硬约束名称；空数组表示全部通过 |
| `score.softCount` / `score.softHits` | 适用软偏好总数、实际命中数 |
| `score.breakdown` | 每类软偏好的命中次数/适用次数，例如“偏好时段 4/4” |
| `rounds` | 用户实际发出请求、补充或修订要求的次数；直出固定 1 轮 |
| `steps` / `stepsCount` | 可观察流程动作的名称和数量 |
| `mode` / `source` / `model` | 数据来源和模型名称；Excel 组直接记录五项指标 |
| `started` / `finished` / `elapsedMs` | 程序开始、结束时间和耗时，包含网络与本地处理，不是人工阅读时间 |
| `api_calls` / `usage` | 调用次数、输入输出 token 等计费和审计信息，不属于五项评估指标 |
| `firstPlan` | 首案的原始提交内容，用于复核首案评分 |
| `turns` | 知序真实对话的用户与助手消息，用于复核交互轮次 |
| `batch` / `snapshot_hash` / `case` / `id` | 批次、课表快照指纹、场景编号等内部审计标识，不影响指标含义 |

## 你贴出的第 001 条 DeepSeek 记录怎么读

- 操作是**新增学习安排**，没有改期或删除原日程。
- 给出了 **4 段「电路笔记整理」**：9 月 10 日 14:00–15:10、9 月 15 日 16:05–17:15、9 月 16 日 16:05–17:15、9 月 17 日 16:05–17:15；每段 70 分钟。
- `firstPass: true` 表示首次提交就满足全部 8 项硬约束；最终硬约束 100%。
- 软偏好为 **24/24**：4 段学习分别在偏好时段、偏好星期、休息间隔、午休、规律作息和每日负荷六类各得 1 分，因此 4×6=24 分，最终软偏好 100%。
- 只调用一次模型、1 个轮次、1 个步骤，没有返工。
- `elapsedMs`、`usage`、`batch`、`snapshot_hash` 等是运行和审计信息，不是评分，也不影响三组比较。
"""


def html_report(rows, tasks, meta):
    families = [name for name, _ in FAMILIES]
    stat = {}
    for key, label in GROUPS:
        values = [row[key] for row in rows]
        stat[key] = (
            label,
            round(100 * sum(bool(g["firstPass"]) for g in values) / len(values), 1),
            round(mean(g["score"]["hard"] for g in values), 1),
            round(mean(g["score"]["soft"] for g in values if g["score"].get("soft") is not None), 1),
            round(mean(g["rounds"] for g in values), 2),
            round(mean(g["stepsCount"] for g in values), 2),
        )
    summary = "".join(
        f"<tr><td>{escape(label)}</td><td>{first:.1f}%</td><td>{hard:.1f}%</td>"
        f"<td>{soft:.1f}%</td><td>{rounds:.2f}</td><td>{steps:.2f}</td></tr>"
        for label, first, hard, soft, rounds, steps in stat.values())
    grouped = []
    first_case = True
    for family in families:
        selected = [task for task in tasks if task["family"] == family]
        cases = []
        for task in selected:
            row = next(item for item in rows if item["evaluation"]["task"] == task["id"])
            flags = []
            for key, label in GROUPS:
                result = row[key]
                flags.append(
                    f'<span class="flag {"pass" if result.get("firstPass") else "fail"}">{escape(label.split("（")[0])}首案'
                    f'{"通过" if result.get("firstPass") else "未通过"}</span>')
            card_parts = []
            for key, label in GROUPS:
                result = row[key]
                metrics = "".join(
                    f"<div><dt>{escape(name)}</dt><dd>{escape(value)}</dd></div>"
                    for name, value in metric_cells(result))
                schedule = "".join(f"<li>{escape(item)}</li>" for item in plan_items(result))
                notes = []
                if result.get("note"):
                    notes.append(result["note"])
                if result.get("error"):
                    notes.append(result["error"])
                note_html = "".join(f"<p class=\"muted\">{escape(note)}</p>" for note in notes)
                card_parts.append(
                    f'''<article class="card {key}">
                    <header><h4>{escape(label)}</h4>{f'<span class="tag">{TAGS[key]}</span>' if key in TAGS else ''}</header>
                    <dl class="metrics">{metrics}</dl>
                    <h5>实际做了什么</h5><ul class="plan">{schedule}</ul>
                    <h5>为什么是这个分数</h5>
                    <p><b>首案：</b>{escape(first_reason(result))}</p>
                    <p><b>最终硬约束：</b>{escape(hard_summary(result))}</p>
                    <p><b>软偏好：</b>{escape(soft_summary(result))}</p>
                    <p><b>流程：</b>{escape(step_summary(result))}</p>
                    {note_html}
                    </article>''')
            cases.append(
                f'''<details class="case" id="case-{task['id']}" {'open' if first_case else ''}>
                <summary><span class="num">#{task['id']}</span><span class="family">{escape(family)}</span>
                <b>{escape(row['title'])}</b><span class="flags">{''.join(flags)}</span></summary>
                <div class="caseBody">
                  <p class="request"><b>用户需求</b><br>{escape(row['request'])}</p>
                  <p class="rules"><b>评分条件</b><br>{escape(row['rules']).replace(chr(10), '<br>')}</p>
                  <div class="grid">{''.join(card_parts)}</div>
                </div></details>''')
            first_case = False
        grouped.append(f"<h2>{escape(family)}<small>共 {len(selected)} 条</small></h2>"
                       + "".join(cases))
    generated = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M")
    return f'''<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>知序效果评估 · 可读版报告</title>
<style>
:root{{--ink:#172c3a;--muted:#60707c;--line:#dbe4e6;--paper:#f4f7f6;--card:#fff;--teal:#007568;--blue:#2d5f91;--amber:#946200;--bad:#a83d45;--good:#0a7555}}
*{{box-sizing:border-box}}body{{margin:0;background:var(--paper);color:var(--ink);font:15px/1.7 "Microsoft YaHei UI","PingFang SC",sans-serif}}
main{{max-width:1180px;margin:auto;padding:34px 24px 56px}}h1{{font-size:32px;margin:0 0 8px}}h2{{font-size:22px;margin:36px 0 12px}}h2 small{{font-size:13px;color:var(--muted);font-weight:400;margin-left:10px}}
.lead{{color:var(--muted);max-width:900px}}.meta{{font-size:13px;color:var(--muted);margin-top:8px}}
.panel{{background:#fff;border:1px solid var(--line);border-radius:14px;padding:20px 22px;margin:18px 0}}
table{{width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums}}th,td{{padding:10px 8px;border-bottom:1px solid var(--line);text-align:left}}th{{font-size:13px;color:var(--muted);font-weight:600}}tr:last-child td{{border-bottom:0}}
.metrics{{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:6px;margin:12px 0}}dl{{margin:0}}.metrics div{{background:#f6f9f8;border-radius:8px;padding:8px;text-align:center}}dt{{font-size:11px;color:var(--muted)}}dd{{margin:2px 0 0;font-weight:700;font-size:14px;white-space:nowrap}}
.case{{background:#fff;border:1px solid var(--line);border-radius:12px;margin:10px 0;overflow:hidden}}summary{{display:flex;flex-wrap:wrap;align-items:center;gap:10px;padding:14px 18px;cursor:pointer;list-style:none}}summary::-webkit-details-marker{{display:none}}
.num{{font-weight:700;color:var(--teal);font-variant-numeric:tabular-nums}}.family{{font-size:12px;background:#e8f3f0;color:var(--teal);padding:2px 8px;border-radius:99px}}.flags{{margin-left:auto;display:flex;gap:6px;flex-wrap:wrap}}
.flag{{font-size:12px;border-radius:99px;padding:2px 8px;background:#eef2f5;color:#4d5d69}}.flag.pass{{background:#e3f4ec;color:var(--good)}}.flag.fail{{background:#fae7e8;color:var(--bad)}}
.caseBody{{padding:0 18px 18px}}.request,.rules{{margin:10px 0;padding:10px 12px;background:#f7f9f8;border-radius:8px;font-size:14px}}.grid{{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:12px}}
.card{{border:1px solid var(--line);border-radius:10px;padding:14px;background:#fbfcfc}}.card h4{{margin:0;font-size:16px}}.card header{{display:flex;align-items:center;gap:8px}}.tag{{font-size:11px;padding:1px 7px;border-radius:99px;background:#edf1f4;color:var(--muted)}}.card.manual header h4{{color:var(--amber)}}.card.direct header h4{{color:var(--blue)}}.card.agent header h4{{color:var(--teal)}}
.card h5{{font-size:12px;color:var(--muted);margin:12px 0 4px;letter-spacing:.03em}}p{{margin:5px 0}}.plan{{margin:4px 0;padding-left:18px}}.plan li{{margin:3px 0}}.muted{{color:var(--muted);font-size:13px}}
@media(max-width:900px){{.grid{{grid-template-columns:1fr}}.metrics{{grid-template-columns:repeat(5,minmax(52px,1fr))}}.summary{{align-items:flex-start}}}}
@media print{{body{{background:white}}.case{{break-inside:avoid}}details>{{}}}}
</style></head><body><main>
<h1>知序效果评估 · 可读版报告</h1>
<p class="lead">本报告把 100 个场景、三种评估方式和五项指标整理成中文说明。正常阅读不需要看原始 JSON、调用 token 或内部编号。</p>
<p class="meta">批次 {escape(meta['batch'])} · 固定种子 {meta['seed']} · 模型 {escape(meta['model'])} · 生成时间 {generated}</p>
<section class="panel"><h2 style="margin-top:0">三组总体对照</h2>
<table><thead><tr><th>评估方式</th><th>首案可用</th><th>最终硬约束</th><th>最终软偏好</th><th>交互轮次</th><th>步骤</th></tr></thead>
<tbody>{summary}</tbody></table>
<p class="muted">三组使用同一套五项指标。DeepSeek 直出和知序为实际调用模型的结果；直出不能追问或返工，因此轮次和步骤固定为 1。</p></section>
<section class="panel"><h2 style="margin-top:0">五项指标怎么看</h2>
<p><b>首案可用：</b>第一次完整方案的硬约束是否全部通过。知序取首次预览，直出取唯一一次提交。</p>
<p><b>硬约束：</b>最终方案满足的硬规则数 ÷ 适用硬规则数。例如日期、时长、次数、冲突和学习上限。</p>
<p><b>软偏好：</b>最终方案命中的软偏好数 ÷ 适用软偏好数。偏好时段、星期、休息间隔、午休、作息、当天负荷都会逐项计算。</p>
<p><b>交互轮次：</b>用户发出请求、补充信息或要求修订的次数。切换方案和最后点击确认不额外计一轮。</p>
<p><b>步骤：</b>可观察到的业务动作数。知序通常为“发送请求 → 确认方案”两步；Excel 为人工查表、填写、复核等步骤。</p></section>
{''.join(grouped)}
<p class="meta">原始实测日志与可复算 JSON 仅保留在内部目录，用于复核分数和调用记录，不作为读者材料。</p>
</main></body></html>'''


def field_guide():
    return FIELD_GUIDE


def write_readable(rows, tasks, meta):
    DEST.mkdir(parents=True, exist_ok=True)
    html_path = DEST / "三组评估报告.html"
    html_path.write_text(html_report(rows, tasks, meta), encoding="utf-8")
    csv_path = DEST / "逐案评估说明.csv"
    csv_path.write_bytes(csv_bytes([
        "任务编号", "场景类型", "原始请求", "评估方式", "首案可用", "首案未通过原因",
        "最终硬约束(%)", "最终未通过硬约束", "最终软偏好(%)", "软偏好命中情况",
        "交互轮次", "步骤数", "实际安排", "流程记录", "数据来源", "备注",
    ], detail_rows(rows)))
    guide = DEST / "字段说明.md"
    guide.write_text(field_guide(), encoding="utf-8")
    readme = Path(__file__).with_name("README.md")
    if readme.exists():
        (DEST / "评估说明.md").write_bytes(readme.read_bytes())
    old_extract = DEST / "三组评估记录"
    if old_extract.exists() and old_extract.is_dir():
        rmtree(old_extract)
    archive_path = DEST / "三组评估记录.zip"
    with ZipFile(archive_path, "w", compression=ZIP_DEFLATED) as archive:
        for name in ("三组评估报告.html", "三组评估明细.csv", "逐案评估说明.csv",
                     "分组统计.csv", "评估说明.md", "字段说明.md"):
            path = DEST / name
            if path.exists():
                archive.write(path, name)
    with ZipFile(archive_path) as archive:
        names = archive.namelist()
        if any(name.endswith(".json") for name in names):
            raise RuntimeError("可读交付包不应包含原始 JSON")
        if archive.testzip() is not None:
            raise RuntimeError("可读交付包损坏")
    return html_path, csv_path, archive_path


def main():
    from scripts.assessment.design import inputs
    from scripts.assessment.publish import build

    term, rev, meta, tasks = inputs()
    rows = [build(term, meta, task)[0] for task in tasks]
    if len(rows) != 100:
        raise RuntimeError("评估记录不是 100 条")
    print(write_readable(rows, tasks, meta))


if __name__ == "__main__":
    main()
