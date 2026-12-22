"""Shared Android Auto Protocol (AAP 1.7) & Wireless Projection Protocol (WPP) wire helpers.

Zero external dependencies: pure-Python protobuf wire encoder/decoder, AAP framing
constants (compatible with AAP 1.5, 1.6, and 1.7), full channel/sensor/video/touch
enums, and Bluetooth RFCOMM WPP handshake message builders/parsers.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass

# --- Protocol version ---
AAP_PROTOCOL_MAJOR = 1
AAP_PROTOCOL_MINOR = 7

# --- AAP framing constants (verified against f1xpl/aasdk & modern AAP 1.7) ---
FLAG_FIRST = 0x01
FLAG_LAST = 0x02
FLAG_BULK = FLAG_FIRST | FLAG_LAST
FLAG_CONTROL = 0x04
FLAG_ENCRYPTED = 0x08
MAX_FRAME_PAYLOAD = 16384

# --- Control channel (0) & channel-control message types ---
MSG_VERSION_REQ = 0x0001
MSG_VERSION_RESP = 0x0002
MSG_SSL_HANDSHAKE = 0x0003
MSG_AUTH_COMPLETE = 0x0004
MSG_SERVICE_DISCOVERY_REQ = 0x0005
MSG_SERVICE_DISCOVERY_RESP = 0x0006
MSG_CHANNEL_OPEN_REQ = 0x0007
MSG_CHANNEL_OPEN_RESP = 0x0008
MSG_PING_REQ = 0x000B
MSG_PING_RESP = 0x000C
MSG_NAV_FOCUS_REQ = 0x000D
MSG_NAV_FOCUS_RESP = 0x000E
MSG_SHUTDOWN_REQ = 0x000F
MSG_SHUTDOWN_RESP = 0x0010
MSG_VOICE_SESSION_REQ = 0x0011
MSG_AUDIO_FOCUS_REQ = 0x0012
MSG_AUDIO_FOCUS_RESP = 0x0013
MSG_CAR_CONNECTED_DEVICES_REQ = 0x0014
MSG_CAR_CONNECTED_DEVICES_RESP = 0x0015
MSG_USER_SWITCH_REQ = 0x0016
MSG_BATTERY_STATUS_NOTIF = 0x0017
MSG_CALL_AVAILABILITY_STATUS = 0x0018
MSG_USER_SWITCH_RESP = 0x0019
MSG_SERVICE_DISCOVERY_UPDATE = 0x001A

# --- AudioFocusRequestType / AudioFocusState ---
AUDIO_FOCUS_GAIN = 1
AUDIO_FOCUS_GAIN_TRANSIENT = 2
AUDIO_FOCUS_GAIN_TRANSIENT_MAY_DUCK = 3
AUDIO_FOCUS_RELEASE = 4

AUDIO_FOCUS_STATE_GAIN = 1
AUDIO_FOCUS_STATE_GAIN_TRANSIENT = 2
AUDIO_FOCUS_STATE_LOSS = 3
AUDIO_FOCUS_STATE_LOSS_TRANSIENT_CAN_DUCK = 4
AUDIO_FOCUS_STATE_LOSS_TRANSIENT = 5
AUDIO_FOCUS_STATE_GAIN_MEDIA_ONLY = 6
AUDIO_FOCUS_STATE_GAIN_TRANSIENT_GUIDANCE_ONLY = 7

# --- MediaCodecType / AudioStreamType ---
CODEC_AUDIO_PCM = 1
CODEC_AUDIO_AAC_LC = 2
CODEC_VIDEO_H264_BP = 3
CODEC_AUDIO_AAC_LC_ADTS = 4
CODEC_VIDEO_VP9 = 5
CODEC_VIDEO_AV1 = 6
CODEC_VIDEO_H265 = 7

AUDIO_STREAM_GUIDANCE = 1
AUDIO_STREAM_SYSTEM = 2
AUDIO_STREAM_MEDIA = 3
AUDIO_STREAM_TELEPHONY = 4

# --- Media / Video / Audio / Mic channel message types ---
MSG_AV_MEDIA_WITH_TS = 0x0000
MSG_AV_MEDIA = 0x0001
MSG_AV_SETUP_REQ = 0x8000
MSG_AV_START_IND = 0x8001
MSG_AV_STOP_IND = 0x8002
MSG_AV_SETUP_RESP = 0x8003
MSG_AV_ACK = 0x8004
MSG_AV_INPUT_OPEN_REQ = 0x8005
MSG_AV_INPUT_OPEN_RESP = 0x8006
MSG_VIDEO_FOCUS_REQ = 0x8007
MSG_VIDEO_FOCUS_IND = 0x8008
MSG_UPDATE_UI_CONFIG_REQ = 0x8009
MSG_UPDATE_UI_CONFIG_REPLY = 0x800A
MSG_AUDIO_UNDERFLOW_NOTIF = 0x800B

# VideoFocusMode
VIDEO_FOCUS_PROJECTED = 1
VIDEO_FOCUS_NATIVE = 2
VIDEO_FOCUS_NATIVE_TRANSIENT = 3
VIDEO_FOCUS_PROJECTED_NO_INPUT_FOCUS = 4

# --- Input channel message types, touch actions & Android KeyEvent keycodes ---
MSG_INPUT_REPORT = 0x8001
MSG_INPUT_BINDING_REQ = 0x8002
MSG_INPUT_BINDING_RESP = 0x8003

TOUCH_ACTION_DOWN = 0
TOUCH_ACTION_UP = 1
TOUCH_ACTION_MOVED = 2
TOUCH_ACTION_POINTER_DOWN = 5
TOUCH_ACTION_POINTER_UP = 6

KEYCODE_HOME = 3
KEYCODE_BACK = 4
KEYCODE_CALL = 5
KEYCODE_ENDCALL = 6
KEYCODE_DPAD_UP = 19
KEYCODE_DPAD_DOWN = 20
KEYCODE_DPAD_LEFT = 21
KEYCODE_DPAD_RIGHT = 22
KEYCODE_DPAD_CENTER = 23
KEYCODE_SEARCH = 84
KEYCODE_MEDIA_PLAY_PAUSE = 85
KEYCODE_MEDIA_STOP = 86
KEYCODE_MEDIA_NEXT = 87
KEYCODE_MEDIA_PREVIOUS = 88
KEYCODE_MEDIA_PLAY = 126
KEYCODE_MEDIA_PAUSE = 127
KEYCODE_NAVIGATION = 65536
KEYCODE_MEDIA = 65537
KEYCODE_TEL = 65538

# --- Sensor channel message types & all AAP 1.7 sensor types ---
MSG_SENSOR_START_REQ = 0x8001
MSG_SENSOR_START_RESP = 0x8002
MSG_SENSOR_EVENT_IND = 0x8003

SENSOR_LOCATION = 1
SENSOR_COMPASS = 2
SENSOR_SPEED = 3
SENSOR_RPM = 4
SENSOR_ODOMETER = 5
SENSOR_FUEL = 6
SENSOR_PARKING_BRAKE = 7
SENSOR_GEAR = 8
SENSOR_OBDII_DIAGNOSTIC_CODE = 9
SENSOR_NIGHT_MODE = 10
SENSOR_ENVIRONMENT = 11
SENSOR_HVAC = 12
SENSOR_DRIVING_STATUS = 13
SENSOR_DEAD_RECKONING = 14
SENSOR_PASSENGER = 15
SENSOR_DOOR = 16
SENSOR_LIGHT = 17
SENSOR_TIRE_PRESSURE = 18
SENSOR_ACCELEROMETER = 19
SENSOR_GYROSCOPE = 20
SENSOR_GPS_SATELLITE = 21

SENSOR_NAMES: dict[int, str] = {
    1: "location",
    2: "compass",
    3: "speed",
    4: "rpm",
    5: "odometer",
    6: "fuel",
    7: "parking_brake",
    8: "gear",
    9: "obd2",
    10: "night_mode",
    11: "environment",
    12: "hvac",
    13: "driving_status",
    14: "dead_reckoning",
    15: "passenger",
    16: "door",
    17: "light",
    18: "tire_pressure",
    19: "accelerometer",
    20: "gyroscope",
    21: "gps_satellite",
}

# --- Bluetooth channel (Ch 7) ---
MSG_BT_PAIRING_REQ = 0x8001
MSG_BT_PAIRING_RESP = 0x8002
MSG_BT_AUTH_DATA = 0x8003
MSG_BT_AUTH_RESULT = 0x8004

# --- Wi-Fi Projection channel (Ch 11) ---
MSG_WIFI_CRED_REQ = 0x8001
MSG_WIFI_CRED_RESP = 0x8002

# --- Media Playback Status (Ch 9) & Navigation Status (Ch 10 — instrument cluster) ---
MSG_MEDIA_PLAYBACK_STATUS = 0x8001
MSG_MEDIA_PLAYBACK_INPUT = 0x8002
MSG_MEDIA_PLAYBACK_METADATA = 0x8003
MSG_NAV_STATUS = 0x8004
MSG_NAV_TURN_EVENT = 0x8005
MSG_NAV_DISTANCE_EVENT = 0x8006
MSG_NAV_NEXT_TURN_EVENT = 0x8007

# --- Phone Status & Generic Notifications ---
MSG_PHONE_STATUS = 0x8001
MSG_PHONE_STATUS_INPUT = 0x8002
MSG_GENERIC_NOTIF_SUBSCRIBE = 0x8001
MSG_GENERIC_NOTIF_UNSUBSCRIBE = 0x8002
MSG_GENERIC_NOTIF_MESSAGE = 0x8003
MSG_GENERIC_NOTIF_ACK = 0x8004

# --- AAP 1.7 VideoResolution enum -> (width, height) ---
VIDEO_RES_MAP: dict[int, tuple[int, int]] = {
    1: (800, 480),
    2: (1280, 720),
    3: (1920, 1080),
    4: (2560, 1440),
    5: (3840, 2160),
    6: (480, 800),
    7: (720, 1280),
    8: (1080, 1920),
    9: (1440, 2560),
    10: (2160, 3840),
}
VIDEO_RES_REV: dict[tuple[int, int], int] = {v: k for k, v in VIDEO_RES_MAP.items()}

# --- Wireless Projection Protocol (WPP) Bluetooth RFCOMM constants ---
AA_WIRELESS_BT_UUID = "4de17a00-52cb-11e6-bdf4-0800200c9a66"
AA_WIRELESS_TCP_PORT_DEFAULT = 5288

WPP_WIFI_START_REQ = 1
WPP_WIFI_INFO_REQ = 2
WPP_WIFI_INFO_RESP = 3
WPP_WIFI_VERSION_REQ = 4
WPP_WIFI_VERSION_RESP = 5
WPP_WIFI_CONNECT_STATUS = 6
WPP_WIFI_START_RESP = 7
WPP_WIFI_PING_REQ = 8
WPP_WIFI_PING_RESP = 9

# SecurityMode enum in WifiInfoResponse
WPP_SECURITY_UNKNOWN = 0
WPP_SECURITY_OPEN = 1
WPP_SECURITY_WEP_64 = 2
WPP_SECURITY_WEP_128 = 3
WPP_SECURITY_WPA_PERSONAL = 4
WPP_SECURITY_WPA2_PERSONAL = 8
WPP_SECURITY_WPA_WPA2_PERSONAL = 12

# AccessPointType enum in WifiInfoResponse
WPP_AP_STATIC = 0
WPP_AP_DYNAMIC = 1


# --- Minimal Protobuf wire helpers (zero external deps) ---
def pb_varint(val: int) -> bytes:
    out = bytearray()
    val &= 0xFFFFFFFFFFFFFFFF
    while True:
        b = val & 0x7F
        val >>= 7
        if val:
            out.append(b | 0x80)
        else:
            out.append(b)
            break
    return bytes(out)


def pb_field_varint(field_num: int, val: int) -> bytes:
    return pb_varint((field_num << 3) | 0) + pb_varint(val)


def pb_field_bytes(field_num: int, data: bytes) -> bytes:
    return pb_varint((field_num << 3) | 2) + pb_varint(len(data)) + data


def pb_field_str(field_num: int, text: str) -> bytes:
    return pb_field_bytes(field_num, text.encode("utf-8"))


def _pb_read_varint(data: bytes, pos: int) -> tuple[int, int]:
    result = 0
    shift = 0
    while pos < len(data):
        b = data[pos]
        pos += 1
        result |= (b & 0x7F) << shift
        if not (b & 0x80):
            return result, pos
        shift += 7
    return result, pos


def pb_packed_varints(data: bytes) -> list[int]:
    """Decode packed repeated varints from a protobuf length-delimited field."""
    out: list[int] = []
    pos = 0
    n = len(data)
    while pos < n:
        val, pos = _pb_read_varint(data, pos)
        out.append(val)
    return out


def pb_iter_fields(data: bytes):
    """Yield (field_num, wire_type, value) from a protobuf message."""
    pos = 0
    n = len(data)
    while pos < n:
        tag, pos = _pb_read_varint(data, pos)
        field_num = tag >> 3
        wire_type = tag & 0x07
        if wire_type == 0:
            val, pos = _pb_read_varint(data, pos)
            yield field_num, wire_type, val
        elif wire_type == 2:
            length, pos = _pb_read_varint(data, pos)
            yield field_num, wire_type, data[pos : pos + length]
            pos += length
        elif wire_type == 1:
            yield field_num, wire_type, data[pos : pos + 8]
            pos += 8
        elif wire_type == 5:
            yield field_num, wire_type, data[pos : pos + 4]
            pos += 4
        else:
            break


def pb_signed(val: int) -> int:
    """Interpret a 64-bit unsigned varint as signed two's complement."""
    return val - (1 << 64) if val >= (1 << 63) else val


