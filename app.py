"""知序本机服务。运行 python app.py --open。"""
import argparse
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sys
import threading
import traceback
from urllib.parse import urlsplit, parse_qs, quote
import webbrowser

ROOT = Path(__file__).resolve().parent
APP_INFO = {"app":"zhixu-planner", "version":11}
sys.path.insert(0,str(ROOT/".deps"))
from planner.domain import Problem, check, bounds, iso
from planner.service import Store, encode
from planner.transfer import pdf_bytes, dump_csv

STATIC = {"/":("index.html","text/html"),"/style.css":("style.css","text/css"),
          "/main.js":("main.js","text/javascript"),"/ui.js":("ui.js","text/javascript"),
          "/assistant.js":("assistant.js","text/javascript"),"/trial.js":("trial.js","text/javascript"),
          "/helper.svg":("helper.svg","image/svg+xml"),"/logo.svg":("logo.svg","image/svg+xml")}


class LocalServer(ThreadingHTTPServer):
    # Windows 的 SO_REUSEADDR 允许两个进程同时绑定同一个地址。
    allow_reuse_address = os.name != "nt"


class Handler(BaseHTTPRequestHandler):
    def send(self, body, mime="application/json", status=200, filename=None):
        if isinstance(body,dict):
            body = encode(body).encode()
        self.send_response(status)
        self.send_header("Content-Type",mime+("; charset=utf-8" if mime!="application/pdf" else ""))
        self.send_header("Content-Length",str(len(body)))
        self.send_header("Cache-Control","no-store")
        self.send_header("X-Content-Type-Options","nosniff")
        self.send_header("Content-Security-Policy","default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; object-src 'none'; base-uri 'none'")
        if filename:
            self.send_header("Content-Disposition","attachment; filename*=UTF-8''"+quote(filename))
        self.end_headers()
        self.wfile.write(body)

    def route(self):
        port = self.server.server_port
        host = self.headers.get("Host","")
        check(host in (f"127.0.0.1:{port}",f"localhost:{port}"),"仅允许本机访问")
        check(self.headers.get("Origin","http://"+host)=="http://"+host,"不接受跨站请求")
        u = urlsplit(self.path)
        path = u.path
        q = {k:v[0] for k,v in parse_qs(u.query).items()}
        store = self.server.store
        if self.command=="POST":
            check(path.startswith("/api/") and self.headers.get_content_type()=="application/json","请求格式不正确")
            size = int(self.headers.get("Content-Length",0))
            check(1<=size<=2500000,"文件或请求过大，最大 2.5 MB")
            obj = json.loads(self.rfile.read(size))
            check(isinstance(obj,dict),"请求格式错误")
            return self.send(store.dispatch(path[5:],obj))
        if path in STATIC:
            name,mime = STATIC[path]
            return self.send((ROOT/"web"/name).read_bytes(), mime)
        if path=="/api/health":
            return self.send(APP_INFO)
        if path=="/api/state":
            return self.send(store.state(q.get("term")))
        if path=="/api/trial-calendar":
            return self.send(store.trial_calendar(q["term"],q["id"]))
        if path=="/api/template":
            term,_ = store.term(q["term"])
            row = dict(title="课程名称",date=term["start"],start=480,end=580,kind="课程",place="教学楼 101")
            return self.send(dump_csv([row]),"text/csv",filename="导入模板.csv")
        if path=="/api/export":
            term,_ = store.term(q["term"])
            week = iso(q["week"]) if "week" in q else None
            if week:
                a,b = bounds(term)
                check(a<=week<=b and week.weekday()==0,"周次无效")
            if q["format"]=="pdf":
                return self.send(pdf_bytes(term,week),"application/pdf",filename=term["name"]+".pdf")
            rows = sorted(term["events"],key=lambda e:(e["date"],e["start"]))
            if week:
                rows = [r for r in rows if 0 <= (iso(r["date"])-week).days < 7]
            return self.send(dump_csv(rows),"text/csv",filename=term["name"]+".csv")
        if path=="/api/report":
            return self.send(store.report(q["term"],batch=q.get("batch")),"text/csv",filename="三组评估明细-"+q["term"]+".csv")
        if path=="/assessment-report":
            report = ROOT/"data"/"assessment"/"交付"/"三组评估报告.html"
            check(report.is_file(),"中文可读报告尚未生成")
            return self.send(report.read_bytes(),"text/html")
        return self.send({"error":"未找到资源"},status=404)

    def do_GET(self):
        try:
            self.route()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        except Problem as e:
            self.send({"error":str(e)},status=400)
        except (TypeError,KeyError,ValueError,IndexError,AttributeError):
            self.send({"error":"数据格式有误，请核对输入后重试。"},status=400)
        except Exception:
            traceback.print_exc()
            self.send({"error":"服务处理失败，请查看本机运行窗口。"},status=500)

    do_POST = do_GET


def running_service(port):
    conn = HTTPConnection("127.0.0.1",port,timeout=2)
    try:
        conn.request("GET","/api/health")
        info = json.loads(conn.getresponse().read(256))
        return info if isinstance(info, dict) else {}
    except (OSError,ValueError):
        return {}
    finally:
        conn.close()


def serve():
    parser = argparse.ArgumentParser(description="知序 · 课程学习计划")
    parser.add_argument("--port",type=int,default=8765)
    parser.add_argument("--open",action="store_true")
    args = parser.parse_args()
    port = args.port
    while True:
        try:
            server = LocalServer(("127.0.0.1",port), Handler)
            break
        except OSError:
            info = running_service(port) if args.open else {}
            if info == APP_INFO:
                webbrowser.open(f"http://127.0.0.1:{port}/")
                return
            if port == 8765 and info.get("app") == APP_INFO["app"]:
                print("旧版知序正在运行，将在 8766 打开新版。")
                port = 8766
                continue
            print(f"无法使用端口 {port}，请关闭占用该端口的窗口或使用 --port 指定其他端口。")
            raise SystemExit(1)
    server.store = Store(ROOT/"data"/"planner.sqlite3")
    url = f"http://127.0.0.1:{server.server_port}/"
    print("知序已启动  "+url+"\n请保持此窗口运行。按 Ctrl+C 停止服务。",flush=True)
    if args.open:
        threading.Timer(.5,webbrowser.open,args=(url,)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    serve()
