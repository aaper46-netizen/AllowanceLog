"""용돈 기록장 서버 - 1단계(기록·조회) + 2단계(예시 AI 응답).

표준 라이브러리만 사용한다: http.server + sqlite3.
실행: python server.py  →  http://127.0.0.1:8000
테스트용으로 다른 DB·포트를 쓰려면 환경변수 ALLOWANCE_DB, PORT를 지정한다.
"""

import json
import os
import re
import sqlite3
from datetime import datetime
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
DB_PATH = Path(os.environ.get("ALLOWANCE_DB") or BASE_DIR / "allowance.db")

HOST = "127.0.0.1"
PORT = int(os.environ.get("PORT") or 8000)

CATEGORIES = ("식비", "교통", "문화", "쇼핑", "기타")
MAX_AMOUNT = 1_000_000_000  # SQLite 정수 범위를 넘는 값으로 서버가 멈추지 않도록 막는 상한
MAX_BODY_BYTES = 10_000
DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")


def get_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with get_conn() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS expenses (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                spent_on   TEXT    NOT NULL,
                category   TEXT    NOT NULL,
                amount     INTEGER NOT NULL CHECK (amount >= 1),
                created_at TEXT    NOT NULL DEFAULT (datetime('now', 'localtime'))
            )
            """
        )


def validate_expense(payload):
    """검증 통과 시 (정리된 값, None), 실패 시 (None, 안내 문구)를 돌려준다."""
    if not isinstance(payload, dict):
        return None, "요청 형식이 올바르지 않습니다."

    raw_date = payload.get("date")
    if not isinstance(raw_date, str) or not raw_date.strip():
        return None, "날짜를 입력하세요."
    raw_date = raw_date.strip()
    # 'YYYY-MM-DD'만 허용하고, 2월 30일 같은 없는 날짜는 strptime에서 걸러진다.
    if not DATE_RE.fullmatch(raw_date):
        return None, "날짜는 YYYY-MM-DD 형식의 실제 날짜여야 합니다."
    try:
        spent_on = datetime.strptime(raw_date, "%Y-%m-%d").date()
    except ValueError:
        return None, "날짜는 YYYY-MM-DD 형식의 실제 날짜여야 합니다."

    category = payload.get("category")
    if category not in CATEGORIES:
        return None, "분류는 식비·교통·문화·쇼핑·기타 중에서 선택하세요."

    amount = payload.get("amount")
    if amount is None or amount == "":
        return None, "금액을 입력하세요."
    # bool은 int의 하위 타입이므로 따로 거른다. 1.5, "1000" 같은 값도 거부한다.
    if isinstance(amount, bool) or not isinstance(amount, int):
        return None, "금액은 1원 이상의 정수로 입력하세요."
    if amount < 1:
        return None, "금액은 1원 이상의 정수로 입력하세요."
    if amount > MAX_AMOUNT:
        return None, f"금액은 {MAX_AMOUNT:,}원 이하로 입력하세요."

    return {"date": spent_on.isoformat(), "category": category, "amount": amount}, None


def list_expenses():
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT id, spent_on, category, amount FROM expenses "
            "ORDER BY spent_on DESC, id DESC"
        ).fetchall()
        total = conn.execute("SELECT COALESCE(SUM(amount), 0) FROM expenses").fetchone()[0]
    items = [
        {"id": r["id"], "date": r["spent_on"], "category": r["category"], "amount": r["amount"]}
        for r in rows
    ]
    return {"items": items, "total": total}


def insert_expense(expense):
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO expenses (spent_on, category, amount) VALUES (?, ?, ?)",
            (expense["date"], expense["category"], expense["amount"]),
        )


def spending_stats():
    """분류별 합계·건수와 전체 합계·건수. 지출이 없으면 None."""
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT category, SUM(amount) AS total, COUNT(*) AS cnt FROM expenses "
            "GROUP BY category ORDER BY total DESC, cnt DESC"
        ).fetchall()
    if not rows:
        return None
    by_category = [{"category": r["category"], "total": r["total"], "count": r["cnt"]} for r in rows]
    return {
        "total": sum(c["total"] for c in by_category),
        "count": sum(c["count"] for c in by_category),
        "by_category": by_category,
    }


EXAMPLE_TIPS = {
    "식비": "배달·외식 횟수를 일주일에 한 번만 줄여 보세요.",
    "교통": "가까운 거리는 걷거나 자전거를 타서 교통비를 아껴 보세요.",
    "문화": "즐거움은 지키되, 이번 달 문화비 상한을 미리 정해 두세요.",
    "쇼핑": "사고 싶은 물건은 장바구니에 넣고 하루 뒤에 다시 결정해 보세요.",
    "기타": "'기타' 지출이 무엇이었는지 메모를 남겨 새는 돈을 찾아보세요.",
}


def example_advice(stats):
    """2단계용 예시 응답: 실제 AI 없이 저장된 지출 통계로 문장을 만든다."""
    top = stats["by_category"][0]
    share = round(top["total"] * 100 / stats["total"])
    average = round(stats["total"] / stats["count"])
    summary = (
        f"지금까지 {stats['count']}건, 총 {stats['total']:,}원을 썼어요. "
        f"가장 많이 쓴 분류는 {top['category']}로 {top['total']:,}원, 전체의 {share}%예요. "
        f"한 번에 평균 {average:,}원을 썼어요."
    )
    return {
        "source": "example",
        "label": "예시 응답",
        "summary": summary,
        "advice": EXAMPLE_TIPS[top["category"]],
    }


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(STATIC_DIR), **kwargs)

    extensions_map = {
        **SimpleHTTPRequestHandler.extensions_map,
        ".html": "text/html; charset=utf-8",
        ".css": "text/css; charset=utf-8",
        ".js": "text/javascript; charset=utf-8",
    }

    def send_json(self, status, data):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.split("?", 1)[0] == "/api/expenses":
            self.send_json(HTTPStatus.OK, list_expenses())
            return
        if self.path.startswith("/api/"):
            self.send_json(HTTPStatus.NOT_FOUND, {"error": "없는 경로입니다."})
            return
        super().do_GET()

    def do_POST(self):
        path = self.path.split("?", 1)[0]
        if path == "/api/advice":
            stats = spending_stats()
            if stats is None:
                # 지출이 없으면 AI(3단계에서는 유료 한도)를 쓰지 않고 바로 안내한다.
                self.send_json(HTTPStatus.BAD_REQUEST, {"error": "지출을 먼저 기록하세요."})
                return
            self.send_json(HTTPStatus.OK, example_advice(stats))
            return
        if path != "/api/expenses":
            self.send_json(HTTPStatus.NOT_FOUND, {"error": "없는 경로입니다."})
            return

        try:
            length = int(self.headers.get("Content-Length", 0))
        except ValueError:
            length = 0
        if length <= 0 or length > MAX_BODY_BYTES:
            self.send_json(HTTPStatus.BAD_REQUEST, {"error": "요청 형식이 올바르지 않습니다."})
            return

        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self.send_json(HTTPStatus.BAD_REQUEST, {"error": "요청 형식이 올바르지 않습니다."})
            return

        expense, error = validate_expense(payload)
        if error:
            self.send_json(HTTPStatus.BAD_REQUEST, {"error": error})
            return

        insert_expense(expense)
        self.send_json(HTTPStatus.CREATED, list_expenses())


def main():
    init_db()
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"용돈 기록장 서버 실행 중: http://{HOST}:{PORT}  (종료: Ctrl+C)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n서버를 종료합니다.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
