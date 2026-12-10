import struct
import zlib

from spurlatch.errors import DamagedVolume

MAGIC = b'SPW1'
HEADER = struct.Struct('>4sII')
MAX_PAYLOAD = 2**20


def pack(payload):
    if not 0 < len(payload) <= MAX_PAYLOAD:
        raise ValueError('日志帧超出格式范围')
    return HEADER.pack(MAGIC, len(payload), zlib.crc32(payload)) + payload


def read_frames(handle, allow_tail):
    while True:
        offset = handle.tell()
        header = handle.read(HEADER.size)
        if not header:
            return
        if len(header) < HEADER.size:
            yield from incomplete(allow_tail, offset)
            return
        magic, length, checksum = HEADER.unpack(header)
        if magic != MAGIC or not 0 < length <= MAX_PAYLOAD:
            raise DamagedVolume(f'无效日志头 @{offset}')
        payload = handle.read(length)
        if len(payload) < length:
            yield from incomplete(allow_tail, offset)
            return
        if zlib.crc32(payload) != checksum:
            raise DamagedVolume(f'日志校验失败 @{offset}')
        yield offset, payload


def incomplete(allow_tail, offset):
    if not allow_tail:
        raise DamagedVolume(f'封闭日志段存在短帧 @{offset}')
    yield offset, None
