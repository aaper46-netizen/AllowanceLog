# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## 프로젝트 개요

용돈 지출을 기록하고 합계와 AI 조언으로 소비 습관을 알아차리게 하는 1인용 웹앱(용돈 기록장). 화면(HTML/CSS/JS) → Python 서버 → SQLite 구조이며, 가상 데이터만 사용한다.

범위에서 제외: 로그인, 계좌 연동, 차트, 배포, 기록 수정·삭제.

## 실행

Python 표준 라이브러리만 쓰므로 설치할 패키지가 없다(requirements 파일 없음). 테스트·린트 도구는 아직 없다.

```
python server.py          # http://127.0.0.1:8000, 종료는 Ctrl+C
```

- 사용자 환경은 Windows + PowerShell이다. cmd 문법(`cd /d`, `%VAR%`)이 아니라 PowerShell 문법(`$env:VAR`)으로 안내한다.
- 서버는 끝나지 않는 프로세스이므로 확인용으로 실행할 때는 백그라운드로 띄운다.
- 데이터를 초기화하려면 서버를 끄고 `allowance.db`를 지운다(시작 시 `init_db()`가 테이블을 다시 만든다).
- 확인용 실행은 사용자의 `allowance.db`를 건드리지 않도록 환경변수로 DB와 포트를 분리한다: `ALLOWANCE_DB=<스크래치 경로>/test.db PORT=8765 python server.py`.
- Git Bash의 `curl -d '...'`에 한글을 직접 넣으면 UTF-8로 전송되지 않아 400이 난다. API 확인은 Python `urllib` 스크립트나 UTF-8 파일(`--data-binary @file`)로 한다.

## 구조

- `server.py` 하나가 정적 파일 서빙과 JSON API를 모두 맡는다(`SimpleHTTPRequestHandler` 하위 클래스, `static/`이 문서 루트).
  - `GET /api/expenses` → `{"items": [...], "total": n}`. 정렬은 `spent_on DESC, id DESC`.
  - `POST /api/expenses` → 저장 후 **갱신된 전체 목록과 합계**를 201로 돌려준다(화면은 이 응답으로 바로 다시 그린다). 검증 실패는 400 `{"error": "<한국어 안내 문구>"}`.
  - `POST /api/advice` → `{"source", "label", "summary", "advice"}`(+ 실제 AI면 `model`). 지출이 0건이면 AI를 부르지 않고 400 `{"error": "지출을 먼저 기록하세요."}`.
    - `OPENROUTER_API_KEY`가 없으면 `example_advice()`(`source: "example"`, `label: "예시 응답"`).
    - 키가 있으면 `openrouter_advice()`(`source: "openrouter"`, `model`은 응답의 모델 ID). 실패하면 `AIError` → 오류 JSON만 돌려주고 **예시 응답으로 바꿔치기하지 않는다**.
- OpenRouter 연동(`server.py`):
  - 키·모델은 서버 시작 시 `.env`(`load_env_file`, 이미 있는 환경변수가 우선)에서 읽는다. 키 값은 어디에도 출력하지 않는다.
  - 모델은 `DEFAULT_MODEL`(2026-12-17 `/api/v1/models`에서 가격 0으로 확인한 `:free` ID) 또는 `OPENROUTER_MODEL`. `:free`로 끝나지 않으면 호출을 거부하고, 대체 모델 목록(`models`)은 보내지 않는다. 무료 모델 목록은 바뀌므로 400/404가 나면 목록을 다시 확인한다.
  - 보내는 데이터는 `build_messages()`의 집계값(총액·건수·분류별 합계/건수/비율)뿐이다. 날짜나 개별 지출은 보내지 않는다.
  - 한도: `reserve_ai_call()`이 호출 **전에** `ai_calls` 테이블에 기록하고(실패도 포함) UTC 하루 50회·최근 60초 20회를 넘으면 429로 막는다.
- 테스트 전용 환경변수: `ALLOWANCE_DB`, `PORT`, `ALLOWANCE_ENV_FILE`(실제 `.env` 대신 쓸 경로), `OPENROUTER_API_URL`(가짜 OpenRouter 주소). 자동 테스트는 실제 `.env`를 읽지 않고 127.0.0.1의 가짜 서버만 부른다. 실제 OpenRouter 호출은 사용자가 요청할 때만 한다(실패도 하루 한도에 포함).
- 검증은 화면(`static/app.js`의 `validate()`)과 서버(`validate_expense()`) 양쪽에 있다. 서버 쪽이 기준이며, 규칙을 바꿀 때는 두 곳을 함께 맞춘다.
  - 날짜: `YYYY-MM-DD` 정규식 + `strptime`. `date.fromisoformat`은 3.11+에서 ISO 주 날짜(`2026-W50-1`) 등을 받아들이므로 쓰지 않는다.
  - 금액: JSON 정수만 허용(`bool`, 실수, 문자열 거부), 1 이상, `MAX_AMOUNT`(10억) 이하.
  - 분류: `CATEGORIES`(식비·교통·문화·쇼핑·기타). 바꾸면 `index.html`의 `<select>`도 맞춘다.
- 화면은 사용자 입력을 `textContent`로만 넣는다(`innerHTML` 사용 금지).
- 화면에 보이는 문구는 모두 한국어다.

## 단계별 진행 (PRD)

앞 단계의 완료 기준을 **사용자가 화면에서 직접 확인한 뒤에만** 다음 단계로 넘어간다. 각 단계를 구현한 뒤에는 실행 명령, 가상 입력 예시, 확인할 화면을 알려주고 멈춘다.

1. **기록·조회** (구현됨): 12,000원 + 3,500원 저장 → 2건, 합계 15,500원 / 빈 금액·0원 → 안내 문구, 목록 변화 없음 / 서버를 재시작하고 새로고침해도 데이터 유지.
2. **가짜 AI 응답** (구현·확인됨): AI 버튼 → 요약(2~3문장)과 한 줄 조언을 '예시 응답' 표시와 함께 보여줌 / 지출 0건이면 '지출을 먼저 기록하세요'.
3. **OpenRouter 무료 모델 연동** (구현됨, 실제 키 확인 대기): '예시 응답' 대신 실제 모델 이름 표시 / 식비가 가장 많으면 요약에 식비 언급 / API 키가 틀리면 오류 안내만 뜨고 기록·조회는 계속 작동.

AI 관련 제약:
- AI 호출은 Python 서버만 한다. API 키는 환경변수(`.env`)에 두고 화면 코드나 제출 파일에 넣지 않는다.
- 무료 한도는 하루 50회·분당 20회이며, 실패한 요청도 하루 횟수에 포함된다.

사용자가 요청하기 전에는 GitHub 공개(git 초기화·push 포함)를 하지 않는다.

## .gitignore 규칙

`.env`와 `.env.*`를 **둘 다** 유지한다. 예시 파일이 필요하면 `!.env.example` 예외 줄만 추가하고, 예시 파일에는 실제 API 키를 넣지 않는다. 그 밖에 `.playwright-mcp/`, 로컬 DB(`*.db` 등), 가상환경, 세션 내보내기 파일(`YYYY-MM-DD-*.txt`, `claude code 대화내용*.txt`, `session-exports/`)을 제외한다.


## 내가 추가한 프로젝트 규칙

- 앱 테스트는 가상 지출로만 하고, 캡처와 제출 자료에는 실제 지출 내역을 넣지 않는다.