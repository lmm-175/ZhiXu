"""实际调用 DeepSeek 直出与知序智能体，并按统一评分入口复算。"""
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from threading import Event
from time import perf_counter
import json
import re
import tempfile

from planner import deepseek
from planner.changes import assess, linked
from planner.domain import Problem, check, iso
from planner.service import Store, encode, submission_rows
from scripts.assessment.design import OUT, digest, inputs


GROUPS = ("manual", "direct", "agent")
LABELS = {"manual": "Excel 人工编辑", "direct": "DeepSeek 直出", "agent": "知序智能体"}


def actual_time():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


@contextmanager
def observe(log, group, calls):
    def observer(prompt, payload, call):
        call.update(prompt_hash=digest(prompt), payload_hash=digest(payload), number=len(calls) + 1)
        calls.append(call)
        log(event="api", group=group, **call)
    token = deepseek.CALL_OBSERVER.set(observer)
    try:
        yield
    finally:
        deepseek.CALL_OBSERVER.reset(token)


def is_format_error(error):
    return str(error) in ("DeepSeek 未返回完整 JSON，请重试。", "DeepSeek 响应不完整，请重试。")


def decode_submission(term, raw):
    from planner.changes import decode
    action = raw.get("action")
    check(action in ("add", "move", "delete"), "请指定提交操作")
    target = raw.get("target")
    check(target is None or isinstance(target, str), "目标标识格式有误")
    return dict(action=action, target=target, rows=submission_rows(term, raw),
                adjustments=decode(term, term["events"], raw.get("adjustments", [])))


def grade(term, task, submission):
    return assess(task["gold"], term["events"], submission["rows"], submission["action"],
                  submission.get("target"), submission.get("adjustments", []),
                  task["allowed_adjustments"], term["prefs"])[0]


def empty_score(error):
    return dict(hard=0.0, soft=None, failed=["未提交"], checks={}, softCount=0, softHits=0), error


def direct_submission(term, task, log):
    payload = dict(deepseek.context(term, iso(task["week"]), datetime.fromisoformat(task["now"])),
                   原始请求=task["request"])
    last_error = "两次提交均无法读取"
    for attempt in (1, 2):
        try:
            raw = deepseek.complete(deepseek.DIRECT, payload)
        except Problem as error:
            if not is_format_error(error):
                raise
            log(event="format_error", group="direct", phase="submission", attempt=attempt,
                reason=str(error))
            last_error = str(error)
            continue
        log(event="model_output", group="direct", phase="submission", attempt=attempt, output=raw)
        try:
            return decode_submission(term, raw), None
        except Problem as error:
            log(event="format_error", group="direct", phase="submission", attempt=attempt,
                reason=str(error))
            last_error = str(error)
    return None, last_error


def run_direct(term, task, log):
    calls = []
    started = actual_time()
    timer = perf_counter()
    with observe(log, "direct", calls):
        submission, error = direct_submission(term, task, log)
        if submission:
            score = grade(term, task, submission)
            result = dict(submission, status="submitted", firstPass=not score["failed"],
                          firstScore=score, score=score, rounds=1, steps=["发送请求"],
                          stepsCount=1, firstPlan=submission)
        else:
            score, message = empty_score(error)
            result = dict(action="none", target=None, rows=[], adjustments=[], status="no_submission",
                          firstPass=False, firstScore=score, score=score, rounds=1,
                          steps=["发送请求"], stepsCount=1, firstPlan=None, error=message)
    result.update(mode="real_model", source="DeepSeek 实测", model=deepseek.MODEL,
                  started=started, finished=actual_time(), elapsedMs=round((perf_counter() - timer) * 1000, 3),
                  api_calls=len(calls), usage=[call["usage"] for call in calls],
                  batch=task["_batch"], snapshot_hash=task["snapshot_hash"], case=task["id"])
    return result


def preview_submission(reply):
    plan = reply["plans"][0]
    return dict(action=reply["action"], target=(reply.get("old") or {}).get("id"),
                rows=plan["rows"], adjustments=linked(plan), plan=plan["name"])


