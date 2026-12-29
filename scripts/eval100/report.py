"""Derive CSV and Markdown from committed results."""
from collections import Counter
from itertools import combinations
from statistics import mean, median

from planner.transfer import csv_bytes

from .runner import GROUPS
from .tasks import json_text

METRICS = ("rounds","edits","hard","soft")
LABELS = dict(manual="Excel（simulated）",direct="大模型直出",agent="交互式智能体")


def metrics(group):
    return dict(rounds=group["rounds"],edits=group["edits"],hard=group["score"]["hard"],soft=group["score"]["soft"])


def write_table(path, rows, columns=None):
    columns = columns or list(rows[0])
    path.write_bytes(csv_bytes(columns, ([r.get(k) for k in columns] for r in rows)))


def stats(values):
    return (round(mean(values),3),round(median(values),3)) if values else (None,None)


def summarize_rows(pairs):
    by = {"overall":["all"]}
    for dim in ("conflict","need_clarification","family","difficulty"):
        by[dim] = sorted({str(t[dim]) for _,t in pairs})
    for dim, labels in by.items():
        for label in labels:
            subset = [(r,t) for r,t in pairs if dim=="overall" or str(t[dim])==label]
            for group in GROUPS:
                results = [r[group] for r,_ in subset]
                row = dict(dimension=dim,value=label,group=group, mode="simulated" if group=="manual" else "real_model",
                           trials=len(results),no_submission=sum(r["status"]!="submitted" for r in results),
                           hard_failed=sum(bool(r["score"]["failed"]) for r in results),
                           soft_na=sum(r["score"]["soft"] is None for r in results))
                for metric in METRICS:
                    vals = [metrics(r)[metric] for r in results if metrics(r)[metric] is not None]
                    row[metric+"_mean"],row[metric+"_median"] = stats(vals)
                yield row


def pair_rows(pairs):
    for a,b in combinations(GROUPS,2):
        for metric in METRICS:
            vals = [(metrics(r[a])[metric],metrics(r[b])[metric]) for r,_ in pairs]
            delta = [x-y for x,y in vals if x is not None and y is not None]
            avg,mid = stats(delta)
            yield dict(first=a,second=b,metric=metric,n=len(delta),mean_difference=avg,median_difference=mid,
                       first_higher=sum(d>0 for d in delta),equal=sum(d==0 for d in delta),
                       second_higher=sum(d<0 for d in delta))


def fmt(value):
    return "—" if value is None else format(value,".3f").rstrip("0").rstrip(".")


