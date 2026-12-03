"""Synthetic FIT inputs for local tests; no captured activity data."""
import struct

import pytest


@pytest.fixture
def synthetic_fit():
    from fitparse.records import Crc

    def build(sub_sport=None, sport=1, start=1163808000, heart_rate=145):
        # Garmin FIT session (18), enum base type 0, uint32 base type 0x86.
        fields = [(2, 4, 0x86), (9, 4, 0x86), (8, 4, 0x86), (16, 1, 2)]
        values = struct.pack('<IIIB', start, 500000, 1800000, heart_rate)
        for number, value in ((5, sport), (6, sub_sport)):
            if value is not None:
                fields.append((number, 1, 0))
                values += bytes([value])
        definition = struct.pack('<BBBHB', 0x40, 0, 0, 18, len(fields))
        payload = definition + b''.join(bytes(field) for field in fields) + b'\x00' + values
        body = struct.pack('<BBHI4s', 12, 0x10, 100, len(payload), b'.FIT') + payload
        return body + struct.pack('<H', Crc.calculate(body))

    return build


FIT_LAPS_INV32, FIT_LAPS_INV8, FIT_LAPS_INV16 = 0xFFFFFFFF, 0xFF, 0xFFFF


def fit_with_laps_bytes(laps, session_distance_m=5000.0, session_timer_s=1800.0, session_hr=145,
                        start=1163808000, with_session=True, with_num_laps=True,
                        with_ascent=False, session_ascent=0):
    """带 Lap 消息（global 19）的合成 FIT 字节 —— r22 逐圈通路夹具（纯函数，pytest 之外也可用）。

    字段号/base type/scale 全部取自现场取证（round-22/fit-lap-forensics.json 与
    fit-lap-definitions.txt，两片真实设备文件 real-fenix5-run-cadence.fit /
    real-running-sample-nocad.fit）：lap = 254 message_index(uint16 0x84)、
    2 start_time(uint32 date_time 0x86)、7 total_elapsed_time / 8 total_timer_time
    (uint32 0x86, scale 1000)、9 total_distance(uint32 0x86, scale 100)、
    15 avg_heart_rate(uint8 0x02)；session 侧 26 num_laps(uint16) 同口径。
    仓库不放真实活动数据（见本文件头注），故按取证到的字段布局合成。
    缺测写 FIT invalid 哨兵（0xFFFFFFFF / 0xFF）——真实设备缺测就是这么写。
    每个 lap 字典键：start_time（FIT 秒）/ elapsed_s / timer_s / distance_m / hr / index。

    r25 海拔回填扩展（默认 `with_ascent=False` → 生成的字节与基线逐字节相同）：
    `with_ascent=True` 时 session 加字段 22 `total_ascent`、每个 lap 加字段 21 `total_ascent`
    （两者均 uint16 0x84、无 scale/offset，即整米——与 2026-12-03 fitparse 1.2.0 profile 实测一致，
    亦与真机文件 493614978 / 626710331 的字段布局一致，见 round-25/PROBE-RESULT.md Q1）。
    `session_ascent=None` 或某圈无 `ascent` 键 → 写 0xFFFF（该处缺测，fitparse 给 None）。
    """
    from fitparse.records import Crc

    INV32, INV8, INV16 = FIT_LAPS_INV32, FIT_LAPS_INV8, FIT_LAPS_INV16
    payload = b''
    if with_session:
        sfields = [(2, 4, 0x86), (9, 4, 0x86), (8, 4, 0x86), (16, 1, 0x02)]
        sfmt = '<IIIB'
        svalues = [start, int(round(session_distance_m * 100)),
                   int(round(session_timer_s * 1000)), session_hr]
        if with_num_laps:
            sfields.append((26, 2, 0x84))
            sfmt += 'H'
            svalues.append(len(laps))
        if with_ascent:
            sfields.append((22, 2, 0x84))
            sfmt += 'H'
            svalues.append(session_ascent if session_ascent is not None else INV16)
        definition = struct.pack('<BBBHB', 0x40, 0, 0, 18, len(sfields))
        payload += (definition + b''.join(bytes(f) for f in sfields) + b'\x00'
                    + struct.pack(sfmt, *svalues))
    lfields = [(254, 2, 0x84), (2, 4, 0x86), (7, 4, 0x86),
               (8, 4, 0x86), (9, 4, 0x86), (15, 1, 0x02)]
    lfmt = '<HIIIIB'
    if with_ascent:
        lfields.append((21, 2, 0x84))
        lfmt += 'H'
    definition = struct.pack('<BBBHB', 0x41, 0, 0, 19, len(lfields))
    payload += definition + b''.join(bytes(f) for f in lfields)
    for i, lap in enumerate(laps):
        values = [
            lap.get('index', i) if lap.get('index') is not None else INV16,
            lap['start_time'] if lap.get('start_time') is not None else INV32,
            int(round(lap['elapsed_s'] * 1000)) if lap.get('elapsed_s') is not None else INV32,
            int(round(lap['timer_s'] * 1000)) if lap.get('timer_s') is not None else INV32,
            int(round(lap['distance_m'] * 100)) if lap.get('distance_m') is not None else INV32,
            lap['hr'] if lap.get('hr') is not None else INV8]
        if with_ascent:
            values.append(lap['ascent'] if lap.get('ascent') is not None else INV16)
        payload += b'\x01' + struct.pack(lfmt, *values)
    body = struct.pack('<BBHI4s', 12, 0x10, 100, len(payload), b'.FIT') + payload
    return body + struct.pack('<H', Crc.calculate(body))


@pytest.fixture
def synthetic_fit_laps():
    """pytest 入口：见 fit_with_laps_bytes。"""
    return fit_with_laps_bytes
