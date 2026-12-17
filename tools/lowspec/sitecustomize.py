# 저사양 실험 전용(제품 코드 아님): SD 카드의 '확정 쓰기(fsync)' 지연을 흉내 낸다.
# SQLite WAL에서 fsync가 일어나는 때만 잔다: synchronous=FULL일 때의 COMMIT과 묶음 밖 단독 쓰기.
# (synchronous=NORMAL의 COMMIT은 fsync가 없다. 체크포인트 fsync는 드물어 뺐다)
import os, sqlite3, time
MS = float(os.environ.get('SIM_FSYNC_MS', '0') or 0) / 1000
if MS > 0:
    class SlowConn(sqlite3.Connection):
        _full = True
        def execute(self, sql, *a, **k):
            r = super().execute(sql, *a, **k)
            u = sql.lstrip().upper()
            if u.startswith('PRAGMA SYNCHRONOUS'):
                self._full = 'FULL' in u or '=2' in u.replace(' ', '') or 'EXTRA' in u
            elif self._full and (u.startswith('COMMIT') or (u[:6] in ('INSERT', 'UPDATE', 'DELETE') and not self.in_transaction)):
                time.sleep(MS)
            return r
    _connect = sqlite3.connect
    def connect(*a, **k):
        k.setdefault('factory', SlowConn)
        return _connect(*a, **k)
    sqlite3.connect = connect
