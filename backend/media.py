"""媒体文件限额探测：PDF 页数、WAV 时长。

只做本地轻量探测，避免为了限额引入重型解析库；无法识别时返回 None，
由调用方按“未知”处理（仍然受文件大小上限约束）。
"""

from __future__ import annotations

import io
import re
import wave

_PAGE = re.compile(rb"/Type\s*/Page(?!s)")


def pdf_page_count(data: bytes) -> int | None:
    matches = _PAGE.findall(data or b"")
    return len(matches) if matches else None


def wav_duration_seconds(data: bytes) -> float | None:
    try:
        with wave.open(io.BytesIO(data), "rb") as handle:
            rate = handle.getframerate()
            if rate <= 0:
                return None
            return handle.getnframes() / rate
    except (wave.Error, EOFError, OSError):
        return None
