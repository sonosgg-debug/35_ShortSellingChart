#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
===============================================================================
35 ShortSellingChart Data Loader (data_loader.py)
===============================================================================
- 오라클 서버 SQLite 캐시 DB(krx_market_cache.db) 및 KIS 공용 토큰 연동
- 개별 종목 주가(OHLCV), 공매도 순보유잔고(33001), 공매도 거래실적(12002) 공급
- 로컬 pkl 디스크 캐시(data/cache)를 통한 초고속 즉시 반환 (KRX 트래픽 최소화)
- 중앙 자격증명 기반 무인 백그라운드 자동 인증 지원
===============================================================================
"""

import os
import sys
import time
import json
import pickle
import sqlite3
import datetime
from pathlib import Path
from dateutil.relativedelta import relativedelta
import requests
import pandas as pd
import numpy as np
from dotenv import load_dotenv

# 한국거래소(KRX) 정규 휴장일 및 법정 공휴일 (2024~2027)
KRX_HOLIDAYS = {
    # 2024
    '20240101', '20240209', '20240212', '20240301', '20240410', '20240501', '20240506',
    '20240515', '20240606', '20240815', '20240916', '20240917', '20240918', '20241001',
    '20241003', '20241009', '20241225', '20241231',
    # 2025
    '20250101', '20250128', '20250129', '20250130', '20250303', '20250501', '20250505',
    '20250506', '20250606', '20250815', '20251003', '20251006', '20251007', '20251008',
    '20251009', '20251225', '20251231',
    # 2026
    '20260101', '20260216', '20260217', '20260218', '20260302', '20260501', '20260505',
    '20260525', '20260603', '20260606', '20260817', '20260924', '20260925', '20261005',
    '20261009', '20261225', '20261231',
    # 2027
    '20270101', '20270208', '20270209', '20270210', '20270301', '20270503', '20270505',
    '20270513', '20270607', '20270816', '20270914', '20270915', '20270916', '20271004',
    '20271011', '20271225', '20271231'
}

BASE_DIR = Path(__file__).resolve().parent
CACHE_DIR = BASE_DIR / "data" / "cache"
CACHE_DIR.mkdir(parents=True, exist_ok=True)

# -----------------------------------------------------------------------------
# 1. 오라클 서버 SQLite 캐시 DB 경로 및 상태 확인
# -----------------------------------------------------------------------------
def get_krx_db_path() -> Path:
    """오라클 서버 및 로컬 환경의 krx_market_cache.db 위치 탐색"""
    env_db = os.getenv("KRX_CACHE_DB_PATH")
    if env_db and os.path.exists(env_db):
        return Path(env_db)

    # 1) 오라클 서버 경로
    server_db = Path("/home/ubuntu/apps/data/krx_market_cache.db")
    if server_db.exists():
        return server_db

    # 2) 로컬 PC 경로 (00 Bookmarks/data)
    local_db = BASE_DIR.parent / "00 Bookmarks" / "data" / "krx_market_cache.db"
    if local_db.exists():
        return local_db

    # 3) 앱 내부 data 폴더
    app_db = BASE_DIR / "data" / "krx_market_cache.db"
    if app_db.exists():
        return app_db

    return local_db

def get_db_status() -> dict:
    """캐시 DB 연결 상태 및 최신 수집 일자 확인"""
    db_path = get_krx_db_path()
    if not db_path.exists():
        return {"connected": False, "path": str(db_path), "latest_date": None, "stock_count": 0}
    try:
        conn = sqlite3.connect(str(db_path), timeout=5.0)
        cur = conn.cursor()
        cur.execute("SELECT MAX(date), COUNT(DISTINCT ticker) FROM stock_daily_market")
        row = cur.fetchone()
        latest_date, count = row if row else (None, 0)
        conn.close()
        return {
            "connected": True,
            "path": str(db_path),
            "latest_date": latest_date,
            "stock_count": count or 0
        }
    except Exception as e:
        return {"connected": False, "path": str(db_path), "error": str(e), "latest_date": None, "stock_count": 0}

# -----------------------------------------------------------------------------
# 2. 한투(KIS) 공용 토큰 확인 및 상태 반환
# -----------------------------------------------------------------------------
def get_kis_token_status() -> dict:
    """공용 KIS 토큰(kis_token.json) 유효성 및 만료 시간 확인"""
    candidates = [
        os.getenv("KIS_TOKEN_FILE"),
        "/home/ubuntu/apps/kis_token.json",
        str(BASE_DIR.parent / "00 API Key" / "kis_token.json"),
        r"D:\AI Investing\00 API Key\kis_token.json",
        str(BASE_DIR / "data" / "kis_token.json")
    ]
    now_ts = time.time()
    for p in candidates:
        if p and os.path.exists(p):
            try:
                with open(p, "r", encoding="utf-8") as f:
                    tok = json.load(f)
                exp = tok.get("expires_at", 0)
                if tok.get("access_token") and exp > now_ts + 60:
                    exp_dt = datetime.datetime.fromtimestamp(exp)
                    hours_left = round((exp - now_ts) / 3600, 1)
                    return {
                        "available": True,
                        "path": p,
                        "expires_at": exp_dt.strftime("%Y-%m-%d %H:%M"),
                        "hours_left": hours_left
                    }
            except Exception:
                pass
    return {"available": False, "path": None, "expires_at": None, "hours_left": 0}

def get_kis_access_token() -> str:
    """공용 KIS 토큰 문자열 반환"""
    status = get_kis_token_status()
    if status["available"]:
        with open(status["path"], "r", encoding="utf-8") as f:
            return json.load(f).get("access_token")
    return None

def _load_kis_credentials():
    """KIS AppKey 및 AppSecret 자동 로드"""
    if not os.getenv("KIS_APP_KEY") or not os.getenv("KIS_APP_SECRET"):
        load_dotenv()
        candidates = [
            Path("/home/ubuntu/apps/.env"),
            BASE_DIR.parent / "00 API Key" / "한국투자증권 API_kis.txt",
            Path(r"D:\AI Investing\00 API Key\한국투자증권 API_kis.txt"),
            BASE_DIR / ".env"
        ]
        for p in candidates:
            if p.exists():
                try:
                    with open(p, "r", encoding="utf-8") as f:
                        for line in f:
                            line = line.strip()
                            if "appkey" in line.lower() or "app_key" in line.lower() or line.startswith("KIS_APP_KEY="):
                                val = line.split("=" if "=" in line else ":", 1)[1].strip().strip('"').strip("'")
                                os.environ["KIS_APP_KEY"] = val
                            elif "appsecret" in line.lower() or "app_secret" in line.lower() or line.startswith("KIS_APP_SECRET="):
                                val = line.split("=" if "=" in line else ":", 1)[1].strip().strip('"').strip("'")
                                os.environ["KIS_APP_SECRET"] = val
                except Exception:
                    pass

# -----------------------------------------------------------------------------
# 3. KRX 백그라운드 자동 인증 (중앙 자격증명 자동 감지)
# -----------------------------------------------------------------------------
_krx_auth_initialized = False

def setup_krx_auth():
    """백그라운드 자동 KRX 로그인 세션 설정"""
    global _krx_auth_initialized
    if _krx_auth_initialized:
        return

    # 환경변수 주입 시도
    if not os.getenv("KRX_ID") or not os.getenv("KRX_PW"):
        load_dotenv()
        env_candidates = [
            BASE_DIR / ".env",
            BASE_DIR.parent / "00 API Key" / "KRX ID&PW.txt",
            Path(r"D:\AI Investing\00 API Key\KRX ID&PW.txt"),
            Path("/home/ubuntu/apps/.env")
        ]
        for p in env_candidates:
            if p.exists():
                try:
                    with open(p, "r", encoding="utf-8") as f:
                        for line in f:
                            line = line.strip()
                            if line.startswith("KRX_ID=") or line.startswith("ID :") or line.startswith("ID:"):
                                os.environ["KRX_ID"] = line.split("=" if "=" in line else ":", 1)[1].strip().strip('"').strip("'")
                            elif line.startswith("KRX_PW=") or line.startswith("PW :") or line.startswith("PW:"):
                                os.environ["KRX_PW"] = line.split("=" if "=" in line else ":", 1)[1].strip().strip('"').strip("'")
                except Exception:
                    pass

    login_id = os.getenv("KRX_ID")
    login_pw = os.getenv("KRX_PW")
    if login_id and login_pw:
        try:
            import pykrx.website.comm.auth as krx_auth
            if hasattr(krx_auth, "login_krx"):
                krx_auth.login_krx(login_id, login_pw)
            _krx_auth_initialized = True
        except Exception as e:
            print(f"[KRX Auth Notice] {e}")

# -----------------------------------------------------------------------------
# 4. 날짜 연산 함수
# -----------------------------------------------------------------------------
def is_krx_trading_day(date_val) -> bool:
    """한국거래소(KRX) 정규 거래일 여부 판별 (주말 및 법정 공휴일/휴장일 제외)"""
    clean_date = str(date_val).replace('-', '').strip()
    try:
        dt = datetime.datetime.strptime(clean_date, "%Y%m%d")
        return (dt.weekday() < 5) and (clean_date not in KRX_HOLIDAYS)
    except Exception:
        return False

def get_latest_expected_trading_day(target_date: str = None) -> str:
    """가장 최근 거래 완료된 실제 KRX 정규 영업일 YYYY-MM-DD 반환"""
    from datetime import datetime as dt_cls, timezone, timedelta
    kst = timezone(timedelta(hours=9))
    now_kst = dt_cls.now(kst)

    if target_date:
        try:
            clean_date = str(target_date).replace('-', '').strip()
            cur_dt = dt_cls.strptime(clean_date, "%Y%m%d").date()
        except Exception:
            cur_dt = now_kst.date()
        for _ in range(60):
            if is_krx_trading_day(cur_dt):
                return cur_dt.strftime("%Y-%m-%d")
            cur_dt -= timedelta(days=1)
        return cur_dt.strftime("%Y-%m-%d")

    today = now_kst.date()
    if (now_kst.hour > 15 or (now_kst.hour == 15 and now_kst.minute >= 45)) and is_krx_trading_day(today):
        return today.strftime("%Y-%m-%d")

    cur_dt = today - timedelta(days=1)
    for _ in range(60):
        if is_krx_trading_day(cur_dt):
            return cur_dt.strftime("%Y-%m-%d")
        cur_dt -= timedelta(days=1)

    return cur_dt.strftime("%Y-%m-%d")

def calculate_dates(period):
    today = datetime.datetime.strptime(get_latest_expected_trading_day(), "%Y-%m-%d").date()
    if period == "1W":
        start_date = today - datetime.timedelta(weeks=1)
    elif period == "2W":
        start_date = today - datetime.timedelta(weeks=2)
    elif period == "1M":
        start_date = today - relativedelta(months=1)
    elif period == "3M":
        start_date = today - relativedelta(months=3)
    elif period == "6M":
        start_date = today - relativedelta(months=6)
    elif period == "1Y":
        start_date = today - relativedelta(years=1)
    elif period == "YTD":
        start_date = datetime.date(today.year, 1, 1)
    else:
        start_date = today - relativedelta(months=3)
        
    return start_date.strftime("%Y%m%d"), today.strftime("%Y%m%d")

# -----------------------------------------------------------------------------
# 5. 상장 종목 리스트 로드 (SQLite 캐시 DB 우선 로드)
# -----------------------------------------------------------------------------
def load_stock_tickers() -> pd.DataFrame:
    """전체 상장 종목 리스트 로드 (1순위 SQLite DB -> 2순위 로컬 CSV -> 3순위 내장 대표주)"""
    db_path = get_krx_db_path()
    if db_path.exists():
        try:
            conn = sqlite3.connect(str(db_path), timeout=5.0)
            query = """
            SELECT ticker as 티커, name as 종목 
            FROM stock_daily_market 
            WHERE date = (SELECT MAX(date) FROM stock_daily_market)
            ORDER BY ticker
            """
            df = pd.read_sql_query(query, conn)
            conn.close()
            if not df.empty:
                df['티커'] = df['티커'].astype(str).str.zfill(6)
                df.set_index('티커', inplace=True)
                return df
        except Exception as e:
            print(f"[DB Notice] load_stock_tickers fallback: {e}")

    # 2. 로컬 CSV
    csv_path = BASE_DIR / "krx_tickers.csv"
    if csv_path.exists():
        try:
            df = pd.read_csv(csv_path, dtype={'티커': str}, index_col='티커')
            if not df.empty and '종목' in df.columns:
                return df
        except Exception:
            pass

    # 3. 내장 대표주 (Fallback)
    fallback_data = {
        '005930': '삼성전자', '000660': 'SK하이닉스', '373220': 'LG에너지솔루션',
        '207940': '삼성바이오로직스', '005380': '현대차', '000270': '기아',
        '068270': '셀트리온', '105560': 'KB금융', '055550': '신한지주',
        '035420': 'NAVER', '005490': 'POSCO홀딩스', '012330': '현대모비스',
        '035720': '카카오', '028260': '삼성물산', '051910': 'LG화학',
        '086520': '에코프로', '247540': '에코프로비엠', '196170': '알테오젠',
        '036930': '주성엔지니어링', '006400': '삼성SDI', '032830': '삼성생명',
        '015760': '한국전력', '329180': 'HD현대중공업', '010130': '고려아연',
        '033780': 'KT&G', '003550': 'LG', '018260': '삼성에스디에스',
        '017670': 'SK텔레콤', '030200': 'KT', '034730': 'SK',
        '323410': '카카오뱅크', '259960': '크래프톤'
    }
    return pd.DataFrame(list(fallback_data.items()), columns=['티커', '종목']).set_index('티커')

# -----------------------------------------------------------------------------
# 6. 개별 종목 주가(OHLCV) 로더 (네이버 모바일 금융 API)
# -----------------------------------------------------------------------------
def fetch_stock_ohlcv(start_date: str, end_date: str, ticker: str) -> pd.DataFrame:
    """네이버 모바일 금융 API 기반 주가 데이터 로드 (KRX 비접속, 240영업일 보장)"""
    clean_code = str(ticker).zfill(6)
    headers = {"User-Agent": "Mozilla/5.0"}
    all_items = []
    try:
        for page in range(1, 5):
            url = f"https://m.stock.naver.com/api/stock/{clean_code}/price?pageSize=60&page={page}"
            r = requests.get(url, headers=headers, timeout=3)
            if r.status_code == 200:
                items = r.json()
                if items and isinstance(items, list):
                    all_items.extend(items)
                else:
                    break
            else:
                break
    except Exception as e:
        print(f"[Naver API Notice] {clean_code}: {e}")

    if all_items:
        records = []
        for it in all_items:
            try:
                d_str = it['localTradedAt'].replace('-', '')
                if start_date <= d_str <= end_date:
                    close_p = float(str(it['closePrice']).replace(',', ''))
                    open_p = float(str(it.get('openPrice', close_p)).replace(',', ''))
                    high_p = float(str(it.get('highPrice', close_p)).replace(',', ''))
                    low_p = float(str(it.get('lowPrice', close_p)).replace(',', ''))
                    vol = float(str(it.get('accumulatedTradingVolume', 0)).replace(',', ''))
                    records.append({
                        '날짜': it['localTradedAt'],
                        '시가': open_p,
                        '고가': high_p,
                        '저가': low_p,
                        '종가': close_p,
                        '거래량': vol
                    })
            except Exception:
                continue

        if records:
            df = pd.DataFrame(records)
            df['날짜'] = pd.to_datetime(df['날짜'])
            df.set_index('날짜', inplace=True)
            df.sort_index(inplace=True)
            return df

    # Fallback to PyKRX if Naver has issue
    try:
        from pykrx import stock
        df = stock.get_market_ohlcv_by_date(start_date, end_date, clean_code)
        if not df.empty:
            df.index = pd.to_datetime(df.index)
            return df
    except Exception:
        pass

    return pd.DataFrame()

# -----------------------------------------------------------------------------
# 7. 공매도 순보유잔고 로더 (디스크 캐싱 + 백그라운드 PyKRX)
# -----------------------------------------------------------------------------
def fetch_shorting_balance_with_cache(start_date: str, end_date: str, ticker: str) -> pd.DataFrame:
    """[33001] 개별종목 공매도 순보유잔고 데이터 가져오기 (디스크 캐싱 지원)"""
    clean_code = str(ticker).zfill(6)
    cache_file = CACHE_DIR / f"short_bal_{clean_code}_{start_date}_{end_date}.pkl"

    today_str = datetime.datetime.now().strftime("%Y%m%d")
    is_live = (end_date >= today_str)

    # 1. 디스크 캐시 확인
    if not is_live and cache_file.exists():
        try:
            with open(cache_file, "rb") as f:
                return pickle.load(f)
        except Exception:
            pass

    # 2. 백그라운드 자동 인증 후 PyKRX 호출
    setup_krx_auth()
    try:
        from pykrx import stock
        df = stock.get_shorting_balance_by_date(start_date, end_date, clean_code)
        if df is not None and not df.empty:
            df.index = pd.to_datetime(df.index)
            if not is_live:
                try:
                    with open(cache_file, "wb") as f:
                        pickle.dump(df, f)
                except Exception:
                    pass
            return df
    except Exception as e:
        print(f"[Short Bal Notice] {clean_code}: {e}")

    return pd.DataFrame()

# -----------------------------------------------------------------------------
# 8. 일별 공매도 거래실적 로더 (디스크 캐싱 + 백그라운드 PyKRX)
# -----------------------------------------------------------------------------
def fetch_shorting_trading_with_cache(start_date: str, end_date: str, ticker: str) -> tuple:
    """[12002] 일별 공매도 거래대금 및 거래량 가져오기 (디스크 캐싱 지원)"""
    clean_code = str(ticker).zfill(6)
    cache_file = CACHE_DIR / f"short_tr_{clean_code}_{start_date}_{end_date}.pkl"

    today_str = datetime.datetime.now().strftime("%Y%m%d")
    is_live = (end_date >= today_str)

    if not is_live and cache_file.exists():
        try:
            with open(cache_file, "rb") as f:
                data = pickle.load(f)
                return data.get("val", pd.DataFrame()), data.get("vol", pd.DataFrame())
        except Exception:
            pass

    setup_krx_auth()
    df_val = pd.DataFrame()
    df_vol = pd.DataFrame()
    try:
        from pykrx import stock
        df_val = stock.get_shorting_value_by_date(start_date, end_date, clean_code)
        df_vol = stock.get_shorting_volume_by_date(start_date, end_date, clean_code)
        if df_val is not None and not df_val.empty:
            df_val.index = pd.to_datetime(df_val.index)
        if df_vol is not None and not df_vol.empty:
            df_vol.index = pd.to_datetime(df_vol.index)

        if not is_live and df_val is not None and not df_val.empty:
            try:
                with open(cache_file, "wb") as f:
                    pickle.dump({"val": df_val, "vol": df_vol}, f)
            except Exception:
                pass
    except Exception as e:
        print(f"[Short Tr Notice] {clean_code}: {e}")

    return df_val, df_vol

# -----------------------------------------------------------------------------
# 9. 공매도 순보유잔고 및 주가 결합 처리
# -----------------------------------------------------------------------------
def fetch_and_process_balance_data(start_date: str, end_date: str, ticker: str):
    """[33001] 개별종목 공매도 순보유잔고 및 주가 병합"""
    try:
        df_price = fetch_stock_ohlcv(start_date, end_date, ticker)
        if df_price.empty:
            return pd.DataFrame(), None, "주가 데이터가 존재하지 않습니다."

        df_short = fetch_shorting_balance_with_cache(start_date, end_date, ticker)
        if df_short.empty:
            return pd.DataFrame(), None, "공매도 잔고 데이터가 존재하지 않습니다."

        df_price.index = pd.to_datetime(df_price.index)
        df_short.index = pd.to_datetime(df_short.index)

        # 주가 데이터 기준 left join
        df_combined = df_price[['종가']].rename(columns={'종가': '주가'}).join(df_short, how='left')

        # 공매도 순보유 잔고금액 (억원) 계산
        short_amt_cols = [c for c in df_short.columns if '금액' in c or '공매도금액' in c]
        if short_amt_cols:
            df_combined['공매도 순보유 잔고금액 (억원)'] = df_combined[short_amt_cols[0]] / 100_000_000.0
        elif len(df_short.columns) >= 3:
            df_combined['공매도 순보유 잔고금액 (억원)'] = df_combined.iloc[:, 3] / 100_000_000.0
        else:
            df_combined['공매도 순보유 잔고금액 (억원)'] = np.nan

        rename_cols = {
            '공매도잔고': '공매도 순보유 잔고수량 (주)',
            '상장주식수': '상장주식수 (주)',
            '비중': '공매도 비중 (%)'
        }
        df_combined.rename(columns=rename_cols, inplace=True)

        valid_short = df_combined[df_combined['공매도 순보유 잔고금액 (억원)'].notna()]
        latest_short_date = valid_short.index[-1] if not valid_short.empty else None
        latest_price_date = df_price.index[-1]

        missing_dates = [d for d in df_price.index if d > latest_short_date] if latest_short_date is not None else []

        meta = {
            'price_start': df_price.index[0],
            'price_end': latest_price_date,
            'short_start': valid_short.index[0] if not valid_short.empty else None,
            'short_end': latest_short_date,
            'missing_dates': missing_dates,
            'has_gap': len(missing_dates) > 0
        }

        return df_combined, meta, None
    except Exception as e:
        return pd.DataFrame(), None, f"데이터 로드 중 예외가 발생했습니다: {e}"

# -----------------------------------------------------------------------------
# 10. 일별 공매도 거래실적 및 주가 결합 처리
# -----------------------------------------------------------------------------
def fetch_and_process_trading_data(start_date: str, end_date: str, ticker: str):
    """[12002] 일별 공매도 거래실적(거래대금/거래량) 및 주가 병합"""
    try:
        df_price = fetch_stock_ohlcv(start_date, end_date, ticker)
        if df_price.empty:
            return pd.DataFrame(), None, "주가 데이터가 존재하지 않습니다."

        df_val, df_vol = fetch_shorting_trading_with_cache(start_date, end_date, ticker)

        df_price.index = pd.to_datetime(df_price.index)
        df_trading = df_price[['종가']].rename(columns={'종가': '주가'})

        if df_val is not None and not df_val.empty and len(df_val.columns) >= 3:
            df_val.index = pd.to_datetime(df_val.index)
            df_trading['공매도 거래대금 (억원)'] = df_val.iloc[:, 0] / 100_000_000.0
            df_trading['총 거래대금 (억원)'] = df_val.iloc[:, 1] / 100_000_000.0
            df_trading['공매도 거래대금 비중 (%)'] = df_val.iloc[:, 2]
        else:
            df_trading['공매도 거래대금 (억원)'] = np.nan
            df_trading['총 거래대금 (억원)'] = np.nan
            df_trading['공매도 거래대금 비중 (%)'] = np.nan

        if df_vol is not None and not df_vol.empty and len(df_vol.columns) >= 3:
            df_vol.index = pd.to_datetime(df_vol.index)
            df_trading['공매도 거래량 (주)'] = df_vol.iloc[:, 0]
            df_trading['총 거래량 (주)'] = df_vol.iloc[:, 1]
            df_trading['공매도 거래량 비중 (%)'] = df_vol.iloc[:, 2]
        else:
            df_trading['공매도 거래량 (주)'] = np.nan
            df_trading['총 거래량 (주)'] = np.nan
            df_trading['공매도 거래량 비중 (%)'] = np.nan

        meta = {
            'trading_start': df_trading.index[0],
            'trading_end': df_trading.index[-1]
        }
        return df_trading, meta, None
    except Exception as e:
        return pd.DataFrame(), None, f"거래실적 데이터 로드 중 예외가 발생했습니다: {e}"

def fetch_and_process_data(start_date: str, end_date: str, ticker: str):
    """하위 호환용 래퍼 함수"""
    return fetch_and_process_balance_data(start_date, end_date, ticker)
