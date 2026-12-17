"""용돈 기록장 서버 - 기록·조회 + AI 소비 분석(OpenRouter 무료 모델).

표준 라이브러리만 사용한다: http.server + sqlite3 + urllib.
실행: python server.py  →  http://127.0.0.1:8000

환경변수(또는 같은 폴더의 .env):
  OPENROUTER_API_KEY  없으면 AI 버튼은 '예시 응답'만 보여준다.
  OPENROUTER_MODEL    무료 모델 ID(':free'로 끝나야 함). 없으면 DEFAULT_MODEL.
테스트용: ALLOWANCE_DB(DB 경로), PORT, ALLOWANCE_ENV_FILE(.env 경로),
          OPENROUTER_API_URL(가짜 OpenRouter 서버 주소).
"""

import json
import os
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"


def load_env_file(path):
    """KEY=VALUE 형식의 .env를 읽어 아직 없는 환경변수만 채운다. 값은 출력하지 않는다."""
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip().removeprefix("export ").strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if key and key not in os.environ:
            os.environ[key] = value


load_env_file(Path(os.environ.get("ALLOWANCE_ENV_FILE") or BASE_DIR / ".env"))

DB_PATH = Path(os.environ.get("ALLOWANCE_DB") or BASE_DIR / "allowance.db")

HOST = "127.0.0.1"
PORT = int(os.environ.get("PORT") or 8000)

# OpenRouter: 2026-12-17에 /api/v1/models에서 가격 0·':free'로 확인한 고정 버전 ID.
DEFAULT_MODEL = "google/gemma-4-31b-it:free"
OPENROUTER_API_URL = os.environ.get("OPENROUTER_API_URL") or "https://openrouter.ai/api/v1/chat/completions"
OPENROUTER_API_KEY = os.environ.get("OPENROUTER_API_KEY", "").strip()
OPENROUTER_MODEL = os.environ.get("OPENROUTER_MODEL", "").strip() or DEFAULT_MODEL
AI_TIMEOUT_SECONDS = 60
# 무료 한도: 하루 50회·분당 20회, 실패한 요청도 하루 횟수에 포함된다.
DAILY_LIMIT = 50
MINUTE_LIMIT = 20
_ai_lock = threading.Lock()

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
        # OpenRouter 호출 시도 기록(성공·실패 모두). 재시작해도 하루 횟수가 유지된다.
        conn.execute(
            "CREATE TABLE IF NOT EXISTS ai_calls (id INTEGER PRIMARY KEY AUTOINCREMENT, called_at REAL NOT NULL)"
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


class AIError(Exception):
    """화면에 그대로 보여줄 한국어 안내 문구와 HTTP 상태를 담는다."""

    def __init__(self, message, status=HTTPStatus.BAD_GATEWAY):
        super().__init__(message)
        self.message = message
        self.status = status


def reserve_ai_call():
    """한도 안이면 호출 1회를 기록하고, 넘으면 AIError를 던진다. 실패할 호출도 미리 센다."""
    now = time.time()
    day_start = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    with _ai_lock, get_conn() as conn:
        today = conn.execute("SELECT COUNT(*) FROM ai_calls WHERE called_at >= ?", (day_start,)).fetchone()[0]
        if today >= DAILY_LIMIT:
            raise AIError(f"오늘(UTC 기준) AI 분석 한도 {DAILY_LIMIT}회를 모두 썼습니다. 내일 다시 시도하세요.",
                          HTTPStatus.TOO_MANY_REQUESTS)
        last_minute = conn.execute("SELECT COUNT(*) FROM ai_calls WHERE called_at >= ?", (now - 60,)).fetchone()[0]
        if last_minute >= MINUTE_LIMIT:
            raise AIError(f"1분에 {MINUTE_LIMIT}회까지만 분석할 수 있습니다. 잠시 후 다시 시도하세요.",
                          HTTPStatus.TOO_MANY_REQUESTS)
        conn.execute("INSERT INTO ai_calls (called_at) VALUES (?)", (now,))


def build_messages(stats):
    """개별 지출(날짜·건별 금액)은 보내지 않고 집계값만 보낸다."""
    aggregate = {
        "총지출": stats["total"],
        "건수": stats["count"],
        "가장_많이_쓴_분류": stats["by_category"][0]["category"],
        "분류별": [
            {"분류": c["category"], "합계": c["total"], "건수": c["count"],
             "비율_퍼센트": round(c["total"] * 100 / stats["total"])}
            for c in stats["by_category"]
        ],
    }
    system = (
        "너는 학생의 용돈 소비 습관을 돌아보게 돕는 코치다. 금액 단위는 원이다. "
        '반드시 JSON 객체 하나만 출력한다: {"summary": "...", "advice": "..."}. '
        "summary는 한국어 2~3문장으로 소비 습관을 요약하고, 가장 많이 쓴 분류의 이름을 반드시 언급한다. "
        "advice는 실천할 수 있는 한국어 조언 한 문장이다."
    )
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": "지출 집계:\n" + json.dumps(aggregate, ensure_ascii=False)},
    ]


