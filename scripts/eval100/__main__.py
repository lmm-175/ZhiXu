"""Run with python -X utf8 -m scripts.eval100 from the project root."""
import argparse
from collections import Counter
from contextlib import closing
import csv
from datetime import datetime, timezone
from http.client import HTTPConnection
import io
import json
from pathlib import Path
import sqlite3
from threading import Thread
from urllib.parse import urlencode

from app import Handler, LocalServer
from planner import deepseek
from planner.domain import Problem, bounds, check
from planner.service import Store, encode

from .report import publish
from .runner import EXCEL, GROUPS, actual_time, execute
from .tasks import DEFAULT_SEED, digest, distribution, make_tasks


def readonly(path):
    return closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True))


def backup_database(path,out):
    backup = out/"backups"/("planner-"+datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")+".sqlite3")
    backup.parent.mkdir(parents=True,exist_ok=True)
    with readonly(path) as db, closing(sqlite3.connect(backup)) as copy:
        db.backup(copy)
        check(copy.execute("PRAGMA integrity_check").fetchone()==("ok",),"备份完整性检查失败")
    return backup


def source(path,term_id):
    with readonly(path) as db:
        rows = db.execute("SELECT id,rev,doc FROM terms ORDER BY rowid").fetchall()
        if not term_id:
            check(len(rows)==1,"数据库有多个学期，请用 --term 指定当前课表。")
            row = rows[0]
        else:
            row = next((r for r in rows if r[0]==term_id),None)
            check(row,"没有找到指定学期。")
        trials = db.execute("SELECT count(*) FROM trials WHERE term=?",(row[0],)).fetchone()[0]
    return json.loads(row[2]),row[1],trials


def insert_completed(store,term,rev,summary,snapshot):
    with store.db() as db:
        db.execute("BEGIN IMMEDIATE")
        saved = db.execute("SELECT rev,doc FROM terms WHERE id=?",(term["id"],)).fetchone()
        check(saved and saved[0]==rev and digest(json.loads(saved[1]))==snapshot["evaluation"]["snapshot_hash"],
              "基础课表已变化，停止写入。")
        return db.execute("INSERT INTO trials VALUES (?,?,?,?) ON CONFLICT(id) DO NOTHING",
                          (summary["id"],term["id"],encode(summary),encode(snapshot))).rowcount==1


def committed(store, term, tasks, batch):
    expected = {f"{batch}-{t['id']}":t for t in tasks}
    with store.db() as db:
        stored = db.execute("SELECT id,summary,snapshot FROM trials WHERE term=?",(term,)).fetchall()
    found = []
    for key,raw,snap in stored:
        if key not in expected:
            continue
        summary,snapshot = json.loads(raw),json.loads(snap)
        task = expected[key]
        check(summary.get("evaluation",{}).get("batch")==batch
              and digest(snapshot["evaluation"])==digest(task)
              and summary["created"]==task["now"] and summary["scoringVersion"]==2
              and all(summary.get(k,{}).get("snapshot_hash")==task["snapshot_hash"]
                      and summary[k]["scoringVersion"]==2 for k in GROUPS),
              f"现有记录 {key} 与本批任务不一致。")
        found.append((summary,task))
    found.sort(key=lambda pair:pair[0]["created"])
    return found


def http_report(store,term,batch):
    with LocalServer(("127.0.0.1",0),Handler) as server:
        server.store = store
        thread = Thread(target=server.serve_forever,daemon=True)
        thread.start()
        try:
            conn = HTTPConnection("127.0.0.1",server.server_port,timeout=15)
            try:
                conn.request("GET","/api/report?"+urlencode(dict(term=term,batch=batch)))
                response = conn.getresponse()
                data = response.read()
                check(response.status==200,f"报告接口返回 HTTP {response.status}")
                return data
            finally:
                conn.close()
        finally:
            server.shutdown()
            thread.join()


def export_check(store,term,tasks,manifest,out):
    pairs = committed(store,term,tasks,manifest["batch"])
    data = http_report(store,term,manifest["batch"])
    lines = list(csv.DictReader(io.StringIO(data.decode("utf-8-sig"))))
    check(len(lines)==3*len(pairs) and set(Counter(r["实验编号"] for r in lines).values())<={3},
          "API 导出组数与入库数据不一致")
    check(sum(r["执行方式"]=="simulated" for r in lines)==len(pairs),"API 导出缺少 Excel 模拟标记")
    (out/"api_report.csv").write_bytes(data)
    publish(out,pairs,manifest)
    return pairs


def verify_originals(path,backup):
    with readonly(path) as db, readonly(backup) as original:
        for table in ("terms","drafts"):
            check(db.execute(f"SELECT * FROM {table} ORDER BY id").fetchall()
                  ==original.execute(f"SELECT * FROM {table} ORDER BY id").fetchall(),
                  f"主库 {table} 与备份不同，可能已被应用编辑。")
        prior = original.execute("SELECT * FROM trials").fetchall()
        check(all(tuple(row)==db.execute("SELECT * FROM trials WHERE id=?",(row[0],)).fetchone()
                  for row in prior),"既有实验与备份不同。")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed",type=int,default=DEFAULT_SEED)
    parser.add_argument("--count",type=int,default=100)
    parser.add_argument("--limit",type=int)
    parser.add_argument("--dry-run",action="store_true")
    parser.add_argument("--resume",action="store_true")
    parser.add_argument("--db",type=Path,default=Path("data/planner.sqlite3"))
    parser.add_argument("--output",type=Path,default=Path("evaluation"))
    parser.add_argument("--term")
    args = parser.parse_args(argv)
    out = args.output
    out.mkdir(exist_ok=True,parents=True)
    manifest_path = out/"manifest.json"
    previous = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else None

    def log(**row):
        with (out/"run_log.jsonl").open("a",encoding="utf-8") as stream:
            stream.write(encode(dict(at=actual_time(),**row))+"\n")

    try:
        check(args.limit is None or args.limit>0,"--limit 必须大于 0")
        term,rev,existing = source(args.db,args.term)
        print(encode(dict(term=term["id"],bounds=list(map(str,bounds(term))),weeks=term["weeks"],
                          events=len(term["events"]),prefs=term["prefs"],history=term["history"],
                          existing_trials=existing)),flush=True)
        tasks = make_tasks(term,args.seed,args.count,log)
        for a,b in zip(tasks,tasks[1:]):
            gap = datetime.fromisoformat(b["now"])-datetime.fromisoformat(a["now"])
            check(gap.total_seconds()>=180,"模拟时间间隔不满足要求")
        batch = "eval-"+digest(tasks)[:24]
        manifest = dict(batch=batch,seed=args.seed,count=args.count,model=deepseek.MODEL,temperature=0,
                        term=term["id"],distribution=distribution(tasks),snapshot_hash=digest(term),
                        excel=dict(mode="simulated",prompt_hash=digest(EXCEL)))
        check(not previous or previous["batch"]==batch,"输出目录已有不同批次，请指定其他 --output。")
        if previous and previous.get("backup"):
            manifest["backup"] = previous["backup"]
        (out/f"tasks_{args.count}.jsonl").write_text("".join(encode(t)+"\n" for t in tasks),encoding="utf-8")
        manifest_path.write_text(json.dumps(manifest,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
        print(encode(manifest["distribution"]),flush=True)
        if args.dry_run:
            return 0

        check(deepseek.read_key(),"项目 config.json 没有配置 DeepSeek 密钥。")
        if not manifest.get("backup"):
            manifest["backup"] = str(backup_database(args.db,out).resolve())
            manifest_path.write_text(json.dumps(manifest,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
        backup = Path(manifest["backup"])
        verify_originals(args.db,backup)
        store = Store(args.db)
        done = committed(store,term["id"],tasks,batch)
        check(not done or args.resume,"本批已有结果，请用 --resume 续跑。")
        done_ids = {t["id"] for _,t in done}
        pending = [t for t in tasks if t["id"] not in done_ids][:args.limit]
        if pending:
            estimated = (5,9)
            seconds = done[0][0]["evaluation"]["real"]["seconds"] if done else None
            eta = f"，按样例耗时约 {len(pending)*seconds/60:.1f} 分钟" if seconds is not None else ""
            print(f"本次执行 {len(pending)} 条，估计调用 {len(pending)*estimated[0]}–{len(pending)*estimated[1]} 次{eta}。",flush=True)
        for t in pending:
            def entry(**row):
                log(batch=batch,task_id=t["id"],**row)
            entry(event="trial_start",request=t["request"],simulated_now=t["now"])
            try:
                summary,snapshot = execute(term,rev,t,batch,entry)
                if t["id"]==tasks[0]["id"]:
                    check(all(summary[k]["status"]=="submitted" for k in GROUPS),
                          "端到端样例未获得三组有效提交。详见日志。")
                    check(not summary["agent"]["score"]["failed"] and summary["agent"]["adjustments"],
                          "端到端样例的智能体联动未通过独立评分。详见日志。")
            except Problem as error:
                entry(event="trial_error",reason=str(error))
                raise
            inserted = insert_completed(store,term,rev,summary,snapshot)
            entry(event="trial_complete",inserted=inserted,real=summary["evaluation"]["real"])
            print(f"{t['id']} 完成，用时 {summary['evaluation']['real']['seconds']:.1f} 秒",flush=True)
            if t["id"]==tasks[0]["id"]:
                export_check(store,term["id"],tasks,manifest,out)
        results = export_check(store,term["id"],tasks,manifest,out)
        verify_originals(args.db,backup)
        print(f"验证通过，批次共 {len(results)}/{args.count} 条，API 导出 {3*len(results)} 行。",flush=True)
        return 0
    except (Problem, OSError, sqlite3.Error) as error:
        log(event="stop",reason=str(error))
        print(f"停止运行：{error}",flush=True)
        return 1


if __name__=="__main__":
    raise SystemExit(main())
