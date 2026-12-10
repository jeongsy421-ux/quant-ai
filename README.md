# Quant AI v2 — 검증 가능한 한국 주식 퀀트 엔진

기존 버전(`legacy/`)의 실패 원인을 분석해서 처음부터 다시 만든 버전이다.
무엇이 왜 실패했고 어떻게 고쳤는지는 **[docs/FAILURE_ANALYSIS.md](docs/FAILURE_ANALYSIS.md)** 에 정리했다.

설계 원칙: **수익을 내는 전략보다, 전략이 정말 수익을 내는지 정직하게 판정하는 시스템을 먼저 만든다.**

## 무엇을 하는가

1. KRX 전 종목 일별 데이터를 수집한다 (상장폐지 종목 포함 → 생존 편향 없음, 수정주가 보정)
2. 종목별 팩터(모멘텀, 단기 반전, 변동성, 52주 고가 등)를 날짜별 횡단면 순위로 계산한다
3. 워크포워드(purge + embargo)로 점수를 낸다. 모델은 `composite`(학습 없는 기준선), `ridge`, `lgbm` 중에서 고른다
4. 롱온리 상위 N종목을 **익일 시가에 체결**하고, 실제 회전율에 거래비용과 거래세를 부과한다
5. IC 순열검정, 블록 부트스트랩, Deflated Sharpe, 연도별 일관성 기준으로 **합격/불합격을 판정**한다
6. 합격한 전략만 같은 코드로 최신 매수 후보와 정수 주문 수량을 낸다

## 설치

```bash
python -m venv .venv
```

```bash
source .venv/bin/activate        # Windows: .venv\Scripts\activate
```

```bash
pip install -r requirements.txt
```

Python 3.11 이상이 필요하다.

## 사용법

### 0) 데이터 없이 시연 (합성 데이터)

```bash
python -m quant demo --alpha 1.0     # 알파를 심어 둔 시장 → 검출되어야 함
```

```bash
python -m quant demo --alpha 0       # 알파 없는 시장 → 반드시 불합격이어야 함
```

### 1) 데이터 수집 (권장: 생존 편향 없는 전 종목 스냅샷)

KRX 데이터 포털은 2025년부터 로그인이 필요하다. `.env.example`을 `.env`로 복사한 뒤
`KRX_ID`, `KRX_PW`(data.krx.co.kr 회원 계정)와 `DART_API_KEY`(opendart.fss.or.kr)를 채운다.
`.env`는 `.gitignore`에 들어 있다. 절대 커밋하지 말 것.

```bash
python -m quant fetch-krx --start 2014-01-01 --end 2026-12-31
```

`cache/panel.parquet`(종목 패널)와 `cache/kospi.csv`(지수)가 만들어진다. 하루 단위로 캐시되므로
중간에 끊겨도 다시 실행하면 이어서 받는다. 10년치면 시간이 꽤 걸린다.
KRX 접속 정책 때문에 pykrx가 실패하면 `fetch-fdr --tickers ...`를 대안으로 쓸 수 있다.
다만 이 경우 현재 상장 종목만 받게 되므로 생존 편향이 생기고, 리포트에 경고가 표시된다.

#### 수급 (외국인·기관 순매수대금, 과거 전 기간)

```bash
python -m quant fetch-flows          # 패널의 모든 거래일. 하루 4회 요청, 중단 후 이어받기 가능
```

#### 공시 이벤트 (뉴스 대체: 자사주, 증자·CB, 공급계약, 위험 공시)

```bash
python -m quant fetch-dart --start 2014-01-01 --end 2026-12-31
```

뉴스 기사를 쓰지 않는 이유: 네이버 뉴스 API는 최근 1,000건만 주기 때문에 과거 백테스트를 할 수 없다.
과거 데이터가 없는 피처는 학습 구간에서 사실상 상수가 된다. v1이 수급 데이터에서 실패한 방식이 바로 이것이다.
공시는 기업 뉴스의 1차 출처이고 과거 전 기간을 받을 수 있다.

받은 뒤 `config.toml`에 `flows_path`, `disclosures_path`를 지정하면 아래 피처를 쓸 수 있다.

