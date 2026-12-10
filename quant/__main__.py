"""CLI.

    python -m quant demo                      # 네트워크 없이 합성 데이터로 전체 파이프라인 확인
    python -m quant fetch-krx --start 2015-01-01 --end 2026-12-31
    python -m quant fetch-flows                # 수급 (KRX_ID/KRX_PW 필요), 패널의 거래일 기준
    python -m quant fetch-dart --start 2014-01-01 --end 2026-12-31   # 공시 (DART_API_KEY 필요)
    python -m quant import-csv legacy/backend/data
    python -m quant coverage
    python -m quant backtest [--config config.toml]
    python -m quant backtest --final          # 홀드아웃 검증 (전략 확정 후 1회)
    python -m quant signal --holdings 005930,000660
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
from datetime import datetime
from pathlib import Path

import pandas as pd

from .config import load_config
from .data import coverage_report, load_benchmark, load_csv_dir, load_panel, save_panel
from .data.loaders import attach_extras

log = logging.getLogger("quant")


def load_dotenv(path: str | Path = ".env") -> None:
    """로컬 .env 의 KEY=VALUE 를 환경변수로 (이미 설정된 값은 덮어쓰지 않음). 값은 출력하지 않는다."""
    import os
    p = Path(path)
    if not p.exists():
        return
    for line in p.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def _load(args, cfg) -> pd.DataFrame:
    panel = load_panel(args.panel or cfg.data.panel_path)
    return attach_extras(panel, cfg.data.flows_path, cfg.data.disclosures_path)


def _cfg(args):
    path = args.config if args.config else ("config.toml" if Path("config.toml").exists() else None)
    return load_config(path)


def _panel_warnings(panel: pd.DataFrame, cfg, prep, metrics, final: bool) -> list[str]:
    from .research import holdout_uses
    w = []
    last = panel["date"].max()
    ends = panel.groupby("ticker")["date"].max()
    if (ends < last - pd.Timedelta(days=60)).sum() == 0:
        w.append("패널에 중간에 사라진(상장폐지) 종목이 없습니다 → **생존 편향** 가능성. "
                 "`fetch-krx`(일별 전 종목 스냅샷)로 받은 데이터를 쓰세요.")
    avg_uni = prep.elig.sum(axis=1)
    avg_uni = avg_uni[avg_uni > 0].mean() if (avg_uni > 0).any() else 0
    if avg_uni < 50:
        w.append(f"평균 투자가능 종목 수 {avg_uni:.0f}개 — 횡단면 신호 평가에 너무 적습니다 (200개 이상 권장).")
    if metrics["ic"]["n"] < 60:
        w.append(f"평가 기간이 {metrics['ic']['n']}회뿐이라 통계적 결론이 약합니다.")
    if final and holdout_uses(cfg.research.trials_log) > 0:
        w.append("이 홀드아웃은 이미 열어본 적이 있습니다. 결과를 보고 전략을 고쳤다면 더 이상 독립 검증이 아닙니다.")
    return w


def cmd_backtest(args) -> int:
    from .pipeline import backtest, prepare
    from .report import equity_frame, render
    from .research import record_trial

    cfg = _cfg(args)
    panel = _load(args, cfg)
    bench = load_benchmark(cfg.data.benchmark_path) if cfg.data.benchmark_path else None
    prep = prepare(panel, cfg)
    result, metrics, window = backtest(panel, cfg, final=args.final, benchmark=bench, prepared=prep)
    warnings = _panel_warnings(panel, cfg, prep, metrics, args.final)
    text = render(metrics, cfg, window, args.final, warnings)
    record_trial(cfg.research.trials_log, cfg, metrics, args.final, args.note or "")

    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    tag = "final" if args.final else "research"
    (out / f"backtest_{tag}_{stamp}.md").write_text(text, encoding="utf-8")
    equity_frame(result.periods).to_csv(out / f"equity_{tag}_{stamp}.csv", index=False)
    result.holdings.to_csv(out / f"holdings_{tag}_{stamp}.csv", index=False)
    print(text)
    print(f"\n저장: {out}/backtest_{tag}_{stamp}.md")
    return 0


def cmd_signal(args) -> int:
    from .live import latest_signal, render_signal
    cfg = _cfg(args)
    panel = _load(args, cfg)
    holdings = [h.strip() for h in args.holdings.split(",") if h.strip()] if args.holdings else []
    sig = latest_signal(panel, cfg, holdings, args.asof)
    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / "signal_latest.json").write_text(json.dumps(sig, ensure_ascii=False, indent=2), encoding="utf-8")
    text = render_signal(sig)
    (out / "signal_latest.md").write_text(text, encoding="utf-8")
    print(text)
    return 0


def cmd_demo(args) -> int:
    from .config import load_config
    from .data.synthetic import make_market
    from .pipeline import backtest
    from .report import render

    overrides = {
        "universe": {"min_avg_value": 0.0},
        "backtest": {"start": "2016-06-01"},
        "model": {"kind": args.model},
        "research": {"holdout_start": "2020-06-01", "trials_log": str(Path(args.out_dir) / "demo_trials.jsonl"),
                     "n_permutations": 300, "n_bootstrap": 500},
    }
    cfg = load_config(None, overrides)
    panel = make_market(n_tickers=args.tickers, n_days=1600, alpha=args.alpha, seed=args.seed)
    from .data import validate_panel
    panel = validate_panel(panel)
    result, metrics, window = backtest(panel, cfg)
    print(render(metrics, cfg, window, False, [f"합성 데이터 (심어둔 알파={args.alpha}). 실제 시장 결과가 아님."]))
    return 0


def cmd_import_csv(args) -> int:
    panel = load_csv_dir(args.directory)
    path = save_panel(panel, args.out)
    print(f"{panel['ticker'].nunique()}종목, {len(panel)}행 → {path}")
    return 0


def cmd_fetch_krx(args) -> int:
    from .data.sources import fetch_pykrx_market
    panel, bench = fetch_pykrx_market(args.start, args.end, args.market)
    path = save_panel(panel, args.out)
    bench.rename_axis("date").rename("close").to_csv(args.bench_out)
    print(f"{panel['ticker'].nunique()}종목, {len(panel)}행 → {path}\n코스피 지수 → {args.bench_out}")
    print(f"config.toml 의 [data] benchmark_path = \"{args.bench_out}\" 로 지정하면 리포트에 지수 비교가 추가됩니다.")
    return 0


def cmd_fetch_fdr(args) -> int:
    from .data.sources import fetch_fdr
    tickers = [t.strip() for t in args.tickers.split(",") if t.strip()]
    panel = fetch_fdr(tickers, args.start, args.end)
    path = save_panel(panel, args.out)
    print(f"{panel['ticker'].nunique()}종목, {len(panel)}행 → {path}  (⚠️ 생존 편향 주의)")
    return 0


def cmd_fetch_flows(args) -> int:
    from .data.flows import fetch_krx_flows
    cfg = _cfg(args)
    panel = load_panel(args.panel or cfg.data.panel_path)
    days = pd.DatetimeIndex(sorted(panel["date"].unique()))
    if args.start:
        days = days[days >= pd.Timestamp(args.start)]
    if args.end:
        days = days[days <= pd.Timestamp(args.end)]
    flows = fetch_krx_flows(list(days))
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    flows.to_parquet(args.out, index=False)
    print(f"수급 {flows['date'].nunique()}일, {len(flows)}행 → {args.out}")
    print(f"config.toml 의 [data] flows_path = \"{args.out}\" 로 지정하세요.")
    return 0


def cmd_fetch_dart(args) -> int:
    from .data.disclosures import fetch_dart_disclosures
    disc = fetch_dart_disclosures(args.start, args.end)
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    disc.to_parquet(args.out, index=False)
    Path(args.out).with_suffix(".coverage").write_text(f"{args.start} {args.end}")
    print(f"공시 {len(disc)}건 ({args.start}~{args.end}) → {args.out}")
    print(f"config.toml 의 [data] disclosures_path = \"{args.out}\" 로 지정하세요.")
    return 0


def cmd_coverage(args) -> int:
    cfg = _cfg(args)
    panel = _load(args, cfg)
    print(coverage_report(panel).to_string(index=False))
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m quant", description="Quant AI — 검증 가능한 퀀트 엔진")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True)

    def common(sp):
        sp.add_argument("--config", help="TOML 설정 파일 (기본: ./config.toml 있으면 사용)")
        sp.add_argument("--panel", help="패널 파일 경로 (기본: config 의 data.panel_path)")
        sp.add_argument("--out-dir", default="reports")

    sp = sub.add_parser("backtest", help="워크포워드 백테스트 + 통계 검정 리포트")
    common(sp)
    sp.add_argument("--final", action="store_true", help="홀드아웃 구간으로 최종 검증 (1회만)")
    sp.add_argument("--note", help="시도 기록에 남길 메모 (무엇을 왜 바꿨는지)")
    sp.set_defaults(func=cmd_backtest)

    sp = sub.add_parser("signal", help="최신 거래일 기준 매수 후보·주문 수량")
    common(sp)
    sp.add_argument("--holdings", help="현재 보유 종목 코드 (쉼표 구분) — 버퍼 규칙 적용")
    sp.add_argument("--asof", help="기준일 (기본: 데이터 마지막 날)")
    sp.set_defaults(func=cmd_signal)

    sp = sub.add_parser("demo", help="합성 데이터로 파이프라인 시연 (네트워크 불필요)")
    sp.add_argument("--alpha", type=float, default=1.0, help="심어둘 알파 강도 (0이면 신호 없음)")
    sp.add_argument("--model", default="composite", choices=["composite", "ridge", "lgbm"])
    sp.add_argument("--tickers", type=int, default=150)
    sp.add_argument("--seed", type=int, default=0)
    sp.add_argument("--out-dir", default="reports")
    sp.set_defaults(func=cmd_demo)

    sp = sub.add_parser("import-csv", help="종목별 CSV 폴더 → 패널")
    sp.add_argument("directory")
    sp.add_argument("--out", default="cache/panel.parquet")
    sp.set_defaults(func=cmd_import_csv)

    sp = sub.add_parser("fetch-krx", help="pykrx 로 KRX 전 종목 일별 스냅샷 수집 (생존 편향 없음, 권장)")
    sp.add_argument("--start", required=True)
    sp.add_argument("--end", required=True)
    sp.add_argument("--market", default="ALL", choices=["ALL", "KOSPI", "KOSDAQ"])
    sp.add_argument("--out", default="cache/panel.parquet")
    sp.add_argument("--bench-out", default="cache/kospi.csv")
    sp.set_defaults(func=cmd_fetch_krx)

    sp = sub.add_parser("fetch-fdr", help="FinanceDataReader 로 지정 종목 수집 (생존 편향 주의)")
    sp.add_argument("--tickers", required=True, help="쉼표 구분 종목코드")
    sp.add_argument("--start", required=True)
    sp.add_argument("--end", required=True)
    sp.add_argument("--out", default="cache/panel.parquet")
    sp.set_defaults(func=cmd_fetch_fdr)

    sp = sub.add_parser("fetch-flows", help="KRX 외국인·기관 순매수대금 (KRX_ID/KRX_PW 필요)")
    common(sp)
    sp.add_argument("--start")
    sp.add_argument("--end")
    sp.add_argument("--out", default="cache/flows.parquet")
    sp.set_defaults(func=cmd_fetch_flows)

    sp = sub.add_parser("fetch-dart", help="DART 공시 목록 (DART_API_KEY 필요)")
    sp.add_argument("--start", required=True)
    sp.add_argument("--end", required=True)
    sp.add_argument("--out", default="cache/disclosures.parquet")
    sp.set_defaults(func=cmd_fetch_dart)

    sp = sub.add_parser("coverage", help="연도별 종목 수·결측률 점검")
    common(sp)
    sp.set_defaults(func=cmd_coverage)

    args = p.parse_args(argv)
    load_dotenv()
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    try:
        return args.func(args)
    except (FileNotFoundError, ValueError, KeyError, RuntimeError) as e:
        log.error("%s", e)
        return 1


if __name__ == "__main__":
    sys.exit(main())
