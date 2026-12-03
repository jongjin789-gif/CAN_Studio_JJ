"""구동모터(AQMD6030BLS-E2) CANopen 유저 패널 생성 스크립트 (CANOPEN_DRV).

근거: 20261113_M26027_구동모터_CAN통신정리.md (v2026-11-26), 구동모터_CAN_명령_시퀀스_2.md (v0.3),
      dist/dbc/M26027_MOBILUS_Agribot/M26027_Driving_CANopen_4CH_N1to4_v4.dbc (노드 5~8)
출력: USER_PANEL/Driving_AQMD_CANopen.upp.json, USER_PANEL/Driving_AQMD_CANopen.pjjupkg
      (DBC 경로가 있으면 dist/dbc/M26027_MOBILUS_Agribot/PANEL_CANOPEN_DRV.pjjupkg 도 DBC 포함으로 생성)

시퀀스 규칙(조향 패널과 동일): SDO는 CMD -> RCV(응답) -> DEL 10 ms.
CMD와 그 응답 RCV 사이에는 DEL을 넣지 않는다(지연 중 도착한 응답을 놓치지 않도록).

조향과 다른 점
- 노드 ID는 DIP 스위치(SW1~7, SW8=ON)로 정한다 -> 1회 설정은 출하 ID가 아닌 ID 5~8로 바로 송신.
- 원점/스트로크 없음. 제어 모드는 속도(01, 0.1Hz) / 토크(02, 0.01A).
- 상태 피드백: TPDO1 위치/정류주파수(10ms), TPDO2 상전류/전원전류(10ms, DLC4),
  TPDO3 고장/스톨/모드에코/오류레지스터(50ms, DLC4). 모드 확인은 TPDO3 B2.
- 운전 파라미터(0x2008/0x2006/0x2007)는 16bit(2B) 쓰기.
- 같은 BUS/ID 패킷은 1개만 등록 가능하므로 RPDO1 지령값 슬라이더는 하나(속도/토크 공용).
  모드 시작 시퀀스는 지령값을 0으로 함께 보내 단차를 막는다.

노드 ID나 BUS를 바꾸려면 아래 NODES / BUS를 수정하고 다시 실행한다.
    python USER_PANEL/build_driving_panel.py
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

BUS = 1
NODES = [("FL", 5), ("FR", 6), ("RL", 7), ("RR", 8)]   # DIP 스위치 노드 ID
TITLE = "구동모터 AQMD6030BLS CANopen"
OUT_JSON = ROOT / "USER_PANEL" / "Driving_AQMD_CANopen.upp.json"
OUT_PKG = ROOT / "USER_PANEL" / "Driving_AQMD_CANopen.pjjupkg"
DBC_DIR = ROOT / "dist" / "dbc" / "M26027_MOBILUS_Agribot"
DBC_PATH = DBC_DIR / "M26027_Driving_CANopen_4CH_N1to4_v4.dbc"
OUT_PKG_WITH_DBC = DBC_DIR / "PANEL_CANOPEN_DRV.pjjupkg"

GAP_MS = 10            # 명령/수신 다음 10 ms
SDO_TIMEOUT_MS = 200   # 문서 100 ms + 재시도 없음 보완
NMT_WAIT_MS = 50       # 문서 4.1: NMT 송신 후 50 ms
SAVE_WAIT_MS = 500     # 문서 3.2: 저장 응답 후 500 ms
MODE_WAIT_MS = 500     # 모드 에코 확인 (TPDO3 50 ms 주기, 문서 200 ms + 여유)

# 운전 파라미터 기본값 (문서 4.3 / 8장)  단위: 0.1 Hz, 0.1 Hz/s
DEF_MAX = 15000        # 1500.0 Hz = 모터 1500 RPM / 바퀴 300 RPM
DEF_ACC = 8000         # 800.0 Hz/s
DEF_DEC = 8000
CMD_LIMIT = 15000      # 지령값 슬라이더 ±15000 (속도 ±1500.0 Hz / 토크 ±150.00 A -> 드라이버 24.5 A 제한)


def le(value, n):
    return list(int(value & ((1 << (8 * n)) - 1)).to_bytes(n, "little"))


# ---------------------------------------------------------------- 패킷
packets = {}


def packet(can_id, length, data, note):
    key = f"pkt-b{BUS}-{can_id:03x}"
    if key not in packets:
        packets[key] = {
            "packet_id": key, "bus": BUS, "id": can_id,
            "is_extended_id": False, "is_fd": False, "is_brs": False,
            "length": length, "data": list(data), "cycle": 0,
            "symbol": "N/A", "dbc_manual": True, "note": note,
            "count": 0, "crc_type": "N/A", "signal_counters": {},
        }
    return packets[key]


def nmt_packet():
    return packet(0x000, 2, [0, 0], "NMT [명령, 노드ID]")


def sdo_packet(node):
    return packet(0x600 + node, 8, [0] * 8, f"SDO 요청 ID{node}")


def rpdo1_packet(node):
    # 정상정지(10) / 지령 0 / 위치기준 0 / 목표위치 0
    return packet(0x200 + node, 8, [0x10] + [0] * 7, f"RPDO1 ID{node}: 모드/지령값/위치기준/목표위치")


def rpdo2_packet(node):
    data = le(DEF_ACC, 2) + le(DEF_DEC, 2) + le(DEF_MAX, 2)
    return packet(0x300 + node, 6, data, f"RPDO2 ID{node}: 가속/감속/최대속도 (0.1Hz)")


# ---------------------------------------------------------------- 단계
def cmd(pkt, data, name, mask=None):
    full = [255] * pkt["length"]
    return {
        "kind": "CMD", "name": name, "packet": dict(pkt, data=list(data)),
        "repeat": 1, "data_override": list(data),
        "data_mask": list(mask if mask is not None else full),
        "input_format": "BIN" if mask is not None else "HEX",
    }


def rcv(can_id, length, data, mask, name, timeout=SDO_TIMEOUT_MS):
    return {
        "kind": "RCV", "name": name,
        "packet": {
            "bus": BUS, "id": can_id, "is_extended_id": False, "is_fd": False,
            "is_brs": False, "length": length, "data": list(data), "cycle": 0,
            "symbol": "N/A", "dbc_manual": True, "note": "", "count": 0,
            "crc_type": "N/A", "signal_counters": {},
        },
        "mask": list(mask), "timeout_ms": timeout, "direct_input": True,
        "input_format": "BIN", "allow_length_mismatch": False,
    }


def dl(ms, name=None):
    return {"kind": "DEL", "name": name or f"대기 {ms} ms", "delay_ms": ms}


def sdo(node, cs, index, sub, value, name, wait=GAP_MS, expect=None):
    """SDO 쓰기/읽기: CMD -> RCV -> DEL. cs: 0x2F/0x2B/0x23 쓰기, 0x40 읽기.
    읽기 응답 기대 코드: expect (기본 0x4B = 2바이트, 드라이버 레지스터 0x4xxx)."""
    nbytes = {0x2F: 1, 0x2B: 2, 0x27: 3, 0x23: 4, 0x40: 0}[cs]
    payload = le(value, nbytes) + [0] * (4 - nbytes)
    head = [cs] + le(index, 2) + [sub]
    if expect is None:
        expect = 0x4B if cs == 0x40 else 0x60
    return [
        cmd(sdo_packet(node), head + payload, name),
        rcv(0x580 + node, 8, [expect] + head[1:] + [0] * 4, [255] * 4 + [0] * 4,
            f"{name} 응답 {expect:02X}"),
        dl(wait),
    ]


def nmt(node, command, name):
    return [cmd(nmt_packet(), [command, node], name), dl(NMT_WAIT_MS)]


def tpdo3_mode(node, mode, name, timeout=MODE_WAIT_MS):
    data = [0, 0, mode, 0]
    mask = [0, 0, 255, 0]
    return rcv(0x380 + node, 4, data, mask, name, timeout)


def rpdo1_mode(node, mode, name, zero_value=False):
    """모드 바이트만 바꿔 송신. zero_value=True면 지령값(B1~B2)도 0으로 보낸다."""
    mask = [255, 255, 255] + [0] * 5 if zero_value else [255] + [0] * 7
    return cmd(rpdo1_packet(node), [mode] + [0] * 7, name, mask=mask)


def cob(base, node, stop=False):
    return (base + node) | (0x80000000 if stop else 0)


# ---------------------------------------------------------------- 시퀀스 정의
def one_time_setup(node):
    """문서 3.2: DIP로 노드 ID 설정 후 해당 ID로 송신·저장. 이후 전원 재투입."""
    s = []
    s += sdo(node, 0x2B, 0x4120, 0, 1, "통신모드=CANopen (0x0120)")
    s += sdo(node, 0x2B, 0x4128, 0, 0, "자동기동 끔 (0x0128)")
    s += sdo(node, 0x2B, 0x4129, 0, 100, "하트비트 100ms (0x0129)")
    s += sdo(node, 0x2B, 0x41E0, 0, 1, "CAN 설정 저장 (0x01E0)", SAVE_WAIT_MS)
    s += sdo(node, 0x2B, 0x41E8, 0, 1, "CANopen 설정 저장 (0x01E8)", SAVE_WAIT_MS)
    return s


def unit_check(node):
    """정리 문서 1.2: 단위 Hz / Hz/s, 속도x10 해제, 극수·감속비 읽기 (SDO 응답값에서 확인)."""
    s = []
    s += sdo(node, 0x2F, 0x200A, 0, 0, "속도 단위=Hz (0x200A)")
    s += sdo(node, 0x2F, 0x200B, 0, 0, "가감속 단위=Hz/s (0x200B)")
    s += sdo(node, 0x2B, 0x4077, 0, 0, "속도x10 해제 (0x0077)")
    s += sdo(node, 0x40, 0x4073, 0, 0, "극수 읽기 (0x0073, 20)")
    s += sdo(node, 0x40, 0x4074, 0, 0, "감속비 읽기 (0x0074, 5:1)")
    return s


def boot_init(node):
    """시퀀스 문서 4장: Pre-Op -> SDO 44건 -> 초기 파라미터 -> Operational."""
    s = []
    s += nmt(node, 0x80, "NMT Pre-Operational")

    # 감시 OFF / 안전 초기 모드 (4건)
    s += sdo(node, 0x23, 0x1016, 1, 0, "마스터 하트비트 감시 OFF (0x1016)")
    s += sdo(node, 0x23, 0x1006, 0, 0, "SYNC 감시 OFF (0x1006)")
    s += sdo(node, 0x2B, 0x4095, 0, 0, "통신단절 정지 OFF (0x0095)")
    s += sdo(node, 0x2F, 0x2000, 0, 0x10, "제어모드=정상정지 (0x2000)")

    # TPDO1: 위치 / 정류주파수, 10 ms (8건)
    s += sdo(node, 0x23, 0x1800, 1, cob(0x180, node, True), "TPDO1 정지")
    s += sdo(node, 0x2F, 0x1A00, 0, 0, "TPDO1 매핑 해제")
    s += sdo(node, 0x23, 0x1A00, 1, 0x21050020, "TPDO1 맵1 위치 0x2105")
    s += sdo(node, 0x23, 0x1A00, 2, 0x21020020, "TPDO1 맵2 정류주파수 0x2102 (32bit)")
    s += sdo(node, 0x2F, 0x1A00, 0, 2, "TPDO1 매핑 2개")
    s += sdo(node, 0x2F, 0x1800, 2, 0xFF, "TPDO1 전송타입 255")
    s += sdo(node, 0x2B, 0x1800, 5, 10, "TPDO1 주기 10ms")
    s += sdo(node, 0x23, 0x1800, 1, cob(0x180, node), "TPDO1 시작")

    # TPDO2: 상전류 / 전원전류, 10 ms (8건)
    s += sdo(node, 0x23, 0x1801, 1, cob(0x280, node, True), "TPDO2 정지")
    s += sdo(node, 0x2F, 0x1A01, 0, 0, "TPDO2 매핑 해제")
    s += sdo(node, 0x23, 0x1A01, 1, 0x21000010, "TPDO2 맵1 상전류 0x2100")
    s += sdo(node, 0x23, 0x1A01, 2, 0x210C0010, "TPDO2 맵2 전원전류 0x210C")
    s += sdo(node, 0x2F, 0x1A01, 0, 2, "TPDO2 매핑 2개")
    s += sdo(node, 0x2F, 0x1801, 2, 0xFF, "TPDO2 전송타입 255")
    s += sdo(node, 0x2B, 0x1801, 5, 10, "TPDO2 주기 10ms")
    s += sdo(node, 0x23, 0x1801, 1, cob(0x280, node), "TPDO2 시작")

    # TPDO3: 고장 / 스톨 / 모드 에코 / 오류레지스터, 50 ms (10건)
    s += sdo(node, 0x23, 0x1802, 1, cob(0x380, node, True), "TPDO3 정지")
    s += sdo(node, 0x2F, 0x1A02, 0, 0, "TPDO3 매핑 해제")
    for i, (entry, label) in enumerate([
        (0x21120008, "고장 0x2112"), (0x21110008, "스톨 0x2111"),
        (0x20000008, "모드 에코 0x2000"), (0x10010008, "오류레지스터 0x1001")], 1):
        s += sdo(node, 0x23, 0x1A02, i, entry, f"TPDO3 맵{i} {label}")
    s += sdo(node, 0x2F, 0x1A02, 0, 4, "TPDO3 매핑 4개")
    s += sdo(node, 0x2F, 0x1802, 2, 0xFF, "TPDO3 전송타입 255")
    s += sdo(node, 0x2B, 0x1802, 5, 50, "TPDO3 주기 50ms")
    s += sdo(node, 0x23, 0x1802, 1, cob(0x380, node), "TPDO3 시작")

    # RPDO1: 모드 / 지령값 / 위치기준 / 목표위치 (9건)
    s += sdo(node, 0x23, 0x1400, 1, cob(0x200, node, True), "RPDO1 정지")
    s += sdo(node, 0x2F, 0x1600, 0, 0, "RPDO1 매핑 해제")
    for i, (entry, label) in enumerate([
        (0x20000008, "모드 0x2000"), (0x20010010, "지령값 0x2001"),
        (0x20020008, "위치기준 0x2002"), (0x20030020, "목표위치 0x2003")], 1):
        s += sdo(node, 0x23, 0x1600, i, entry, f"RPDO1 맵{i} {label}")
    s += sdo(node, 0x2F, 0x1600, 0, 4, "RPDO1 매핑 4개")
    s += sdo(node, 0x2F, 0x1400, 2, 0xFF, "RPDO1 전송타입 255")
    s += sdo(node, 0x23, 0x1400, 1, cob(0x200, node), "RPDO1 시작")

    # RPDO2: 가속 / 감속 / 최대속도 (8건)
    s += sdo(node, 0x23, 0x1401, 1, cob(0x300, node, True), "RPDO2 정지")
    s += sdo(node, 0x2F, 0x1601, 0, 0, "RPDO2 매핑 해제")
    for i, (entry, label) in enumerate([
        (0x20060010, "가속 0x2006"), (0x20070010, "감속 0x2007"),
        (0x20080010, "최대속도 0x2008")], 1):
        s += sdo(node, 0x23, 0x1601, i, entry, f"RPDO2 맵{i} {label}")
    s += sdo(node, 0x2F, 0x1601, 0, 3, "RPDO2 매핑 3개")
    s += sdo(node, 0x2F, 0x1401, 2, 0xFF, "RPDO2 전송타입 255")
    s += sdo(node, 0x23, 0x1401, 1, cob(0x300, node), "RPDO2 시작")

    # 초기 운전 파라미터 (문서 4.3, 16bit 2B 쓰기)
    s += sdo(node, 0x2B, 0x2008, 0, DEF_MAX, f"최대속도 {DEF_MAX / 10:.1f} Hz (0x2008)")
    s += sdo(node, 0x2B, 0x2006, 0, DEF_ACC, f"가속 {DEF_ACC / 10:.1f} Hz/s (0x2006)")
    s += sdo(node, 0x2B, 0x2007, 0, DEF_DEC, f"감속 {DEF_DEC / 10:.1f} Hz/s (0x2007)")

    # Operational 진입 + 하트비트 05 확인
    s.append(cmd(nmt_packet(), [0x01, node], "NMT Operational"))
    s.append(rcv(0x700 + node, 1, [0x05], [0x7F], "하트비트 Operational(05)", 1000))
    return s


def speed_seq(node):
    return [rpdo1_mode(node, 0x01, "속도 모드(01) 지령 0 송신", zero_value=True),
            tpdo3_mode(node, 0x01, "모드 01 확인")]


def torque_seq(node):
    return [rpdo1_mode(node, 0x02, "토크 모드(02) 지령 0 송신", zero_value=True),
            tpdo3_mode(node, 0x02, "모드 02 확인")]


def stop_seq(node, mode, label):
    return [rpdo1_mode(node, mode, f"{label}({mode:02X})", zero_value=True),
            tpdo3_mode(node, mode, f"모드 {mode:02X} 확인")]


def reset_comm_seq(node):
    """정리 문서 5.2 복구: NMT 통신 리셋 -> Boot-up(00) 수신. 이후 부팅 초기화 재실행."""
    return [cmd(nmt_packet(), [0x82, node], "NMT Reset Communication (82)"),
            rcv(0x700 + node, 1, [0x00], [0xFF], "Boot-up(00) 수신", 2000)]


# ---------------------------------------------------------------- 도구
widgets = []


def sequence(page, wid, title, row, col, rs, cs, steps):
    widgets.append({
        "id": wid, "page_id": page, "widget_type": "sequence", "title": title,
        "title_align": "left", "behavior": "tx", "row": row, "col": col,
        "row_span": rs, "col_span": cs, "parent_id": None, "z_index": 1,
        "binding": {"sequence_steps": steps, "sequence_failure_steps": []},
    })


def tx_binding(pkt, start, length, signed, mn, mx, unit, res, init):
    return {
        "packet_id": pkt["packet_id"], "bus": BUS, "can_id": pkt["id"],
        "dlc": pkt["length"], "is_fd": False, "brs": False,
        "signal_name": None, "dbc_manual": True, "start_bit": start,
        "bit_length": length, "byte_order": "little_endian", "signed": signed,
        "scale": 1, "offset": 0, "min": mn, "max": mx, "unit": unit,
        "tx_resolution": res, "tx_initial_value": init,
        "slider_mapping": "direct", "value_precision_decimals": 3,
    }


def slider(page, wid, title, row, col, cs, binding):
    widgets.append({
        "id": wid, "page_id": page, "widget_type": "slider", "title": title,
        "title_align": "left", "behavior": "tx", "row": row, "col": col,
        "row_span": 4, "col_span": cs, "parent_id": None, "z_index": 1,
        "primary_enabled": True, "tx_commands": [], "binding": binding,
    })


def rx(page, wid, title, parent, row, col, can_id, dlc, start, length,
       signed=False, scale=1, unit=""):
    b = {
        "bus": BUS, "can_id": can_id, "dlc": dlc, "is_fd": False, "brs": False,
        "signal_name": None, "dbc_manual": True, "start_bit": start,
        "bit_length": length, "byte_order": "little_endian", "signed": signed,
        "scale": scale, "offset": 0,
        "min": (-(1 << (length - 1)) if signed else 0) * scale,
        "max": ((1 << (length - 1)) - 1 if signed else (1 << length) - 1) * scale,
        "unit": unit, "value_precision_decimals": 3,
    }
    widgets.append({
        "id": wid, "page_id": page, "widget_type": "label",
        "title": title, "title_align": "left", "behavior": "rx",
        "row": row, "col": col, "row_span": 3, "col_span": 13,
        "parent_id": parent, "z_index": 1, "binding": b,
    })


pages = [{"id": "page-setup", "name": "1회 설정"}]

# 1회 설정 페이지: 노드별 한 줄 (DIP 설정 후 드라이버별 실행)
for i, (pos, node) in enumerate(NODES):
    row = i * 11
    sequence("page-setup", f"seq-setup-{node}",
             f"[{pos}] 1회 설정 @ ID{node} (DIP SW8=ON, 저장 후 전원 재투입)",
             row, 0, 10, 24, one_time_setup(node))
    sequence("page-setup", f"seq-unit-{node}",
             f"[{pos}] 단위 Hz 설정 + 극수/감속비 읽기 @ ID{node}",
             row, 24, 10, 24, unit_check(node))
    sequence("page-setup", f"seq-idq-{node}",
             f"[{pos}] 노드ID 확인 (0x0121 읽기, 응답이 오면 ID{node} 맞음)",
             row, 48, 10, 24, sdo(node, 0x40, 0x4121, 0, 0, "노드ID 읽기 (0x0121)"))

# 노드별 운전 페이지
for pos, node in NODES:
    page = f"page-{pos.lower()}"
    pages.append({"id": page, "name": f"{pos} (ID{node})"})
    p1, p2 = rpdo1_packet(node), rpdo2_packet(node)
    sdo_packet(node)

    sequence(page, f"seq-boot-{node}", f"[{pos}] 부팅 초기화 + PDO 설정 → Operational",
             0, 0, 16, 30, boot_init(node))

    group = f"group-rx-{node}"
    widgets.append({
        "id": group, "page_id": page, "widget_type": "group_box",
        "title": f"[{pos}] 수신 상태 (TPDO1/TPDO2/TPDO3/HB/SDO)", "title_align": "left",
        "behavior": "none", "row": 0, "col": 31, "row_span": 16, "col_span": 41,
        "parent_id": None, "z_index": 0, "binding": {},
    })
    items = [
        ("위치 count", 0x180, 8, 0, 32, True, 1, "cnt"),
        ("정류주파수 Hz (=모터 RPM)", 0x180, 8, 32, 32, True, 0.1, "Hz"),
        ("바퀴 RPM (x0.02)", 0x180, 8, 32, 32, True, 0.02, "RPM"),
        ("상전류", 0x280, 4, 0, 16, False, 0.01, "A"),
        ("전원전류", 0x280, 4, 16, 16, False, 0.01, "A"),
        ("고장코드 (0정상)", 0x380, 4, 0, 8, False, 1, ""),
        ("스톨 (1정/2역)", 0x380, 4, 8, 8, False, 1, ""),
        ("제어모드 (1속도/2토크/16정지)", 0x380, 4, 16, 8, False, 1, ""),
        ("오류레지스터", 0x380, 4, 24, 8, False, 1, ""),
        ("하트비트 (5 Op/127 PreOp)", 0x700, 1, 0, 8, False, 1, ""),
        ("SDO 응답 (60 OK/80 Abort)", 0x580, 8, 0, 8, False, 1, ""),
        ("SDO 응답값 (B4~B7)", 0x580, 8, 32, 32, False, 1, ""),
    ]
    for k, (title, base, dlc, start, length, signed, scale, unit) in enumerate(items):
        rx(page, f"rx-{node}-{k}", title, group, (k // 3) * 3, (k % 3) * 14,
           base + node, dlc, start, length, signed, scale, unit)

    slider(page, f"sl-cmd-{node}", "지령값 (속도 0.1Hz / 토크 0.01A, 모드 시작 후 조작)", 17, 0, 72,
           tx_binding(p1, 8, 16, True, -CMD_LIMIT, CMD_LIMIT, "", 10, 0))
    slider(page, f"sl-acc-{node}", "가속 0.1Hz/s (RPDO2)", 22, 0, 24,
           tx_binding(p2, 0, 16, False, 100, 20000, "0.1Hz/s", 100, DEF_ACC))
    slider(page, f"sl-dec-{node}", "감속 0.1Hz/s (RPDO2)", 22, 24, 24,
           tx_binding(p2, 16, 16, False, 100, 20000, "0.1Hz/s", 100, DEF_DEC))
    slider(page, f"sl-max-{node}", "최대속도 0.1Hz (RPDO2)", 22, 48, 24,
           tx_binding(p2, 32, 16, False, 100, 20000, "0.1Hz", 10, DEF_MAX))

    sequence(page, f"seq-speed-{node}", f"[{pos}] 속도 모드 시작 (01, 지령 0)", 27, 0, 8, 24, speed_seq(node))
    sequence(page, f"seq-torque-{node}", f"[{pos}] 토크 모드 시작 (02, 지령 0)", 27, 24, 8, 24, torque_seq(node))
    sequence(page, f"seq-stop-{node}", f"[{pos}] 정상 정지 (10)", 27, 48, 8, 24, stop_seq(node, 0x10, "정상 정지"))
    sequence(page, f"seq-estop-{node}", f"[{pos}] 비상 제동 (11)", 36, 0, 8, 24, stop_seq(node, 0x11, "비상 제동"))
    sequence(page, f"seq-free-{node}", f"[{pos}] 자유 정지 (12, 경사지 금지)", 36, 24, 8, 24,
             stop_seq(node, 0x12, "자유 정지"))
    sequence(page, f"seq-reset-{node}", f"[{pos}] 통신 리셋 (82) → 부팅 초기화 다시", 36, 48, 8, 24,
             reset_comm_seq(node))
    sequence(page, f"seq-maxq-{node}", f"[{pos}] 최대속도 읽기 (0x2008)", 45, 0, 8, 24,
             sdo(node, 0x40, 0x2008, 0, 0, "최대속도 읽기 (0x2008)"))
    sequence(page, f"seq-faultq-{node}", f"[{pos}] 고장상태 읽기 (0x2112)", 45, 24, 8, 24,
             sdo(node, 0x40, 0x2112, 0, 0, "고장상태 읽기 (0x2112)", expect=0x4F))
    sequence(page, f"seq-curq-{node}", f"[{pos}] 최대 부하전류 읽기 (0x006B, 0.01A)", 45, 48, 8, 24,
             sdo(node, 0x40, 0x406B, 0, 0, "최대 부하전류 읽기 (0x006B)"))

panel = {
    "version": 5,
    "title": TITLE,
    "dbc_signature": {"1": [], "2": [], "3": [], "4": []},
    "pages": pages,
    "active_page_id": "page-setup",
    "tx_packets": list(packets.values()),
    "init_steps": [{"kind": "STOP", "target_packet_id": "*", "name": "Stop all registered TX"}],
    "grid": {"rows": 54, "cols": 72, "cell_size": 32},
    "mode": "standby",
    "channel_settings": {str(BUS): {"bitrate": 500000, "data_bitrate": 0}},
    "widgets": widgets,
}

if __name__ == "__main__":
    from src.user_panel_v2.storage import save_bundle
    OUT_JSON.write_text(json.dumps(panel, ensure_ascii=False, indent=2), encoding="utf-8")
    save_bundle(str(OUT_PKG), panel, {})
    outputs = [OUT_JSON.name, OUT_PKG.name]
    if DBC_PATH.exists():
        save_bundle(str(OUT_PKG_WITH_DBC), panel, {BUS: [str(DBC_PATH)]})
        outputs.append(str(OUT_PKG_WITH_DBC.relative_to(ROOT)))
    print(f"{', '.join(outputs)}: pages={len(pages)} widgets={len(widgets)} packets={len(packets)}")