# --- Multi-touch helpers ---
@dataclass(frozen=True)
class TouchPointer:
    x: int
    y: int
    pointer_id: int = 0


def parse_touch_event(data: bytes) -> tuple[list[TouchPointer], int, int]:
    """Parse AAP TouchEvent protobuf -> (pointers, action_index, action)."""
    pointers: list[TouchPointer] = []
    action_index = 0
    action = TOUCH_ACTION_MOVED
    for fnum, wtype, val in pb_iter_fields(data):
        if fnum == 1 and wtype == 2:
            px, py, pid = 0, 0, len(pointers)
            for pf, pw, pv in pb_iter_fields(val):
                if pf == 1 and pw == 0:
                    px = pv
                elif pf == 2 and pw == 0:
                    py = pv
                elif pf == 3 and pw == 0:
                    pid = pv
            pointers.append(TouchPointer(px, py, pid))
        elif fnum == 2 and wtype == 0:
            action_index = val
        elif fnum == 3 and wtype == 0:
            action = val
    return pointers, action_index, action


def build_touch_event(
    pointers: list[TouchPointer], action: int, action_index: int = 0
) -> bytes:
    """Encode AAP TouchEvent protobuf."""
    body = bytearray()
    for p in pointers:
        tloc = (
            pb_field_varint(1, max(0, int(p.x)))
            + pb_field_varint(2, max(0, int(p.y)))
            + pb_field_varint(3, int(p.pointer_id))
        )
        body.extend(pb_field_bytes(1, tloc))
    if action_index:
        body.extend(pb_field_varint(2, action_index))
    body.extend(pb_field_varint(3, action))
    return bytes(body)