def user_answer(reply, task):
    """按用户已给出的条件回答追问；只补充信息，不替模型指定具体空档。"""
    text = reply.get("message") or ""
    additions = []
    fields, gold = task["fields"], task["gold"]
    if re.search(r"冲突|怎么处理|怎么调整", text) and reply.get("options"):
        return "第1个"
    if re.search(r"几点|开考时间|考试时间", text):
        if fields.get("examTime"):
            additions.append("考试时间按原要求。")
        else:
            additions.append("考试具体几点还没定，复习在考试前一天结束即可，不用排到考试当天。")
    if re.search(r"从本周|哪一天开始|从哪天开始|只安排在考前", text):
        additions.append("从本周就可以开始，按原要求安排并在考试前完成。")
    if re.search(r"新增|调整.*删除|要新增", text):
        additions.append(f"新增学习安排，名称叫「{gold['title']}」，不调整或删除已有课程。")
    if re.search(r"薄弱|掌握|哪部分|哪些章节", text):
        additions.append("重点按常规考前复习安排即可，不用再问我具体薄弱章节。")
    if re.search(r"无法直接写入|无法满足|还差|最多可排|当前条件|希望调整哪些条件", text):
        if gold.get("suggested"):
            if gold.get("sessions"):
                additions.append(f"次数保持{gold['sessions']}次，每次不超过{gold.get('maxSession') or '原上限'}分钟；"
                                 "单次时长可以缩短，总量可以减少，只要次数、每次上限、考试前完成等要求不变，"
                                 "请直接给出可行方案。")
            else:
                additions.append("复习次数、每次时长和总量可以减少，每次不超过原上限，"
                                 "只要考试前完成、尽量原时段、不改已有课程，请直接给出可行方案。")
        else:
            additions.append("总时长、次数、日期范围和单次上限等硬要求不变，请只在原范围内调整具体空档或建议时长。")
    base = task.get("answer") or "按原要求继续；未指定的条件由你结合我的课表决定，不增加其他改动，也不再问我。"
    return ("；".join(additions) + " " + base).strip() if additions else base


def run_agent(term, rev, task, log):
    calls, first, first_score, revised = [], None, None, False
    started = actual_time()
    timer = perf_counter()
    rounds, steps, edits = 0, [], 0
    final_error = "模拟器已达到交互上限"

    def missing_result(error, turns=None):
        score, message = empty_score(error)
        return dict(action="none", target=None, rows=[], adjustments=[], status="no_submission",
                    firstPass=bool(first_score and not first_score["failed"]),
                    firstScore=first_score or score, score=score, rounds=rounds, steps=steps,
                    stepsCount=len(steps), edits=edits, error=message, firstPlan=first,
                    turns=turns or [])

    with observe(log, "agent", calls):
        with tempfile.TemporaryDirectory(prefix="zhixu-assess-") as temp:
            store = Store(Path(temp) / "trial.sqlite3", clock=lambda: datetime.fromisoformat(task["now"]))
            with store.db() as db:
                db.execute("DELETE FROM terms")
                db.execute("INSERT INTO terms VALUES (?,?,?)", (term["id"], rev, encode(term)))
            params = dict(term=term["id"], rev=rev, week=task["week"])
            message, previous, choice = task["request"], None, 0
            result = None
            for _ in range(9):
                try:
                    reply = store.dispatch("chat", dict(params, message=message, previous=previous,
                                                       choice=choice))
                except deepseek.ServiceError:
                    raise
                except Problem as error:
                    log(event="agent_rejected", group="agent", round=rounds + 1, message=message,
                        reason=str(error))
                    result = missing_result(str(error))
                    break
                rounds += 1
                steps.append("发送请求" if rounds == 1 else "追问或要求修订")
                if previous and choice is None:
                    edits += 1
                log(event="agent_turn", group="agent", round=rounds, message=message, reply=reply)

                following = None
                if reply.get("stage") == "preview":
                    submission = preview_submission(reply)
                    if first is None:
                        first = submission
                        first_score = grade(term, task, submission)
                        log(event="first_plan", group="agent", plan=submission,
                            score=first_score)
                        if first_score["failed"] and not revised:
                            revised = True
                            following = ("请重新核对原要求，修正预览里不满足的硬约束后再提交，"
                                         "不要改动其他日程，也不要增加额外条件。\n" + task["request"])
                if following is None:
                    if reply.get("draft"):
                        key = reply["draft"]
                        with store.db() as db:
                            check(db.execute("SELECT created FROM drafts WHERE id=?", (key,)).fetchone()[0]
                                  == task["now"], "草稿和任务模拟时钟不一致")
                        store.dispatch("confirm", dict(params, draft=key, choice=0))
                        confirmed, snapshot = store.trial(term["id"], key)
                        check(confirmed["created"] == task["now"], "确认和任务模拟时钟不一致")
                        agent = confirmed["agent"]
                        final = dict(action=confirmed["action"], target=confirmed["targetId"],
                                     rows=agent["rows"], adjustments=linked(agent),
                                     plan=confirmed.get("plan", ""),
                                     status="submitted", turns=snapshot["turns"])
                        score = grade(term, task, final)
                        steps.append("确认方案")
                        log(event="agent_confirm", group="agent", result=final, score=score)
                        result = dict(final, score=score, firstScore=first_score or score,
                                      firstPass=bool(first_score and not first_score["failed"]),
                                      rounds=rounds, steps=steps, stepsCount=len(steps), edits=edits,
                                      firstPlan=first)
                        result["confirmation_score"] = agent.get("score")
                        break
                    if reply.get("stage") in ("question", "decision"):
                        following = user_answer(reply, task)
                    else:
                        result = missing_result(reply.get("message") or "未生成可确认方案")
                        break
                previous = reply.get("draft") or reply.get("pending")
                if not previous:
                    result = missing_result(reply.get("message") or "没有可继续的草稿")
                    break
                message = following
                choice = None if reply.get("draft") else 0
            if result is None:
                result = missing_result(final_error)

    result.update(mode="real_model", source="知序实测", model=deepseek.MODEL,
                  started=started, finished=actual_time(),
                  elapsedMs=round((perf_counter() - timer) * 1000, 3), api_calls=len(calls),
                  usage=[call["usage"] for call in calls], batch=task["_batch"],
                  snapshot_hash=task["snapshot_hash"], case=task["id"])
    return result


