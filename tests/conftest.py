import os
import sys

import numpy as np
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ['AFTERLIGHT_NO_APP'] = '1'

from afterlight.config import Settings  # noqa: E402
from afterlight.hub import Hub  # noqa: E402

ADMIN = 'test-admin-token'
T0 = 1797500000.0  # 2026-12-17 18:33 KST


class Clock:
    def __init__(self, t=T0):
        self.t = t

    def __call__(self):
        return self.t


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def cfg(tmp_path):
    return Settings(db_path=str(tmp_path / 'hub.db'), admin_token=ADMIN, data_dir=os.path.join(ROOT, 'data'),
                    params_path=str(tmp_path / 'params.json'))


@pytest.fixture
def hub(cfg, clock):
    return Hub(cfg, clock=clock)


def demo_stores(hub, n=5, total=10, used=7, dist=700):
    """DDP에서 약 dist m 떨어진 가게 n곳을 참여 가게로 등록한다."""
    a = hub.areas['ddp']
    idx = np.argsort(np.abs(a.dist['ddp'] - dist))[:n]
    return [(a.ids[i], hub.register_store(a.ids[i], total=total, open_from='00:00', open_to='23:59',
                                          used=used)['token']) for i in idx]


@pytest.fixture
def client(cfg, hub):
    from fastapi.testclient import TestClient
    from afterlight.api import create_app
    with TestClient(create_app(cfg, hub)) as c:
        yield c