def build_input_touch_report(
    pointers: list[TouchPointer],
    action: int,
    timestamp_us: int,
    action_index: int = 0,
) -> bytes:
    """Encode full InputEventIndication (timestamp + TouchEvent)."""
    tev = build_touch_event(pointers, action, action_index=action_index)
    return pb_field_varint(1, timestamp_us) + pb_field_bytes(3, tev)


def build_input_key_report(
    keycode: int,
    down: bool,
    timestamp_us: int,
    longpress: bool = False,
) -> bytes:
    """Encode full InputEventIndication (timestamp + KeyEvent)."""
    entry = (
        pb_field_varint(1, keycode)
        + pb_field_varint(2, 1 if down else 0)
        + pb_field_varint(3, 0)
        + pb_field_varint(4, 1 if longpress else 0)
    )
    return pb_field_varint(1, timestamp_us) + pb_field_bytes(
        2, pb_field_bytes(1, entry)
    )


# --- AAP 1.7 UpdateUiConfigRequest / Reply helpers ---
def parse_update_ui_config_req(data: bytes) -> dict[str, int]:
    """Parse AAP 1.7 UpdateUiConfigRequest (0x8009) for dynamic margins/insets."""
    out: dict[str, int] = {}
    for fnum, wtype, val in pb_iter_fields(data):
        if fnum == 1 and wtype == 2:
            # UiConfig { margins = 1 { top=1, bottom=2, left=3, right=4 }, content_insets = 2, ... }
            for uf, uw, uv in pb_iter_fields(val):
                if uf in (1, 2) and uw == 2:
                    prefix = "margin" if uf == 1 else "inset"
                    for mf, mw, mv in pb_iter_fields(uv):
                        if mw != 0:
                            continue
                        side = {1: "top", 2: "bottom", 3: "left", 4: "right"}.get(mf)
                        if side:
                            out[f"{prefix}_{side}"] = mv
    return out


