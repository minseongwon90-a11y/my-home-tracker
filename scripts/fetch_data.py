#!/usr/bin/env python3
"""
매일 아침 국토교통부 아파트 매매 실거래가 API와 한국부동산원 청약홈 API를 수집하여
data/latest.json 을 자동 생성하는 스크립트입니다.

필요한 환경변수 (GitHub Repository Secrets):
  - MOLIT_API_KEY      : 공공데이터포털 일반 인증키 (국토교통부_아파트 매매 실거래가 자료)
  - APPLYHOME_API_KEY  : 공공데이터포털 일반 인증키 (한국부동산원_청약홈 분양정보 조회 서비스)
  * 두 API 모두 동일한 공공데이터포털 계정에서 발급받았다면 같은 키를 넣어도 됩니다.
"""

import json
import os
import re
import sys
import urllib.parse
import xml.etree.ElementTree as ET
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

KST = timezone(timedelta(hours=9))
ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = ROOT / "config"
DATA_FILE = ROOT / "data" / "latest.json"

MOLIT_ENDPOINT = "https://apis.data.go.kr/1613000/RTMSDataSvcAptTrade/getRTMSDataSvcAptTrade"
APPLYHOME_APT_ENDPOINT = "https://api.odcloud.kr/api/ApplyhomeInfoDetailSvc/v1/getAPTLttotPblancDetail"
APPLYHOME_REMNDR_ENDPOINT = "https://api.odcloud.kr/api/ApplyhomeInfoDetailSvc/v1/getRemndrLttotPblancDetail"


def normalize_text(text: str) -> str:
    if not text:
        return ""
    return re.sub(r"[\s()\[\]\-·]", "", text).lower()


def clean_api_key(raw_key: str) -> str:
    """URL 인코딩된 키와 디코딩된 키 모두 안전하게 처리합니다."""
    if not raw_key:
        return ""
    return urllib.parse.unquote(raw_key.strip())


def get_recent_months(num_months: int = 6) -> list[str]:
    now = datetime.now(KST)
    months = []
    year, month = now.year, now.month
    for _ in range(num_months):
        months.append(f"{year}{month:02d}")
        month -= 1
        if month == 0:
            month = 12
            year -= 1
    return months


def fetch_molit_month(api_key: str, lawd_cd: str, deal_ymd: str) -> list[dict]:
    """특정 법정동코드(5자리)와 연월(YYYYMM)의 아파트 매매 실거래가를 조회합니다."""
    params = {
        "serviceKey": api_key,
        "LAWD_CD": lawd_cd,
        "DEAL_YMD": deal_ymd,
        "pageNo": 1,
        "numOfRows": 1000,
    }
    try:
        resp = requests.get(MOLIT_ENDPOINT, params=params, timeout=20)
        resp.raise_for_status()
    except Exception as exc:
        print(f"[WARN] MOLIT 요청 실패 ({lawd_cd}, {deal_ymd}): {exc}", file=sys.stderr)
        return []

    items = []
    try:
        root = ET.fromstring(resp.text)
    except ET.ParseError as exc:
        print(f"[WARN] MOLIT XML 파싱 실패 ({lawd_cd}, {deal_ymd}): {exc}", file=sys.stderr)
        return []

    result_code = root.findtext(".//resultCode")
    if result_code and result_code not in ("00", "000"):
        result_msg = root.findtext(".//resultMsg") or ""
        print(f"[WARN] MOLIT API 오류 ({lawd_cd}, {deal_ymd}): {result_code} {result_msg}", file=sys.stderr)
        return []

    for item in root.findall(".//item"):
        cdeal_type = (item.findtext("cdealType") or "").strip()
        if cdeal_type:  # 해제(취소) 거래 제외
            continue

        apt_nm = (item.findtext("aptNm") or "").strip()
        umd_nm = (item.findtext("umdNm") or "").strip()
        deal_amount_str = (item.findtext("dealAmount") or "").replace(",", "").strip()
        exclu_ar_str = (item.findtext("excluUseAr") or "").strip()
        deal_year = (item.findtext("dealYear") or "").strip()
        deal_month = (item.findtext("dealMonth") or "").strip().zfill(2)
        deal_day = (item.findtext("dealDay") or "").strip().zfill(2)
        floor = (item.findtext("floor") or "").strip()
        build_year = (item.findtext("buildYear") or "").strip()
        dealing_gbn = (item.findtext("dealingGbn") or "").strip()

        if not (apt_nm and deal_amount_str and exclu_ar_str):
            continue

        try:
            price_man = int(deal_amount_str)
            area_sqm = float(exclu_ar_str)
        except ValueError:
            continue

        items.append({
            "lawdCd": lawd_cd,
            "umdNm": umd_nm,
            "aptNm": apt_nm,
            "priceMan": price_man,
            "priceEok": round(price_man / 10000.0, 2),
            "areaSqm": round(area_sqm, 2),
            "areaGroup": int(area_sqm),  # 예: 84.98 -> 84
            "dealDate": f"{deal_year}-{deal_month}-{deal_day}",
            "floor": floor,
            "buildYear": build_year,
            "dealingGbn": dealing_gbn,
        })
    return items


