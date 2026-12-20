from Crypto.Cipher import AES
from Crypto.Util.Padding import pad

BR_MODE_ID = 1
BR_MAP_ID = 1
TEAM_MODE = True
TEAM_SIZE = 4
TEAM_BOTS = 4

NEW_DELAY = 0.05
START_INTERVAL = 0.15
MAX_MATCH_DURATION = 1500
MATCH_IDLE_TIMEOUT = 30.0

TEAM_PEER_WAIT = 10.0
TEAM_CREATE_WAIT = 0.2
TEAM_INVITE_WAIT = 0.2
TEAM_READY_DELAY = 0.1

CYCLE_ACTIVE_SECONDS = 540
CYCLE_RECONNECT_WAIT = 2.0

AES_KEY = b"4>!?DMF*4U+:T$.4"
AES_IV  = b"tru1*eN!tIC.b}j~"
HEX_KEY = "2ee44819e9b4598845141067b281621874d0d5d7af9d8f7e00c1e54715b7d1e3"

REGION_LANG = {
    "ME": "ar", "IND": "hi", "ID": "id", "VN": "vi", "TH": "th", "BD": "bn",
    "PK": "ur", "TW": "zh", "RU": "ru", "CIS": "ru", "SAC": "es", "BR": "pt",
    "NA": "es", "SG": "en", "US": "es", "EU": "de", "LK": "en",
}

def _varint(n):
    if n < 0: return b""
    out = bytearray()
    while True:
        b = n & 0x7F; n >>= 7
        if n: out.append(b | 0x80)
        else: out.append(b); break
    return bytes(out)

def create_proto(fields):
    buf = bytearray()
    for fn, v in fields.items():
        fn = int(fn)
        if isinstance(v, int):
            buf += _varint((fn << 3) | 0); buf += _varint(v)
        elif isinstance(v, str):
            enc = v.encode("utf-8")
            buf += _varint((fn << 3) | 2); buf += _varint(len(enc)); buf += enc
        elif isinstance(v, (bytes, bytearray)):
            buf += _varint((fn << 3) | 2); buf += _varint(len(v)); buf += v
        elif isinstance(v, dict):
            sub = create_proto(v)
            buf += _varint((fn << 3) | 2); buf += _varint(len(sub)); buf += sub
        elif isinstance(v, list):
            for item in v:
                if isinstance(item, dict):
                    sub = create_proto(item)
                    buf += _varint((fn << 3) | 2); buf += _varint(len(sub)); buf += sub
    return bytes(buf)

def aes_cbc(data, key=AES_KEY, iv=AES_IV):
    return AES.new(key, AES.MODE_CBC, iv).encrypt(pad(data, AES.block_size))

def encrypt_hex(hex_data):
    return aes_cbc(bytes.fromhex(hex_data)).hex()

def make_packet(proto_hex, prefix, key=AES_KEY, iv=AES_IV):
    A = encrypt_hex(proto_hex)
    O = len(A) // 2
    H = hex(O)[2:]; H = H if len(H) > 1 else "0" + H
    return bytes.fromhex(prefix + "0" * (8 - len(H)) + H + A)

_BRR_14_1 = "08FBA33B0522052002041B0222220007000C00010004000547E265AE1080779546762514110104076fa2e8770e748c3f6a68ed75000000ff08080500cacfa16d"
_BRR_14_3 = "0107090a0b120f19202729"
_BRR_14_7 = "1002"
_BRR_14_11 = "0362625351"

def _br_prefix(region="BD"):
    r = str(region or "BD").upper()
    if r == "IND": return "0514"
    if r == "BD":  return "0519"
    return "0515"

def create_team(key=AES_KEY, iv=AES_IV, game_version="1.135.3", region="BD"):
    reg = str(region or "BD").upper()
    fields = {1: 1, 2: {
        2: bytes.fromhex("01"), 3: 1, 4: 3, 5: "en",
        8: [{1: "IDC2", 3: reg}, {1: "IDC3", 3: reg}, {1: "IDC1", 3: reg}],
        9: 2, 10: bytes.fromhex("01090a0b1219202729"),
        11: 1, 13: 1,
        14: {1: _BRR_14_1, 2: 181, 3: bytes.fromhex(_BRR_14_3), 4: "vYY]", 6: 12,
             7: bytes.fromhex(_BRR_14_7), 8: str(game_version), 9: 6, 10: 1,
             11: b"\x03" + _BRR_14_11.encode()},
        19: 329, 21: bytes.fromhex("374f521955"),
        24: [{1: 3, 2: 395}, {1: 4, 2: 392}, {1: 5, 2: 192}, {1: 29, 2: 204},
             {1: 22, 2: 120}, {1: 14, 2: 175}, {1: 21}],
    }}
    return make_packet(create_proto(fields).hex(), _br_prefix(reg), key, iv)

def join_match(account_id, group_id, key=AES_KEY, iv=AES_IV, region="BD", game_version="1.135.3"):
    reg = str(region or "BD").upper()
    fields = {1: 4, 2: {
        1: int(account_id), 3: int(account_id),
        4: bytes.fromhex("0107090a0b120f19202729"), 8: 1,
        9: {1: _BRR_14_1, 2: 235, 3: {14: 80, 11: 86}, 4: "{Y\\R", 6: 13,
            7: {2: 4}, 8: str(game_version), 9: 2, 10: 1, 11: "0362625351"},
        10: str(group_id), 11: {1: "IDC1", 2: 107, 3: reg},
        13: "en", 16: "374f5219", 20: {1: 21},
        23: "a_6534489873065906362",
        24: "https://dl-sg-production.freefiremobile.com/",
        27: {1: 2, 2: 4},
    }}
    return make_packet(create_proto(fields).hex(), _br_prefix(reg), key, iv)

def start_match(account_id, key=AES_KEY, iv=AES_IV, region="BD"):
    reg = str(region or "BD").upper()
    fields = {1: 9, 2: {1: int(account_id), 7: {1: "IDC1", 2: 410, 3: reg}}}
    return make_packet(create_proto(fields).hex(), _br_prefix(reg), key, iv)

def invite_player(target_uid, key=AES_KEY, iv=AES_IV, region="BD"):
    reg = str(region or "BD").upper()
    fields = {1: 2, 2: {1: int(target_uid), 3: {1: "IDC1", 2: 500, 3: reg}}}
    return make_packet(create_proto(fields).hex(), _br_prefix(reg), key, iv)

def accept_invite(target_uid, group_id, key=AES_KEY, iv=AES_IV, region="BD"):
    reg = str(region or "BD").upper()
    fields = {1: 3, 2: {1: int(target_uid), 2: str(group_id), 3: {1: "IDC1", 2: 500, 3: reg}}}
    return make_packet(create_proto(fields).hex(), _br_prefix(reg), key, iv)

def ready_for_game(uid, key=AES_KEY, iv=AES_IV, region="BD"):
    reg = str(region or "BD").upper()
    fields = {1: 5, 2: {1: int(uid), 2: 1, 3: {1: "IDC1", 2: 500, 3: reg}}}
    return make_packet(create_proto(fields).hex(), _br_prefix(reg), key, iv)

def start_match_team(account_id, key=AES_KEY, iv=AES_IV, region="BD"):
    return start_match(account_id, key, iv, region)