def build_update_ui_config_reply(accepted: bool = True) -> bytes:
    """Encode AAP 1.7 UpdateUiConfigReply (0x800A)."""
    # field 1: UiConfig (optional echo), field 2: status / accepted (1=OK)
    return pb_field_varint(2, 1 if accepted else 0)


# --- WPP (Wireless Projection Protocol) RFCOMM framing ---
def pack_wpp_frame(msg_id: int, payload: bytes = b"") -> bytes:
    """Pack one WPP RFCOMM frame: uint16be payload_len + uint16be msg_id + payload."""
    return struct.pack(">HH", len(payload), msg_id) + payload


def unpack_wpp_frame(buf: bytes) -> tuple[int, bytes, bytes] | None:
    """Parse one WPP frame from buf -> (msg_id, payload, remainder) or None if incomplete."""
    if len(buf) < 4:
        return None
    plen, msg_id = struct.unpack_from(">HH", buf, 0)
    if len(buf) < 4 + plen:
        return None
    return msg_id, buf[4 : 4 + plen], buf[4 + plen :]


def build_wpp_wifi_start_req(ip_address: str, port: int) -> bytes:
    """WPP WifiStartRequest (msg_id=1): ip_address=1, port=2."""
    return pb_field_str(1, ip_address) + pb_field_varint(2, port)


