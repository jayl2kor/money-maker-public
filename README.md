# Money Maker · X226H

X226H의 개장 판단 규칙과 모의 주문 엔진을 실행하고 대시보드에서 체결 내역을 확인할 수 있습니다. 예제는 합성 시세와 가상 신호를 사용합니다. 화면에 표시되는 금액과 수익률은 실제 투자 성과가 아닙니다.

## 시작하기

Python 3.12와 uv를 준비합니다. 대시보드는 Node.js 24.15 이상 24.x와 npm에서 실행할 수 있습니다. 프로젝트 루트에서 다음 명령을 실행하세요.

```sh
uv sync --frozen
cd web
npm ci --ignore-scripts
npm run dev
```

터미널에 표시된 로컬 주소를 엽니다. 개발 서버와 배포용 빌드는 실행 전에 예제 세 가지를 생성합니다. Python만 사용한다면 프로젝트 루트에서 `uv run --frozen python -m money_maker.demo`를 실행하세요. 결과 파일은 `web/public/simulation.json`입니다.

## 예제 읽기

세 가지 상황에서 정규장 390개 분봉을 순서대로 재생합니다. 화면 상단에서 시나리오를 선택하면 평가액, 고점 대비 낙폭, 체결 시각과 비용을 비교할 수 있습니다. 체결 시각은 뉴욕 시간으로 표시합니다.

| 시나리오 | 확인할 동작 |
| --- | --- |
| 신호 일치 | 개장 5분 시점까지 확인한 신호가 일치해 이른 장중 청산을 한 번 건너뜁니다. 예정된 청산은 유지합니다. |
| 신호 불일치 | 기존 장중 청산 일정과 손절 기준을 유지합니다. |
| 가격 급락 | 진입 후 손절 조건에 도달하면 다음 분봉에서 청산을 시도합니다. |

예제는 실계좌 연결, 증권사 인증, 시장 데이터 수집 기능을 포함하지 않습니다. 주문은 메모리에서 처리하며 예제 실행에 계좌나 API 키가 필요하지 않습니다.

## 코드 구성

- [X226H 판단 규칙](src/money_maker/strategy/x226h.py#L15)과 [입력 형식](src/money_maker/strategy/signals.py)은 실행 계획, 거래 시간, 확인 신호를 입력받습니다. `profile`은 조정된 계획과 진입 조건을 반환합니다. `Profile.stop`은 진입 체결 후 적용할 손절 기준을 계산합니다.
- [예제 신호](src/money_maker/demo.py#L49)는 미리 정한 일정과 가상 확인 신호를 제공합니다. 실시간 매매 신호를 생성하는 기능은 포함하지 않습니다.
- [주문 검증](src/money_maker/execution/risk.py#L200), [분봉별 체결](src/money_maker/execution/fill_model.py#L28), [모의 브로커](src/money_maker/execution/paper_broker.py#L67)와 [메모리 원장](src/money_maker/replay/in_memory_ledger.py#L65)은 독립적으로 사용할 수 있습니다.
- [대시보드](web/src/main.tsx)와 [평가액·낙폭 차트](web/src/charts/equity-drawdown-chart.tsx#L95)는 로컬에서 생성한 예제 결과를 표시합니다.

## 검증

프로젝트 루트에서 실행합니다.

```sh
uv run --frozen ruff format --check .
uv run --frozen ruff check .
uv run --frozen pyright
uv run --frozen lint-imports --no-cache
uv run --frozen pytest -W error --cov=money_maker --cov-fail-under=80
cd web
npm run lint
npm run typecheck
npm test
npm run build
```

저장소는 `.gitignore`에 명시한 파일만 기본 추적 대상으로 허용합니다. 새 소스 파일을 추가할 때는 해당 경로도 함께 등록하세요.