def read_json(path):
    return json.loads(path.read_text("utf-8"))


def write_json(path, value):
    temp = path.with_suffix(path.suffix + ".part")
    temp.write_text(encode(value), encoding="utf-8")
    temp.replace(path)


def run_task(term, rev, task, meta, stop, *, force=False):
    folder = OUT / "runs" / task["id"]
    folder.mkdir(parents=True, exist_ok=True)
    task = dict(task, _batch=meta["batch"], snapshot_hash=meta["snapshot"])
    for group in ("direct", "agent"):
        if stop.is_set():
            return
        saved = folder / f"{group}.json"
        if saved.exists() and not force:
            current = read_json(saved)
            check(current.get("batch") == meta["batch"] and current.get("case") == task["id"],
                  f"已有{LABELS[group]}缓存属于其他批次")
            continue
        log_path = folder / f"{group}.jsonl"
        log_path.write_text("", encoding="utf-8")

        def log(**data):
            with log_path.open("a", encoding="utf-8") as stream:
                stream.write(encode(dict(at=actual_time(), **data)) + "\n")

        result = (run_direct(term, task, log) if group == "direct"
                  else run_agent(term, rev, task, log))
        check(result["batch"] == meta["batch"] and result["case"] == task["id"], "结果批次不一致")
        write_json(saved, result)
    print(f"{task['id']} {task['family']} done", flush=True)


def run_all(*, limit=None, only=None, workers=6, force=False):
    term, rev, meta, tasks = inputs()
    check(deepseek.MODEL == meta["model"] and deepseek.read_key(), "DeepSeek 未配置")
    selected = [t for t in tasks if (not only or t["id"] in only)]
    if limit:
        selected = selected[:limit]
    stop, errors = Event(), []

    def one(task):
        try:
            run_task(term, rev, task, meta, stop, force=force)
        except BaseException as error:
            stop.set()
            errors.append((task["id"], repr(error)))
            raise

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(one, task) for task in selected]
        for future in as_completed(futures):
            try:
                future.result()
            except BaseException:
                pass
    if errors:
        raise RuntimeError(f"评估运行中断：{errors[0][0]} {errors[0][1]}")
    print(f"completed {len(selected)} task(s)", flush=True)


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="运行新版效果评估实测")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--only", default="", help="逗号分隔的任务编号，例如 001,004,007")
    parser.add_argument("--workers", type=int, default=6)
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    only = {x.strip() for x in args.only.split(",") if x.strip()}
    run_all(limit=args.limit, only=only, workers=args.workers, force=args.force)