def build_wpp_wifi_info_resp(
    ssid: str,
    passphrase: str,
    bssid: str,
    security_mode: int = WPP_SECURITY_WPA2_PERSONAL,
    ap_type: int = WPP_AP_STATIC,
) -> bytes:
    """WPP WifiInfoResponse (msg_id=3): ssid=1, key=2, bssid=3, security_mode=4, ap_type=5."""
    return (
        pb_field_str(1, ssid)
        + pb_field_str(2, passphrase)
        + pb_field_str(3, bssid)
        + pb_field_varint(4, security_mode)
        + pb_field_varint(5, ap_type)
    )


def build_wpp_wifi_version_resp(
    major: int = 1, minor: int = 0, device_serial: str = "nixpilot-orin-nx"
) -> bytes:
    """WPP WifiVersionResponse (msg_id=5)."""
    return (
        pb_field_varint(1, major)
        + pb_field_varint(2, minor)
        + pb_field_str(3, device_serial)
    )


def parse_wpp_wifi_start_resp(data: bytes) -> dict[str, object]:
    """Parse WPP WifiStartResponse (msg_id=7): ip_address=1, port=2, status=3."""
    res: dict[str, object] = {}
    for fnum, wtype, val in pb_iter_fields(data):
        if fnum == 1 and wtype == 2:
            res["ip_address"] = val.decode("utf-8", "replace")
        elif fnum == 2 and wtype == 0:
            res["port"] = val
        elif fnum == 3 and wtype == 0:
            res["status"] = pb_signed(val)
    return res


def parse_wpp_connect_status(data: bytes) -> int:
    """Parse WPP WifiConnectStatus (msg_id=6): status=1."""
    for fnum, wtype, val in pb_iter_fields(data):
        if fnum == 1 and wtype == 0:
            return pb_signed(val)
    return 0