def match_apartment(trade: dict, apt_cfg: dict) -> bool:
    if trade["lawdCd"] != apt_cfg["lawdCd"]:
        return False
    cfg_umd = apt_cfg.get("umdNm", "")
    if cfg_umd and cfg_umd not in trade["umdNm"]:
        return False

    norm_apt = normalize_text(trade["aptNm"])
    for kw in apt_cfg.get("matchKeywords", []):
        if normalize_text(kw) not in norm_apt:
            return False
    for ex_kw in apt_cfg.get("excludeKeywords", []):
        if normalize_text(ex_kw) in norm_apt:
            return False
    return True


def build_week_buckets(num_weeks: int = 24) -> list[dict]:
    """최근 24주(월요일 시작 기준) 주차 목록을 생성합니다."""
    today = datetime.now(KST).date()
    this_monday = today - timedelta(days=today.weekday())
    buckets = []
    for i in range(num_weeks - 1, -1, -1):
        monday = this_monday - timedelta(weeks=i)
        sunday = monday + timedelta(days=6)
        buckets.append({
            "key": monday.strftime("%Y-%m-%d"),
            "label": monday.strftime("%m.%d"),
            "start": monday.strftime("%Y-%m-%d"),
            "end": sunday.strftime("%Y-%m-%d"),
        })
    return buckets


def aggregate_apartments(raw_trades: list[dict], apartments_cfg: dict, min_area: float) -> tuple[list[dict], list[dict]]:
    week_buckets = build_week_buckets(24)
    results = []

    for idx, apt in enumerate(apartments_cfg["apartments"]):
        matched = [
            t for t in raw_trades
            if t["areaSqm"] >= min_area and match_apartment(t, apt)
        ]
        matched.sort(key=lambda x: x["dealDate"], reverse=True)

        # 면적 그룹별(84, 101, 114 등) 정리
        by_area = defaultdict(list)
        for t in matched:
            by_area[t["areaGroup"]].append(t)

        area_summaries = []
        for area_group in sorted(by_area.keys()):
            trades = by_area[area_group]
            latest = trades[0]
            prev = trades[1] if len(trades) > 1 else None
            diff_man = (latest["priceMan"] - prev["priceMan"]) if prev else 0

            # 주간 추이 (해당 면적)
            weekly = []
            for wb in week_buckets:
                wk_trades = [t["priceEok"] for t in trades if wb["start"] <= t["dealDate"] <= wb["end"]]
                avg_val = round(sum(wk_trades) / len(wk_trades), 2) if wk_trades else None
                weekly.append(avg_val)

            area_summaries.append({
                "areaGroup": area_group,
                "areaLabel": f"{area_group}㎡",
                "latestPriceEok": latest["priceEok"],
                "latestPriceMan": latest["priceMan"],
                "latestDate": latest["dealDate"],
                "latestFloor": latest["floor"],
                "latestAreaExact": latest["areaSqm"],
                "diffMan": diff_man,
                "tradeCount6m": len(trades),
                "recentTrades": trades[:5],
                "weeklyAvgEok": weekly,
            })

        # 대표 면적(84㎡ 우선, 없으면 가장 작은 84+ 면적) 기준 주간 시리즈
        rep_weekly = [None] * len(week_buckets)
        if area_summaries:
            rep = next((a for a in area_summaries if a["areaGroup"] == 84), area_summaries[0])
            rep_weekly = rep["weeklyAvgEok"]

        results.append({
            "orderIndex": idx,
            "id": apt["id"],
            "stationId": apt["stationId"],
            "name": apt["name"],
            "lawdCd": apt["lawdCd"],
            "umdNm": apt["umdNm"],
            "buildYear": apt.get("buildYear"),
            "households": apt.get("households"),
            "areas": area_summaries,
            "representativeWeeklyEok": rep_weekly,
            "totalTrades6m": len(matched),
            "source": "국토교통부 실거래가 공개시스템 (RTMSDataSvcAptTrade)",
        })

    return results, week_buckets


