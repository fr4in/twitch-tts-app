from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from helpers import create_stub_models  # noqa: E402

from tts_app.config import Config, ConfigStore  # noqa: E402
from tts_app.events import EventBus  # noqa: E402
from tts_app.service import TTSService  # noqa: E402


@pytest.fixture()
def tmp_config(tmp_path: Path) -> ConfigStore:
    store = ConfigStore(tmp_path / "config.json")
    store.save(Config(auto_start=False, channel="testchan"))
    return store


@pytest.fixture()
def service(tmp_path: Path) -> TTSService:
    store = ConfigStore(tmp_path / "config.json")
    store.save(
        Config(
            auto_start=False,
            channel="testchan",
            twitch_client_id="cid",
            twitch_client_secret="secret",
        )
    )
    svc = TTSService(
        config_path=tmp_path / "config.json",
        db_path=tmp_path / "tts.db",
        models_dir=create_stub_models(tmp_path / "models"),
        tokens_path=tmp_path / "tokens.json",
        logs_dir=tmp_path / "logs",
        legacy_users_path=tmp_path / "missing_users.json",
        bus=EventBus(),
    )
    yield svc
    for closer in (svc.usage_store.close, svc.users.close):
        try:
            closer()
        except Exception:
            pass