def publish(out,pairs,manifest):
    if not pairs:
        return
    long,wide = [],[]
    for r,t in pairs:
        common = dict(trial_id=r["id"],task_id=t["id"],batch=manifest["batch"],seed=t["seed"],created=t["now"],
                      request=t["request"],action=t["action"],conflict=t["conflict"],
                      need_clarification=t["need_clarification"],family=t["family"],difficulty=t["difficulty"],
                      snapshot_hash=t["snapshot_hash"],scoring_version=r["scoringVersion"],
                      real_started=r["evaluation"]["real"]["started"],real_finished=r["evaluation"]["real"]["finished"])
        combined = dict(common)
        for k in GROUPS:
            g = r[k]
            columns = dict(**metrics(g),status=g["status"],mode=g["mode"],model=g["model"],
                           api_calls=g["api_calls"],failed="、".join(g["score"]["failed"]))
            long.append(dict(common,group=k,**columns,submitted_action=g["action"],target=g["target"],
                             rows=json_text(g["rows"]),adjustments=json_text(g["adjustments"]),
                             checks=json_text(g["score"]["checks"]),usage=json_text(g["usage"])))
            combined.update({k+"_"+field:value for field,value in columns.items()})
        wide.append(combined)
    summary = list(summarize_rows(pairs))
    paired = list(pair_rows(pairs))
    write_table(out/"results_long.csv",long)
    write_table(out/"results_wide.csv",wide)
    write_table(out/"summary.csv",summary)
    write_table(out/"paired.csv",paired)
    batch = manifest["batch"]
    count = manifest["count"]
    seed = manifest["seed"]
    report = [
        "# 知序效果评估", "",
        f"批次 `{batch}`，当前完成 **{len(pairs)}/{count}** 个独立任务，提交状态见下表。", "",
        "## 方法", "",
        "Excel 对照由固定提示词和温度 0 的 DeepSeek 模拟，记为 `simulated`。没有真人被试或满意度问卷。",
        "Excel 先提交表格，再独立复核，最多返工两次。直出只获得首条请求及公共上下文。"
        "智能体按实际追问收到预先写好的答复，并通过本机知序预览和确认流程运行。",
        "三组共用基础课表、模拟时刻和评分版本 2。金标准由结构化任务在任何模型调用前生成，"
        "可行性见任务清单和日志。确认仅发生于隔离数据库。",
        "模拟时钟按学期内有日程的跨度分散到不同周次，周内随机增加 180–600 秒。"
        "实际调用起止时间另存。均值和中位数按有效数值计算，软偏好无适用项时显示空缺。"
        "未提交仍按实际无变更用同一函数评分，单独统计提交状态。", "",
        "## 任务分布", "",
        f"`manifest.json` 含 {count} 条生成任务的完整分布。实际执行的动作分布为 "
        + "，".join(f"{k} {v}" for k,v in Counter(t["action"] for _,t in pairs).items())
        + f"。冲突 {sum(t['conflict'] for _,t in pairs)} 条，需追问 {sum(t['need_clarification'] for _,t in pairs)} 条，"
          f"联动 {sum(bool(t['allowed_adjustments']) for _,t in pairs)} 条。", "",
        "## 结果", "",
        "指标用均值 / 中位数。硬约束和软偏好的单位为百分比。", "",
        "| 分层 | 组 | n | 轮次 | 修改 | 硬约束 | 软偏好 | 硬失败 | 未提交 | 软空缺 |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    strata = dict(overall="总体",conflict="时间冲突",need_clarification="需要追问",family="任务族",difficulty="难度")
    for row in summary:
        label = strata[row["dimension"]]
        if row["dimension"]!="overall":
            label += " · "+{"True":"是","False":"否"}.get(row["value"],row["value"])
        values = " | ".join(f"{fmt(row[k+'_mean'])} / {fmt(row[k+'_median'])}" for k in METRICS)
        report.append(f"| {label} | {LABELS[row['group']]} | {row['trials']} | {values} | "
                      f"{row['hard_failed']} | {row['no_submission']} | {row['soft_na']} |")
    report += ["","## 配对比较","","差为第一组减第二组。轮次和修改较少代表操作更少，硬约束和软偏好较高代表评分较高。","",
               "| 第一组 | 第二组 | 指标 | 配对数 | 差均值 / 中位数 | 第一组较高 / 持平 / 第二组较高 |",
               "|---|---|---|---:|---:|---:|"]
    for r in paired:
        report.append(f"| {LABELS[r['first']]} | {LABELS[r['second']]} | {r['metric']} | {r['n']} | "
                      f"{fmt(r['mean_difference'])} / {fmt(r['median_difference'])} | "
                      f"{r['first_higher']} / {r['equal']} / {r['second_higher']} |")
    report += ["","## 失败样本",""]
    failures = [(r,t,k) for r,t in pairs for k in GROUPS if r[k]["score"]["failed"]]
    for r,t,k in failures[:15]:
        report.append(f"- {t['id']}，{LABELS[k]}，{t['request']} —— "+"、".join(r[k]["score"]["failed"]))
    if not failures:
        report.append("当前已执行记录没有硬约束失败。")
    report += ["","## 局限与复现","",
               "名称按精确字符串匹配。同义改写可能失分。追问组有机会获得额外信息，"
               "预览后才告知的要求也只有交互组能听到。Excel 的复核与猜测由模型模拟，"
               "模型服务更新可能影响复现结果。基于一个学期，结果未外推到其他课表或人群。","",
               f"`python -X utf8 -m scripts.eval100 --seed {seed} --count {count} --resume`","",
               f"产物包括 `tasks_{count}.jsonl`、`manifest.json`、`results_long.csv`、"
               "`results_wide.csv`、`summary.csv`、`paired.csv`、"
               "`report.md`、`run_log.jsonl`、`api_report.csv` 和 `backups/`。"]
    (out/"report.md").write_text("\n".join(report)+"\n",encoding="utf-8")
