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
