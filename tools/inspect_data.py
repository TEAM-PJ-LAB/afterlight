"""받은 녹화 파일에 실제로 어떤 필드가 들어 있는지 본다(형식을 미리 가정하지 않는다).

    python tools/inspect_data.py              # data/inbox
    python tools/inspect_data.py 받은폴더

파일(하위 폴더, zip·gz 안 포함)을 모두 읽어 필드 경로마다 몇 번 나왔는지와 값 예시를 출력한다.
분석에 필요한 것이 있는지 바로 표시한다:
  - 인구(AREA_PPLTN_*), 서울시 예측(FCST_*) → 백테스트(tools/backtest.py)
  - 상권·카드 결제로 보이는 필드(CMRCL, PAYMENT, SH_ 등) → 식사 전환 비율 α 추정
필드 이름은 여기서 확인한 실제 이름으로 분석 코드를 쓴다.
"""
from __future__ import annotations

import os
import sys
import tempfile
from collections import Counter, defaultdict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, 'tools'))

from afterlight import collector  # noqa: E402
import load_data  # noqa: E402

HINTS = {                                       # 위에서부터 먼저 맞는 묶음(FCST_PPLTN은 '예측')
    '예측': ('FCST',),
    '인구': ('PPLTN', 'AREA_NM', 'CONGEST'),
    '상권·결제(후보)': ('CMRCL', 'PAYMENT', 'PAY', 'SH_', 'RSB', 'SALES', 'SELNG'),
}


def walk(obj, path: str, seen: Counter, ex: dict):
    if isinstance(obj, dict):
        for k, v in obj.items():
            walk(v, f'{path}.{k}' if path else str(k), seen, ex)
    elif isinstance(obj, list):
        for v in obj:
            walk(v, path + '[]', seen, ex)
    else:
        seen[path] += 1
        if path not in ex and obj not in (None, ''):
            ex[path] = str(obj)[:40]


def main(argv=None) -> int:
    src = os.path.abspath((argv or sys.argv[1:] or [load_data.INBOX])[0])
    if not os.path.exists(src):
        print(f'없음: {src}')
        return 1
    seen, ex = Counter(), {}
    kinds, bad, unknown = Counter(), [], []
    nrows = nfc = 0
    skipped: dict = {}
    with tempfile.TemporaryDirectory() as tmp:
        for fp in load_data.unpack(src, tmp):
            k = load_data.kind_of(fp)
            kinds[k] += 1
            if k == 'unknown' and len(unknown) < 5:
                unknown.append((os.path.relpath(fp, tmp) if fp.startswith(tmp) else os.path.basename(fp),
                                load_data.WHY.get(fp), load_data.peek(fp)))
            if k != 'population':
                continue
            try:
                for o in collector.load_bytes(fp, open(fp, 'rb').read()):
                    walk(o, '', seen, ex)
                    for r in collector.parse(o, skipped=skipped):   # 실제로 읽히는 행 수(필드 이름만 보지 않는다)
                        nrows += 1
                        nfc += bool(r['fcst'])
            except (OSError, ValueError) as e:
                bad.append(f'{os.path.basename(fp)}: {e}')
    print(f'[파일] {src}: ' + ', '.join(f'{k} {n}개' for k, n in kinds.items()))
    for b in bad[:5]:
        print(f'  못 읽음: {b}')
    for name, why, lines in unknown:
        print(f'  ? 모르는 형식: {name}' + (f' ({why})' if why else ''))
        for ln in lines:
            print(f'      | {ln}')
    groups = defaultdict(list)
    for p in sorted(seen):
        leaf = p.split('.')[-1].replace('[]', '').upper()
        g = next((name for name, keys in HINTS.items() if any(k in leaf for k in keys)), '기타')
        groups[g].append(p)
    for g in ('인구', '예측', '상권·결제(후보)', '기타'):
        ps = groups.get(g, [])
        mark = '✓' if ps else '✗'
        print(f'\n[{g}] {mark} 필드 {len(ps)}개')
        for p in ps[:40]:
            print(f'  {p}  ×{seen[p]}  예: {ex.get(p, "")}')
        if len(ps) > 40:
            print(f'  … {len(ps) - 40}개 더')
    print(f'\n[실제로 읽히는 인구 행] {nrows}건, 그중 서울시 예측이 든 행 {nfc}건')
    for why, (n, e) in sorted(skipped.items(), key=lambda x: -x[1][0]):
        print(f'  ! 버려지는 행 {n}건: {why} (예 {e})')
    print('\n판단:')
    print('  백테스트: ' + ('가능(인구·예측이 든 행이 읽힘)' if nfc else
                         '불가(인구 행이 하나도 안 읽힘)' if not nrows else '불가(예측이 든 행이 없음)'))
    print('  α 추정: ' + ('상권·결제 후보 필드 있음 → 위 이름과 서울시 명세를 대조해 분석 코드 작성'
                        if groups.get('상권·결제(후보)') else '불가(상권·결제 필드 없음)'))
    return 0


if __name__ == '__main__':
    sys.exit(main())