def fetch_applyhome_notices(api_key: str) -> list[dict]:
    """한국부동산원 청약홈 분양정보(APT + 무순위)를 조회하여 용인/성남 중심 일정을 반환합니다."""
    if not api_key:
        return []

    today = datetime.now(KST).date()
    since_date = (today - timedelta(days=90)).strftime("%Y-%m-%d")
    notices = []

    endpoints = [
        ("APT 일반·특공", APPLYHOME_APT_ENDPOINT),
        ("무순위·잔여세대", APPLYHOME_REMNDR_ENDPOINT),
    ]

    for notice_type, url in endpoints:
        params = {
            "serviceKey": api_key,
            "page": 1,
            "perPage": 100,
            "cond[RCRIT_PBLANC_DE::GTE]": since_date,
        }
        try:
            resp = requests.get(url, params=params, timeout=20)
            resp.raise_for_status()
            payload = resp.json()
        except Exception as exc:
            print(f"[WARN] 청약홈 API 조회 실패 ({notice_type}): {exc}", file=sys.stderr)
            continue

        for row in payload.get("data", []):
            area_nm = row.get("SUBSCRPT_AREA_CODE_NM") or ""
            addr = row.get("HSSPLY_ADRES") or ""
            house_nm = row.get("HOUSE_NM") or ""

            # 용인시, 성남시 우선 포함 (경기 남부 인접 수원 광교도 참고 표기)
            region_tag = None
            if "용인" in addr or "용인" in house_nm:
                region_tag = "용인시"
            elif "성남" in addr or "분당" in addr or "성남" in house_nm:
                region_tag = "성남시"
            elif "수원" in addr and ("영통" in addr or "광교" in addr or "광교" in house_nm):
                region_tag = "수원시(광교 인접)"

            if not region_tag:
                continue

            rcept_start = row.get("RCEPT_BGNDE") or row.get("SUBSCRPT_RCEPT_BGNDE") or ""
            rcept_end = row.get("RCEPT_ENDDE") or row.get("SUBSCRPT_RCEPT_ENDDE") or ""
            spsply_start = row.get("SPSPLY_RCEPT_BGNDE") or ""
            przwner_de = row.get("PRZWNER_PRESNATN_DE") or ""
            pblanc_de = row.get("RCRIT_PBLANC_DE") or ""
            tot_cnt = row.get("TOT_SUPLY_HSHLDCO") or 0
            pblanc_url = row.get("PBLANC_URL") or "https://www.applyhome.co.kr"

            # D-Day 계산 (특별공급 시작일 또는 일반접수 시작일 기준)
            target_date_str = spsply_start or rcept_start
            d_day = None
            status = "예정"
            if target_date_str:
                try:
                    t_date = datetime.strptime(target_date_str[:10], "%Y-%m-%d").date()
                    d_day = (t_date - today).days
                    end_date = datetime.strptime(rcept_end[:10], "%Y-%m-%d").date() if rcept_end else t_date
                    if today > end_date:
                        status = "마감"
                    elif t_date <= today <= end_date:
                        status = "접수중"
                    else:
                        status = "접수예정"
                except ValueError:
                    pass

            notices.append({
                "id": f"{row.get('HOUSE_MANAGE_NO', '')}-{row.get('PBLANC_NO', '')}",
                "type": notice_type,
                "regionTag": region_tag,
                "houseName": house_nm,
                "address": addr,
                "totalSupply": tot_cnt,
                "noticeDate": pblanc_de,
                "specialStartDate": spsply_start,
                "receiptStartDate": rcept_start,
                "receiptEndDate": rcept_end,
                "winnerDate": przwner_de,
                "dDay": d_day,
                "status": status,
                "url": pblanc_url,
                "isYonginPriority": region_tag == "용인시",
                "source": "한국부동산원 청약홈 분양정보 API",
            })

    # 접수중 -> 접수예정(가까운 순) -> 마감(최근 순) 정렬
    status_rank = {"접수중": 0, "접수예정": 1, "예정": 2, "마감": 3}
    notices.sort(key=lambda x: (status_rank.get(x["status"], 9), abs(x["dDay"]) if x["dDay"] is not None else 9999))
    return notices


