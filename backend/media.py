"""媒体文件限额探测：PDF 页数、WAV/MP3/Ogg 时长。

只做本地轻量探测，避免为了限额引入重型解析库；无法识别时返回 None，
由调用方按“未知”处理（仍然受文件大小上限约束）。
"""

from __future__ import annotations

import io
import re
import wave

_PAGE = re.compile(rb"/Type\s*/Page(?!s)")

# MPEG Layer III 比特率表（kbps），下标 15 保留。
_MP3_BITRATES = {
    3: (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320),
    2: (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160),
}
_MP3_RATES = {
    3: (44100, 48000, 32000),
    2: (22050, 24000, 16000),
    0: (11025, 12000, 8000),
}
_OGG_UNKNOWN_GRANULE = 0xFFFFFFFFFFFFFFFF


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


def _id3_end(data: bytes) -> int:
    if len(data) < 10 or data[:3] != b"ID3":
        return 0
    size = (
        ((data[6] & 0x7F) << 21)
        | ((data[7] & 0x7F) << 14)
        | ((data[8] & 0x7F) << 7)
        | (data[9] & 0x7F)
    )
    return min(len(data), 10 + size)


def _find_sync(data: bytes, start: int, limit: int = 1_048_576) -> int:
    stop = min(len(data) - 4, start + limit)
    for index in range(start, stop + 1):
        if data[index] == 0xFF and data[index + 1] & 0xE0 == 0xE0:
            return index
    return -1


def _mp3_frame(data: bytes, position: int) -> tuple[int, int, int] | None:
    """解析 MPEG1/2/2.5 Layer III 帧头，返回 (帧长, 采样数, 采样率)。"""
    header = int.from_bytes(data[position : position + 4], "big")
    version = (header >> 19) & 3
    layer = (header >> 17) & 3
    bitrate_index = (header >> 12) & 0xF
    rate_index = (header >> 10) & 3
    padding = (header >> 9) & 1
    if version == 1 or layer != 1:
        return None
    if not 0 < bitrate_index < 15 or rate_index == 3:
        return None
    table = 3 if version == 3 else 2
    bitrate = _MP3_BITRATES[table][bitrate_index]
    rate = _MP3_RATES[version][rate_index]
    length = (144 if version == 3 else 72) * bitrate * 1000 // rate + padding
    samples = 1152 if version == 3 else 576
    return length, samples, rate


def mp3_duration_seconds(data: bytes) -> float | None:
    """按帧头累加采样数，兼容 CBR/VBR；Layer III 之外返回 None。"""
    position = _find_sync(data, _id3_end(data))
    if position < 0:
        return None
    total_samples = 0
    sample_rate = 0
    frames = 0
    while position + 4 <= len(data) and frames < 1_000_000:
        frame = _mp3_frame(data, position)
        if frame is None:
            break
        length, samples, rate = frame
        if position + length > len(data):
            break
        total_samples += samples
        sample_rate = rate
        position += length
        frames += 1
    if not frames or sample_rate <= 0:
        return None
    return total_samples / sample_rate


def _ogg_page(
    data: bytes, position: int
) -> tuple[int, bytes, int] | None:
    """返回 (granule, 页体, 下一页偏移)；结构不完整或损坏时返回 None。"""
    if position + 27 > len(data) or data[position : position + 4] != b"OggS":
        return None
    granule = int.from_bytes(data[position + 6 : position + 14], "little")
    segments = data[position + 26]
    table_end = position + 27 + segments
    if table_end > len(data):
        return None
    body_length = sum(data[position + 27 : table_end])
    body_end = table_end + body_length
    if body_end > len(data):
        return None
    return granule, data[table_end:body_end], body_end


def _ogg_codec(body: bytes) -> tuple[int, int] | None:
    """识别 Opus/Vorbis 头，返回 (采样率, pre_skip)。"""
    if body.startswith(b"OpusHead") and len(body) >= 19:
        return 48000, int.from_bytes(body[10:12], "little")
    if body.startswith(b"\x01vorbis") and len(body) >= 16:
        return int.from_bytes(body[12:16], "little"), 0
    return None


def ogg_duration_seconds(data: bytes) -> float | None:
    """读取 Ogg 最后一页 granule，按 Opus/Vorbis 采样率换算时长。"""
    position = 0
    rate: int | None = None
    pre_skip = 0
    last_granule = 0
    pages = 0
    while position + 27 <= len(data) and pages < 1_000_000:
        page = _ogg_page(data, position)
        if page is None:
            break
        granule, body, position = page
        if rate is None:
            codec = _ogg_codec(body)
            if codec is not None:
                rate, pre_skip = codec
        if granule != _OGG_UNKNOWN_GRANULE:
            last_granule = granule
        pages += 1
    if rate is None or rate <= 0 or last_granule <= pre_skip:
        return None
    return (last_granule - pre_skip) / rate


def audio_duration_seconds(data: bytes) -> float | None:
    raw = data or b""
    if not raw:
        return None
    if raw[:4] == b"RIFF" and raw[8:12] == b"WAVE":
        return wav_duration_seconds(raw)
    if raw[:4] == b"OggS":
        return ogg_duration_seconds(raw)
    return mp3_duration_seconds(raw)