def parse_ai_content(content):
    """모델 출력에서 JSON 객체를 꺼내 summary·advice를 검증한다."""
    if not isinstance(content, str):
        raise AIError("AI 응답을 읽지 못했습니다. 다시 시도하세요.")
    start, end = content.find("{"), content.rfind("}")
    try:
        data = json.loads(content[start:end + 1]) if start != -1 and end > start else None
    except json.JSONDecodeError:
        data = None
    if not isinstance(data, dict):
        raise AIError("AI 응답 형식을 읽지 못했습니다. 다시 시도하세요.")
    summary, advice = data.get("summary"), data.get("advice")
    if not (isinstance(summary, str) and summary.strip() and isinstance(advice, str) and advice.strip()):
        raise AIError("AI 응답에 요약이나 조언이 비어 있습니다. 다시 시도하세요.")
    return summary.strip()[:600], advice.strip()[:200]


def openrouter_advice(stats):
    if not OPENROUTER_MODEL.endswith(":free"):
        # 유료 모델로 바뀌지 않도록 ':free' ID만 허용한다. 대체 모델 목록(models)도 보내지 않는다.
        raise AIError("무료 모델(ID가 ':free'로 끝나는 모델)만 사용할 수 있습니다. OPENROUTER_MODEL을 확인하세요.",
                      HTTPStatus.INTERNAL_SERVER_ERROR)
    reserve_ai_call()
    body = json.dumps({
        "model": OPENROUTER_MODEL,
        "messages": build_messages(stats),
        "response_format": {"type": "json_object"},
        "temperature": 0.4,
        "max_tokens": 600,
    }).encode("utf-8")
    req = urllib.request.Request(
        OPENROUTER_API_URL,
        data=body,
        method="POST",
        headers={
            "Authorization": f"Bearer {OPENROUTER_API_KEY}",
            "Content-Type": "application/json",
            "X-Title": "AllowanceLog",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=AI_TIMEOUT_SECONDS) as res:
            payload = json.loads(res.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        print(f"[AI] OpenRouter HTTP {e.code}")  # 키·요청 본문은 출력하지 않는다
        if e.code in (401, 403):
            raise AIError("OpenRouter API 키가 올바르지 않습니다. .env의 OPENROUTER_API_KEY를 확인하세요.")
        if e.code == 429:
            raise AIError("OpenRouter 무료 한도에 걸렸습니다. 잠시 후 다시 시도하세요.", HTTPStatus.TOO_MANY_REQUESTS)
        if e.code in (400, 404):
            raise AIError(f"모델 {OPENROUTER_MODEL}을(를) 사용할 수 없습니다. 무료 모델 ID를 확인하세요.")
        if e.code == 402:
            raise AIError("OpenRouter가 결제 문제로 요청을 거부했습니다.")
        raise AIError(f"OpenRouter 서버 오류입니다(HTTP {e.code}). 잠시 후 다시 시도하세요.")
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        print(f"[AI] OpenRouter 연결 실패: {type(e).__name__}")
        raise AIError("OpenRouter에 연결하지 못했습니다. 인터넷 연결을 확인하세요.")
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise AIError("OpenRouter 응답을 읽지 못했습니다. 다시 시도하세요.")

    if isinstance(payload, dict) and payload.get("error"):
        print("[AI] OpenRouter 응답에 error 포함")
        raise AIError("OpenRouter가 오류를 돌려주었습니다. 잠시 후 다시 시도하세요.")
    try:
        content = payload["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        raise AIError("AI 응답이 비어 있습니다. 다시 시도하세요.")
    summary, advice = parse_ai_content(content)
    served_model = payload.get("model") if isinstance(payload.get("model"), str) else OPENROUTER_MODEL
    return {
        "source": "openrouter",
        "label": served_model,
        "model": served_model,
        "summary": summary,
        "advice": advice,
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
            if not OPENROUTER_API_KEY:
                self.send_json(HTTPStatus.OK, example_advice(stats))
                return
            try:
                self.send_json(HTTPStatus.OK, openrouter_advice(stats))
            except AIError as e:
                # 실패 시 예시 응답으로 바꿔치기하지 않고 오류만 알린다.
                self.send_json(e.status, {"error": e.message})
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
    if OPENROUTER_API_KEY:
        print(f"AI 분석: OpenRouter 모델 {OPENROUTER_MODEL} (API 키 설정됨)")
    else:
        print("AI 분석: OPENROUTER_API_KEY 없음 → '예시 응답' 모드")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n서버를 종료합니다.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