def main():
    with open(CONFIG_DIR / "profile.json", "r", encoding="utf-8") as f:
        profile = json.load(f)
    with open(CONFIG_DIR / "apartments.json", "r", encoding="utf-8") as f:
        apartments_cfg = json.load(f)

    molit_key = clean_api_key(os.environ.get("MOLIT_API_KEY", ""))
    applyhome_key = clean_api_key(os.environ.get("APPLYHOME_API_KEY", "") or os.environ.get("MOLIT_API_KEY", ""))

    if not molit_key:
        print("[ERROR] MOLIT_API_KEY 환경변수가 설정되지 않았습니다. GitHub Secrets를 확인해 주세요.", file=sys.stderr)
        sys.exit(1)

    min_area = float(profile.get("minAreaSqm", 84.0))
    lawd_codes = sorted({apt["lawdCd"] for apt in apartments_cfg["apartments"]})
    months = get_recent_months(6)

    print(f"[INFO] 실거래가 수집 시작: 지역코드={lawd_codes}, 조회기간={months[-1]}~{months[0]}, 최소면적={min_area}㎡")
    raw_trades = []
    for code in lawd_codes:
        for ym in months:
            month_items = fetch_molit_month(molit_key, code, ym)
            raw_trades.extend(month_items)
            print(f"  - {code} / {ym}: {len(month_items)}건")

    apartments_data, week_buckets = aggregate_apartments(raw_trades, apartments_cfg, min_area)

    print("[INFO] 청약홈 분양정보 수집 시작...")
    subscriptions = fetch_applyhome_notices(applyhome_key)
    print(f"  - 용인/성남/인접 청약 공고: {len(subscriptions)}건")

    now_kst = datetime.now(KST)
    output = {
        "updatedAt": now_kst.strftime("%Y-%m-%d %H:%M KST"),
        "updatedDate": now_kst.strftime("%Y-%m-%d"),
        "isSampleData": False,
        "dataSources": {
            "trades": "국토교통부 아파트 매매 실거래가 공개시스템 (apis.data.go.kr)",
            "subscriptions": "한국부동산원 청약홈 분양정보 조회 서비스 (api.odcloud.kr)"
        },
        "profile": profile,
        "stations": apartments_cfg["stations"],
        "defaultChartAptIds": apartments_cfg["defaultChartAptIds"],
        "weekLabels": [wb["label"] for wb in week_buckets],
        "weekKeys": [wb["key"] for wb in week_buckets],
        "apartments": apartments_data,
        "subscriptions": subscriptions,
    }

    DATA_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(output, f, ensure_ascii=False, indent=2)

    print(f"[DONE] {DATA_FILE} 저장 완료 (총 수집 거래 {len(raw_trades)}건)")


if __name__ == "__main__":
    main()
