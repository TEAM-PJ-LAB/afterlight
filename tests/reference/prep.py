"""원본 데이터(data/raw)를 풀고, 분석용 중간 파일(data/derived/*.pkl)을 만든다.

입력 (data/raw, 서울 열린데이터광장에서 내려받은 그대로)
  LOCAL_PEOPLE_DONG_202512.zip                 행정동 단위 서울 생활인구(내국인), OA-14991
  seoul_purpose_admdong1_in_202512.zip         수도권 생활이동(성 연령별, 도착지 기준)-내국인, OA-22298
  서울시 상권분석서비스(추정매출-상권)_2025년.zip  OA-15572
  전국_행정동_코드정보.zip                       행정동 코드·이름
  일반음식점_중구.csv, 일반음식점_종로구.csv       서울시 일반음식점 인허가 정보, OA-16094

출력 (data/derived)
  mv.pkl     서울 도착 생활이동, 2025-12 (d_admdong_cd, time_cd, move_purpose, total_cnt, etl_ymd)
  sales.pkl  상권별·업종별 추정매출, 2025년 1~4분기
  rest.pkl   중구·종로구 영업 중 일반음식점 (영업상태코드 01)
"""
import os, sys, glob, zipfile
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from paths import RAW, EXT, DER
import pandas as pd


def unzip_all():
    for z in sorted(glob.glob(RAW + '*.zip')):
        with zipfile.ZipFile(z) as zf:
            for info in zf.infolist():
                name = info.filename
                if not info.flag_bits & 0x800:          # UTF-8 표시가 없으면 한글 이름은 cp949
                    try:
                        name = name.encode('cp437').decode('cp949')
                    except (UnicodeEncodeError, UnicodeDecodeError):
                        pass
                dest = os.path.join(EXT, name)
                if info.is_dir():
                    os.makedirs(dest, exist_ok=True)
                    continue
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                if not os.path.exists(dest) or os.path.getsize(dest) != info.file_size:
                    with zf.open(info) as src, open(dest, 'wb') as out:
                        out.write(src.read())
        print('unzipped', os.path.basename(z))


def build_mv():
    cols = ['d_admdong_cd', 'time_cd', 'move_purpose', 'total_cnt', 'etl_ymd']
    parts = []
    for f in sorted(glob.glob(EXT + 'seoul_purpose_admdong1_in_*.csv')):
        d = pd.read_csv(f, usecols=cols, dtype={'d_admdong_cd': str, 'time_cd': str, 'etl_ymd': str})
        parts.append(d[d.d_admdong_cd.str.startswith('11')])
    mv = pd.concat(parts, ignore_index=True)[cols]
    mv.to_pickle(DER + 'mv.pkl')
    print('mv.pkl', mv.shape)


def build_sales():
    f = [x for x in glob.glob(EXT + '*2025*.csv') if 'purpose' not in x and 'LOCAL' not in x]
    assert len(f) == 1, f
    s = pd.read_csv(f[0], encoding='cp949', dtype={'상권_코드': str, '서비스_업종_코드': str})
    s.to_pickle(DER + 'sales.pkl')
    print('sales.pkl', s.shape)


def build_rest():
    parts = []
    for gu in ['중구', '종로구']:
        d = pd.read_csv(RAW + f'일반음식점_{gu}.csv', encoding='cp949', dtype=str)
        d = d[d['영업상태코드'] == '01'].copy()
        d['gu'] = gu
        parts.append(d)
    r = pd.concat(parts)
    r.to_pickle(DER + 'rest.pkl')
    print('rest.pkl', r.shape)


if __name__ == '__main__':
    unzip_all()
    build_mv()
    build_sales()
    build_rest()
