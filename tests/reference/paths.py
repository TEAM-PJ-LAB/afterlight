"""폴더 기준 경로. 모든 스크립트는 이 파일의 경로만 쓴다."""
import os
SRC = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(SRC)
RAW = os.path.join(ROOT, 'data', 'raw') + os.sep          # 내려받은 원본 그대로
EXT = os.path.join(ROOT, 'data', 'extracted') + os.sep    # 원본 압축을 푼 곳 (prep.py가 만듦)
DER = os.path.join(ROOT, 'data', 'derived') + os.sep      # 분석용 중간 파일 (prep.py가 만듦)
RES = os.path.join(SRC, 'results') + os.sep               # 분석·시뮬레이션 결과
FIG = os.path.join(SRC, 'docs', 'fig') + os.sep           # 기획안 그림
for _d in (EXT, DER, RES, FIG):
    os.makedirs(_d, exist_ok=True)
