#!/usr/bin/env python3
"""
매일 아침 국토교통부 아파트 매매 실거래가 API(일반/상세 자동 호환)와
한국부동산원 청약홈 API를 수집하여 data/latest.json 을 자동 생성합니다.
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

# 일반 자료 및 상세 자료 엔드포인트 모두 지원
MOLIT_ENDPOINTS = [
    "https://apis.data.go.kr/1613000/RTMSDataSvcAptTrade/getRTMSDataSvcAptTrade",
    "https://apis.data.go.kr/1613000/RTMSDataSvcAptTradeDev/getRTMSDataSvcAptTradeDev",
]
APPLYHOME_APT_ENDPOINT = "https://api.odcloud.kr/api/ApplyhomeInfoDetailSvc/v1/getAPTLttotPblancDetail"
APPLYHOME_REMNDR_ENDPOINT = "https://api.odcloud.kr/api/ApplyhomeInfoDetailSvc/v1/getRemndrLttotPblancDetail"


def normalize_text(text: str) -> str:
    if not text:
        return ""
    return re.sub(r"[\s()\[\]\-·]", "", text).lower()


def encode_service_key(raw_key: str) -> str:
    """이미 인코딩된 키든 디코딩된 키든 안전하게 URL 인코딩 문자열로 통일합니다."""
    if not raw_key:
        return ""
    decoded = urllib.parse.unquote(raw_key.strip())
    return urllib.parse.quote(decoded, safe="")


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


def detect_working_molit_endpoint(encoded_key: str) -> str:
    """일반/상세 API 중 현재 인증키로 정상 응답하는 엔드포인트를 자동 선택합니다."""
    test_ym = get_recent_months(2)[1]
    for ep in MOLIT_ENDPOINTS:
        url = f"{ep}?serviceKey={encoded_key}&LAWD_CD=41465&DEAL_YMD={test_ym}&pageNo=1&numOfRows=5"
        try:
            resp = requests.get(url, timeout=15)
            root = ET.fromstring(resp.text)
            auth_msg = root.findtext(".//returnAuthMsg")
            result_code = root.findtext(".//resultCode")
            if auth_msg:
                print(f"[INFO] 엔드포인트 점검 ({ep.split('/')[-1]}): {auth_msg}")
                continue
            if result_code in ("00", "000"):
                print(f"[INFO] 사용 가능한 실거래가 API 확인: {ep.split('/')[-1]}")
                return ep
        except Exception as exc:
            print(f"[WARN] 엔드포인트 점검 예외 ({ep.split('/')[-1]}): {exc}")
    return MOLIT_ENDPOINTS[0]


def fetch_molit_month(endpoint: str, encoded_key: str, lawd_cd: str, deal_ymd: str) -> list[dict]:
    url = f"{endpoint}?serviceKey={encoded_key}&LAWD_CD={lawd_cd}&DEAL_YMD={deal_ymd}&pageNo=1&numOfRows=1000"
    try:
        resp = requests.get(url, timeout=25)
        resp.raise_for_status()
    except Exception as exc:
        print(f"[WARN] MOLIT 요청 실패 ({lawd_cd}, {deal_ymd}): {exc}", file=sys.stderr)
        return []

    try:
        root = ET.fromstring(resp.text)
    except ET.ParseError as exc:
        print(f"[WARN] MOLIT XML 파싱 실패 ({lawd_cd}, {deal_ymd}): {exc}", file=sys.stderr)
        return []

    auth_msg = root.findtext(".//returnAuthMsg")
    if auth_msg:
        print(f"[WARN] 공공데이터포털 게이트웨이 오류 ({lawd_cd}, {deal_ymd}): {auth_msg}", file=sys.stderr)
        return []

    result_code = root.findtext(".//resultCode")
    if result_code and result_code not in ("00", "000"):
        result_msg = root.findtext(".//resultMsg") or ""
        print(f"[WARN] MOLIT API 오류 ({lawd_cd}, {deal_ymd}): {result_code} {result_msg}", file=sys.stderr)
        return []

    items = []
    for item in root.findall(".//item"):
        cdeal_type = (item.findtext("cdealType") or item.findtext("해제여부") or "").strip()
        if cdeal_type:
            continue

        apt_nm = (item.findtext("aptNm") or item.findtext("아파트") or "").strip()
        umd_nm = (item.findtext("umdNm") or item.findtext("법정동") or "").strip()
        deal_amount_str = (item.findtext("dealAmount") or item.findtext("거래금액") or "").replace(",", "").strip()
        exclu_ar_str = (item.findtext("excluUseAr") or item.findtext("전용면적") or "").strip()
        deal_year = (item.findtext("dealYear") or item.findtext("년") or "").strip()
        deal_month = (item.findtext("dealMonth") or item.findtext("월") or "").strip().zfill(2)
        deal_day = (item.findtext("dealDay") or item.findtext("일") or "").strip().zfill(2)
        floor = (item.findtext("floor") or item.findtext("층") or "").strip()
        build_year = (item.findtext("buildYear") or item.findtext("건축년도") or "").strip()
        dealing_gbn = (item.findtext("dealingGbn") or item.findtext("거래유형") or "").strip()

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
            "areaGroup": int(area_sqm),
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

        by_area = defaultdict(list)
        for t in matched:
            by_area[t["areaGroup"]].append(t)

        area_summaries = []
        for area_group in sorted(by_area.keys()):
            trades = by_area[area_group]
            latest = trades[0]
            prev = trades[1] if len(trades) > 1 else None
            diff_man = (latest["priceMan"] - prev["priceMan"]) if prev else 0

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
            "source": "국토교통부 실거래가 공개시스템",
        })

    return results, week_buckets


def fetch_applyhome_notices(decoded_key: str) -> list[dict]:
    if not decoded_key:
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
            "serviceKey": decoded_key,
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
            addr = row.get("HSSPLY_ADRES") or ""
            house_nm = row.get("HOUSE_NM") or ""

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

    status_rank = {"접수중": 0, "접수예정": 1, "예정": 2, "마감": 3}
    notices.sort(key=lambda x: (status_rank.get(x["status"], 9), abs(x["dDay"]) if x["dDay"] is not None else 9999))
    return notices


def main():
    with open(CONFIG_DIR / "profile.json", "r", encoding="utf-8") as f:
        profile = json.load(f)
    with open(CONFIG_DIR / "apartments.json", "r", encoding="utf-8") as f:
        apartments_cfg = json.load(f)

    raw_molit = os.environ.get("MOLIT_API_KEY", "").strip()
    raw_apply = (os.environ.get("APPLYHOME_API_KEY", "") or raw_molit).strip()

    if not raw_molit:
        print("[ERROR] MOLIT_API_KEY 환경변수가 설정되지 않았습니다.", file=sys.stderr)
        sys.exit(1)

    encoded_molit = encode_service_key(raw_molit)
    decoded_apply = urllib.parse.unquote(raw_apply)

    endpoint = detect_working_molit_endpoint(encoded_molit)
    min_area = float(profile.get("minAreaSqm", 84.0))
    lawd_codes = sorted({apt["lawdCd"] for apt in apartments_cfg["apartments"]})
    months = get_recent_months(6)

    print(f"[INFO] 실거래가 수집 시작: 지역코드={lawd_codes}, 조회기간={months[-1]}~{months[0]}, 최소면적={min_area}㎡", flush=True)
    raw_trades = []
    for code in lawd_codes:
        for ym in months:
            month_items = fetch_molit_month(endpoint, encoded_molit, code, ym)
            raw_trades.extend(month_items)
            print(f"  - {code} / {ym}: {len(month_items)}건", flush=True)

    if len(raw_trades) == 0:
        print("[ERROR] 수집된 실거래가 데이터가 0건입니다. 공공데이터포털 API 승인 상태(발급 후 1~2시간 소요) 또는 활용신청 API명을 확인해 주세요.", file=sys.stderr)
        sys.exit(1)

    apartments_data, week_buckets = aggregate_apartments(raw_trades, apartments_cfg, min_area)

    print("[INFO] 청약홈 분양정보 수집 시작...", flush=True)
    subscriptions = fetch_applyhome_notices(decoded_apply)
    print(f"  - 용인/성남/인접 청약 공고: {len(subscriptions)}건", flush=True)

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

    print(f"[DONE] {DATA_FILE} 저장 완료 (총 수집 거래 {len(raw_trades)}건)", flush=True)


if __name__ == "__main__":
    main()
