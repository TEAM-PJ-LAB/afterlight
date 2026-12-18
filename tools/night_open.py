"""업태별 '밤 21~24시에도 영업 중일 비율'을 서울시 상권분석서비스 추정매출(OA-15572)로 추정한다.

    python tools/night_open.py data/raw/추정매출_상권.csv            # data/night_open.json 생성
    python tools/night_open.py 파일.csv --gu 중구 종로구               # (상권 이름에 구 이름이 있을 때) 지역만

근거: 인허가 데이터에는 영업시간이 없어, 지금은 반경 안 모든 가게가 밤에도 열려 있다고 본다(PRD 가정).
추정매출에는 서비스 업종별 시간대 매출이 있다. 시간당 매출이 저녁(17~21시)에 비해 밤(21~24시)에 얼마나 남는지를
'밤에도 문을 연 가게 비율'의 대리값으로 쓴다:  q = min(1, (21~24시 매출 ÷ 3시간) ÷ (17~21시 매출 ÷ 4시간)).
매출 '건수' 열이 있으면 건수를, 없으면 금액을 쓴다(건수가 손님 수에 더 가깝다).

허브는 data/night_open.json이 있으면 사장님 입력이 없는 가게의 빈 테이블을 q배로 줄여 자연 선택·이탈을 계산한다.
없으면 지금처럼 모두 열려 있다고 본다. 사장님이 등록한 가게는 영업시간을 직접 넣으므로 영향이 없다.
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# 일반음식점 인허가 '업태구분명' → 상권분석서비스 '서비스_업종_코드_명'
TYPE_MAP = {
    '한식': '한식음식점', '뷔페식': '한식음식점', '식육(숯불구이)': '한식음식점', '복어취급': '한식음식점',
    '냉면집': '한식음식점', '탕류(보신용)': '한식음식점', '횟집': '한식음식점',
    '중국식': '중식음식점', '일식': '일식음식점',
    '경양식': '양식음식점', '외국음식전문점(인도,태국등)': '양식음식점', '패밀리레스트랑': '양식음식점',
    '분식': '분식전문점', '김밥(도시락)': '분식전문점',
    '호프/통닭': '호프-간이주점', '정종/대포집/소주방': '호프-간이주점', '감성주점': '호프-간이주점',
    '라이브카페': '호프-간이주점',
    '통닭(치킨)': '치킨전문점', '패스트푸드': '패스트푸드점', '까페': '커피-음료', '전통찻집': '커피-음료',
    '키즈카페': '커피-음료', '제과점영업': '제과점',
}


def _read(path: str) -> list[dict]:
    if path.lower().endswith(('.xlsx', '.xls')):
        raise SystemExit(f'{path}: 엑셀 파일은 못 읽는다. 엑셀에서 "CSV UTF-8"로 저장해 넣는다')
    raw = open(path, 'rb').read()
    for enc in ('utf-8-sig', 'cp949', 'euc-kr'):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise SystemExit(f'{path}: 인코딩을 읽을 수 없음')
    return list(csv.DictReader(io.StringIO(text)))


def _col(cols: list[str], *pats) -> str | None:
    """열 이름 찾기. '시간대_21~24_매출_건수' 'TMZON_21_24_SELNG_CO' 등 변형을 정규식으로."""
    for p in pats:
        for c in cols:
            if re.search(p, c.replace(' ', ''), re.I):
                return c
    return None


def estimate(rows: list[dict], gu: list[str] | None = None) -> dict:
    if not rows:
        raise SystemExit('행이 없음')
    cols = list(rows[0].keys())
    kind = _col(cols, r'서비스_?업종_?코드_?명', r'SVC_INDUTY_CD_NM')
    area = _col(cols, r'상권_?코드_?명', r'TRDAR_CD_NM')
    use = 'count'
    night = _col(cols, r'시간대_?21~24_?매출_?건수', r'TMZON_21_24_SELNG_CO')
    eve = _col(cols, r'시간대_?17~21_?매출_?건수', r'TMZON_17_21_SELNG_CO')
    if not (night and eve):
        use = 'amount'
        night = _col(cols, r'시간대_?21~24_?매출_?금액', r'TMZON_21_24_SELNG_AMT')
        eve = _col(cols, r'시간대_?17~21_?매출_?금액', r'TMZON_17_21_SELNG_AMT')
    if not (kind and night and eve):
        raise SystemExit(f'필요한 열(서비스 업종, 17~21시·21~24시 매출)이 없음. 받은 열: {cols[:20]}…')
    sums: dict[str, list[float]] = {}
    masked, bad = 0, []
    for r in rows:
        if gu and area and not any(g in (r.get(area) or '') for g in gu):
            continue
        vals = [str(r[c] or '').replace(',', '').strip() for c in (night, eve)]
        if '*' in vals:                                  # 비식별 처리로 가린 값: 세고 뺀다
            masked += 1
            continue
        try:
            n, e = (float(v or 0) for v in vals)
        except ValueError:
            bad.append({c: r[c] for c in (kind, night, eve)})
            continue
        s = sums.setdefault(r[kind].strip(), [0.0, 0.0])
        s[0] += n; s[1] += e
    by_kind = {}
    for k, (n, e) in sums.items():
        if e > 0:
            by_kind[k] = round(min(1.0, (n / 3) / (e / 4)), 3)
    if bad:                                              # 숫자가 아닌 값: 형식이 다른 것이라 결과를 믿을 수 없다
        raise SystemExit(f'매출 값이 숫자가 아닌 행 {len(bad)}개(예 {bad[0]}). 파일 형식을 확인한다')
    if masked:
        print(f'! 가려진 값(*) 행 {masked}개는 빼고 계산했다', file=sys.stderr)
    if not by_kind:
        raise SystemExit('업종별 값을 하나도 계산하지 못함')
    tot_n = sum(v[0] for v in sums.values()); tot_e = sum(v[1] for v in sums.values())
    overall = round(min(1.0, (tot_n / 3) / (tot_e / 4)), 3) if tot_e else 1.0
    by_type = {t: by_kind.get(k, overall) for t, k in TYPE_MAP.items()}
    return {'by_type': by_type, 'default': overall, 'by_service': by_kind, 'basis': use,
            'formula': 'min(1, (21~24시 ÷ 3h) ÷ (17~21시 ÷ 4h))'}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('csv')
    ap.add_argument('--gu', nargs='*')
    ap.add_argument('--out', default=os.path.join(ROOT, 'data', 'night_open.json'))
    args = ap.parse_args(argv)
    res = estimate(_read(args.csv), args.gu)
    res['source'] = os.path.basename(args.csv)
    tmp = args.out + '.tmp'
    json.dump(res, open(tmp, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    os.replace(tmp, args.out)
    print(f'기준: 매출 {"건수" if res["basis"] == "count" else "금액"}, 전체 {res["default"]:.0%}')
    for k, v in sorted(res['by_service'].items(), key=lambda x: -x[1]):
        print(f'  {k}: 밤에도 영업 추정 {v:.0%}')
    print(f'저장: {args.out}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