| 피처 | 의미 | 가설 방향 |
|---|---|---|
| `foreign_flow_5/20` | 외국인 순매수대금 / 거래대금 | + |
| `inst_flow_5/20` | 기관 순매수대금 / 거래대금 | + |
| `buyback_60` | 자사주 취득·소각 공시 | + |
| `dilution_120` | 유상증자·CB·BW·EB 공시 | − |
| `contract_20` | 단일판매·공급계약 공시 | + |
| `risk_120` | 불성실·관리종목·횡령·소송 등 | − |
| `disc_attention_5` | 최근 공시 건수 | ? |

데이터를 받은 기간 밖의 값은 0이 아니라 결측으로 둔다. 연구 구간 중 어느 해라도
피처 보유율이 50% 미만이면 백테스트를 거부한다(`min_feature_coverage`).

```bash
python -m quant coverage             # 연도별 종목 수와 결측률 점검
```

### 2) 설정

```bash
cp config.example.toml config.toml
```

`config.toml`에서 `[data] benchmark_path = "cache/kospi.csv"`를 지정하면 지수 비교가 추가된다.

### 3) 연구 구간 백테스트

```bash
python -m quant backtest --note "기준선: 모멘텀+반전+저변동성"
```

- 홀드아웃(`research.holdout_start`, 기본 2025-07-01) 이후 데이터는 사용하지 않는다.
- 결과는 `reports/`에 저장되고, 모든 실행은 `runs/trials.jsonl`에 기록된다.
  시도 횟수가 늘수록 Deflated Sharpe 기준이 엄격해진다. **이 파일은 지우지 말 것.**

### 4) 최종 검증 (전략을 확정한 뒤 단 한 번)

```bash
python -m quant backtest --final
```

### 5) 실전 신호

```bash
python -m quant signal --holdings 005930,000660
```

`reports/signal_latest.md`와 `reports/signal_latest.json`(대시보드 연동용)이 생성된다.
신호는 종가 기준이며, 다음 거래일 시가에 주문하는 것을 전제로 검증되었다.

## 합격 기준 (사전 고정)

| 기준 | 의미 |
|---|---|
| IC t-통계량 ≥ 2.0 | 점수가 실제로 수익률 순서를 맞힌다 |
| IC 순열검정 p < 0.05 | 우연이 아니다 |
| 비용 후 초과수익 95% CI 하한 > 0 | 거래비용을 내고도 벤치마크를 이긴다 |
| 연도별 초과수익 양수 ≥ 60% | 특정 해에만 운 좋게 맞은 것이 아니다 |
| Deflated Sharpe ≥ 0.95 | 여러 번 시도한 끝에 우연히 나온 결과가 아니다 |

## 200만원 계좌 참고

기본값 `top_n=10`이면 종목당 20만원이다. 주가가 20만원을 넘는 종목은 1주도 살 수 없어서 신호에 경고가 뜬다.
`top_n`을 5로 줄이면 백테스트도 5종목 기준으로 다시 해야 한다. 종목 수가 적을수록 변동성은 커진다.

## 구조

```
quant/
  config.py        설정 (단일 진실 공급원)
  data/            스키마·수정주가·로더·수집기(pykrx/FDR)·합성 데이터
  features.py      point-in-time 피처, T+1 시가 기준 라벨
  universe.py      날짜별 투자 가능 유니버스
  models.py        composite / ridge / lgbm
  walkforward.py   purge + embargo 워크포워드
  portfolio.py     롱온리 백테스트, 회전율 기반 비용
  evaluation.py    IC, 분위, 순열검정, 부트스트랩, DSR, 판정
  research.py      홀드아웃(락박스), 시도 기록
  live.py          실전 신호와 주문 수량
  report.py        마크다운 리포트
tests/             누수·체결·비용·홀드아웃·거짓 양성·검출력 테스트
legacy/            기존 코드 (참고용, 실행 대상 아님)
```

```bash
pip install pytest && python -m pytest
```

## 아직 하지 않은 것

- 기존 React 대시보드(`legacy/frontend`)를 새 엔진에 연결하는 일. `signal_latest.json`을 읽게 하면 된다.
- 뉴스 기사 감성: 과거 데이터를 무료로 받을 방법이 없다. 필요하면 지금부터 수집해 두고, 충분히 쌓인 뒤 검증한다.
- 자동 주문. 검증에 합격하고 소액 실전 확인을 거치기 전에는 하지 않는다.

> 투자 판단의 책임은 사용자에게 있다. 이 소프트웨어는 수익을 보장하지 않는다.
