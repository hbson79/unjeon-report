#!/usr/bin/env python3
"""운전개황보고 서버 (Python 3.8+ 표준 라이브러리만 사용, 외부 설치 불필요)

실행:  python3 server.py --host 0.0.0.0 --port 8080
접속:  http://<서버IP>:8080/
데이터: 같은 폴더의 reports.db (SQLite). 이 파일을 복사하면 백업됩니다.
"""
import argparse
import json
import re
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

BASE_DIR = Path(__file__).resolve().parent
HTML_FILE = BASE_DIR / "index.html"
STATIC = {  # 서버가 내려주는 정적 파일 (목록에 없는 파일은 제공하지 않음)
    "/manifest.webmanifest": "application/manifest+json",
    "/sw.js": "text/javascript; charset=utf-8",
    "/icon-192.png": "image/png",
    "/icon-512.png": "image/png",
    "/apple-touch-icon.png": "image/png",
}
MAX_BODY = 1_000_000
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
ITEM_RE = re.compile(r"^/api/reports/(\d+)$")
DB_PATH = BASE_DIR / "reports.db"


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def db():
    con = sqlite3.connect(DB_PATH, timeout=10)
    con.row_factory = sqlite3.Row
    return con


def init_db():
    with closing(db()) as con, con:
        con.execute(
            """CREATE TABLE IF NOT EXISTS reports (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                date TEXT NOT NULL,
                dia TEXT NOT NULL DEFAULT '',
                driver TEXT NOT NULL DEFAULT '',
                conductor TEXT NOT NULL DEFAULT '',
                trains TEXT NOT NULL DEFAULT '',
                data TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL)"""
        )
        con.execute("CREATE INDEX IF NOT EXISTS idx_reports_date ON reports(date)")


def to_full(row):
    data = json.loads(row["data"])
    data.update(id=str(row["id"]), createdAt=row["created_at"], updatedAt=row["updated_at"])
    return data


def to_summary(row):
    return {"id": str(row["id"]), "date": row["date"], "dia": row["dia"], "driver": row["driver"],
            "conductor": row["conductor"], "trains": row["trains"], "updatedAt": row["updated_at"]}


def columns(payload):
    crew = payload.get("crew") or {}
    segs = payload.get("segments") or []
    return (
        payload["date"],
        str(payload.get("dia") or ""),
        str(crew.get("driver") or ""),
        str(crew.get("conductor") or ""),
        " ".join(str(s.get("trainNo") or "") for s in segs if isinstance(s, dict)),
    )


def clean_payload(payload):
    if not isinstance(payload, dict):
        raise ValueError("JSON 객체가 필요합니다.")
    if not DATE_RE.match(str(payload.get("date") or "")):
        raise ValueError("날짜(YYYY-MM-DD)가 필요합니다.")
    if not isinstance(payload.get("segments", []), list):
        raise ValueError("segments 형식이 잘못되었습니다.")
    return {k: v for k, v in payload.items() if k not in ("id", "createdAt", "updatedAt")}


class Handler(BaseHTTPRequestHandler):
    server_version = "UnjeonReport/1.0"

    # ---------- 응답 도우미 ----------
    def send_json(self, status, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def error(self, status, msg):
        self.send_json(status, {"error": msg})

    def read_json(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > MAX_BODY:
            raise ValueError("요청 본문 크기가 올바르지 않습니다.")
        try:
            return json.loads(self.rfile.read(length).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ValueError("JSON 형식이 올바르지 않습니다.")

    def log_message(self, fmt, *args):
        print(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {self.client_address[0]} {fmt % args}")

    # ---------- 라우팅 ----------
    def do_GET(self):
        path = urlparse(self.path).path
        if path in ("/", "/index.html") or path in STATIC:
            ctype = STATIC.get(path, "text/html; charset=utf-8")
            body = (BASE_DIR / path.lstrip("/")).read_bytes() if path in STATIC else HTML_FILE.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(body)
        elif path == "/api/health":
            self.send_json(200, {"ok": True})
        elif path == "/api/reports":
            with closing(db()) as con:
                rows = con.execute("SELECT * FROM reports ORDER BY date DESC, id DESC").fetchall()
            self.send_json(200, [to_summary(r) for r in rows])
        elif (m := ITEM_RE.match(path)):
            with closing(db()) as con:
                row = con.execute("SELECT * FROM reports WHERE id=?", (int(m[1]),)).fetchone()
            self.send_json(200, to_full(row)) if row else self.error(404, "문서를 찾을 수 없습니다.")
        else:
            self.error(404, "없는 주소입니다.")

    def do_POST(self):
        if urlparse(self.path).path != "/api/reports":
            return self.error(404, "없는 주소입니다.")
        try:
            payload = clean_payload(self.read_json())
        except ValueError as e:
            return self.error(400, str(e))
        ts = now_iso()
        with closing(db()) as con, con:
            cur = con.execute(
                "INSERT INTO reports (date,dia,driver,conductor,trains,data,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?)",
                (*columns(payload), json.dumps(payload, ensure_ascii=False), ts, ts),
            )
            row = con.execute("SELECT * FROM reports WHERE id=?", (cur.lastrowid,)).fetchone()
        self.send_json(201, to_full(row))

    def do_PUT(self):
        m = ITEM_RE.match(urlparse(self.path).path)
        if not m:
            return self.error(404, "없는 주소입니다.")
        try:
            raw = self.read_json()
            payload = clean_payload(raw)
        except ValueError as e:
            return self.error(400, str(e))
        rid = int(m[1])
        with closing(db()) as con, con:
            row = con.execute("SELECT updated_at FROM reports WHERE id=?", (rid,)).fetchone()
            if not row:
                return self.error(404, "이미 삭제된 문서입니다.")
            if raw.get("updatedAt") != row["updated_at"]:
                return self.error(409, "다른 사용자가 먼저 수정했습니다. 목록에서 문서를 다시 열어주세요.")
            con.execute(
                "UPDATE reports SET date=?,dia=?,driver=?,conductor=?,trains=?,data=?,updated_at=? WHERE id=?",
                (*columns(payload), json.dumps(payload, ensure_ascii=False), now_iso(), rid),
            )
            row = con.execute("SELECT * FROM reports WHERE id=?", (rid,)).fetchone()
        self.send_json(200, to_full(row))

    def do_DELETE(self):
        m = ITEM_RE.match(urlparse(self.path).path)
        if not m:
            return self.error(404, "없는 주소입니다.")
        with closing(db()) as con, con:
            cur = con.execute("DELETE FROM reports WHERE id=?", (int(m[1]),))
        self.send_json(200, {"ok": True}) if cur.rowcount else self.error(404, "문서를 찾을 수 없습니다.")


def main():
    global DB_PATH
    ap = argparse.ArgumentParser(description="운전개황보고 서버")
    ap.add_argument("--host", default="127.0.0.1", help="다른 PC에서 접속하려면 0.0.0.0")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--db", default=str(DB_PATH), help="SQLite 파일 경로")
    args = ap.parse_args()
    DB_PATH = Path(args.db)
    init_db()
    httpd = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"운전개황보고 서버 시작: http://{args.host}:{args.port}/  (DB: {DB_PATH})")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n종료합니다.")


if __name__ == "__main__":
    main()
