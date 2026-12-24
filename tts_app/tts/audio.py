"""Вывод звука на устройство Windows через sounddevice (PortAudio)."""

from __future__ import annotations

import threading
from dataclasses import asdict, dataclass

import numpy as np

CHUNK_FRAMES = 4096  # ~170 мс при 24 кГц — пауза при skip не больше этого


@dataclass
class DeviceInfo:
    index: int
    name: str
    channels: int
    default: bool

    def to_dict(self) -> dict:
        return asdict(self)


def _sounddevice():
    try:
        import sounddevice as sd

        return sd
    except Exception:  # noqa: BLE001
        return None


def list_output_devices() -> list[dict]:
    sd = _sounddevice()
    if sd is None:
        return []
    try:
        devices = sd.query_devices()
    except Exception:
        return []
    default_index = None
    try:
        pair = sd.default.device
        if isinstance(pair, (list, tuple)) and len(pair) > 1:
            default_index = pair[1]
        elif isinstance(pair, int):
            default_index = pair
    except Exception:
        pass
    default_name = None
    try:
        default_name = str(sd.query_devices(kind="output").get("name", ""))
    except Exception:
        pass

    result: list[dict] = []
    for index, device in enumerate(devices):
        try:
            channels = int(device.get("max_output_channels", 0))
        except Exception:
            channels = 0
        if channels <= 0:
            continue
        name = str(device.get("name", "")).strip()
        is_default = (default_index is not None and index == default_index) or (
            default_name is not None and name == default_name
        )
        result.append(DeviceInfo(index, name, channels, is_default).to_dict())
    return result


def resolve_output_device(device_name: str | None) -> int | None:
    """Найти индекс устройства вывода по подстроке имени. None — системное по умолчанию."""
    needle = str(device_name or "").strip().lower()
    if not needle:
        return None
    for device in list_output_devices():
        if needle in device["name"].lower():
            return int(device["index"])
    return None


def play_pcm(
    pcm: bytes,
    sample_rate: int,
    stop_event: threading.Event,
    device_name: str | None = None,
    on_error=None,
    on_started=None,
) -> bool:
    """Проиграть PCM 16 бит моно. True — доиграло до конца, False — прервано."""
    sd = _sounddevice()
    if sd is None:
        raise RuntimeError("sounddevice недоступен")
    requested_device = str(device_name or "").strip()
    device_index = resolve_output_device(requested_device)
    if requested_device and device_index is None and on_error is not None:
        on_error(f"устройство «{requested_device}» не найдено, играю на устройстве по умолчанию")
    samples = np.frombuffer(pcm, dtype="<i2")
    if len(samples) == 0:
        return True
    stream = sd.OutputStream(
        samplerate=int(sample_rate),
        channels=1,
        dtype="int16",
        device=device_index,
    )
    interrupted = False
    started_stream = False
    try:
        stream.start()
        started_stream = True
        if on_started is not None:
            try:
                on_started()
            except Exception:
                pass
        for start in range(0, len(samples), CHUNK_FRAMES):
            if stop_event.is_set():
                interrupted = True
                break
            stream.write(samples[start:start + CHUNK_FRAMES])
    finally:
        try:
            if started_stream:
                if interrupted:
                    stream.abort()
                else:
                    stream.stop()
        except Exception:
            pass
        try:
            stream.close()
        except Exception:
            pass
    return not interrupted
