import asyncio, json, socket, ssl, time, random, uuid
import aiohttp
from Crypto.Cipher import AES
from Crypto.Util.Padding import pad

from packets import AES_KEY, AES_IV, HEX_KEY, REGION_LANG
from storage import load_devices, save_devices, load_token_cache, save_token_cache

TOKEN_CACHE_TTL = 21600

REGION_CLIENT_URLS = {
    "IND": "https://clientbp.freefireind.in",
    "BR":  "https://client.us.freefiremobile.com",
    "US":  "https://client.us.freefiremobile.com",
    "NA":  "https://client.us.freefiremobile.com",
    "SAC": "https://client.us.freefiremobile.com",
}

REGIONAL_IPS = {
    "BD":  ["103.230.106.1", "103.230.106.2"],
    "IND": ["103.87.212.1",  "103.87.212.2"],
    "ME":  ["95.172.65.1",   "95.172.65.2"],
    "BR":  ["177.54.144.1",  "177.54.144.2"],
    "NA":  ["104.171.100.1", "104.171.100.2"],
    "US":  ["104.171.100.1", "104.171.100.2"],
    "SAC": ["177.54.144.1",  "177.54.144.2"],
    "EU":  ["185.218.127.1", "185.218.127.2"],
    "RU":  ["185.218.127.1", "185.218.127.2"],
    "CIS": ["185.218.127.1", "185.218.127.2"],
}

def canonical_region(r):
    r = str(r or "BD").upper().strip()
    if r in ("EUROPE", "EU"): return "EU"
    if r == "CIS": return "RU"
    return r or "BD"

def registration_lang(r):
    return REGION_LANG.get(canonical_region(r), "en")

def default_client_url(region="BD"):
    return REGION_CLIENT_URLS.get(canonical_region(region), "https://clientbp.ppmainecoonghj.com")

def normalize_server_url(url, region="BD"):
    reg = canonical_region(region)
    u = str(url or "").strip().rstrip("/")
    if reg == "IND":
        if not u or "client.ind.freefiremobile.com" in u or "ppmainecoonghj.com" in u:
            return "https://clientbp.freefireind.in"
    elif reg in ("BR", "US", "NA", "SAC"):
        if not u or "ppmainecoonghj.com" in u:
            return "https://client.us.freefiremobile.com"
    return u or default_client_url(reg)

def get_device(uid, region="BD"):
    devs = load_devices()
    k = str(uid)
    reg = canonical_region(region)
    ips = REGIONAL_IPS.get(reg, REGIONAL_IPS["BD"])
    if k in devs and isinstance(devs[k], dict) and devs[k].get("unique_device_id"):
        return devs[k]
    nd = {
        "unique_device_id": f"Google|{uuid.uuid4()}",
        "client_ip": random.choice(ips),
        "brand": "samsung",
        "model": "samsung SM-E135F",
        "gpu_renderer": "Mali-G52",
        "system_software": "Android OS 14 / API-34 (UP1A.231005.007/E135FXXSEEZE2)",
    }
    devs[k] = nd
    save_devices(devs)
    return nd

def cache_get(uid):
    c = load_token_cache()
    e = c.get(str(uid))
    if not e: return None
    ts = e.get("cached_at", 0)
    if time.time() - ts > TOKEN_CACHE_TTL:
        del c[str(uid)]; save_token_cache(c); return None
    if isinstance(e.get("aes_ak"), str) and e["aes_ak"]:
        try: e["aes_ak"] = bytes.fromhex(e["aes_ak"])
        except Exception: e["aes_ak"] = AES_KEY
    if isinstance(e.get("iv_i"), str) and e["iv_i"]:
        try: e["iv_i"] = bytes.fromhex(e["iv_i"])
        except Exception: e["iv_i"] = AES_IV
    return e

def cache_set(uid, data):
    c = load_token_cache()
    entry = dict(data); entry["cached_at"] = time.time()
    for k in ("aes_ak", "iv_i"):
        if isinstance(entry.get(k), (bytes, bytearray)):
            entry[k] = entry[k].hex()
    c[str(uid)] = entry
    save_token_cache(c)

def cache_invalidate(uid):
    c = load_token_cache()
    if str(uid) in c:
        del c[str(uid)]; save_token_cache(c)

async def resolve_host(hostname):
    try: socket.inet_aton(hostname); return hostname
    except Exception: pass
    try:
        loop = asyncio.get_running_loop()
        info = await asyncio.wait_for(loop.getaddrinfo(hostname, None, family=socket.AF_INET), timeout=2.0)
        if info: return info[0][4][0]
    except Exception: pass
    return hostname

def _decode_varint(data, offset):
    result = 0; shift = 0
    while offset < len(data):
        b = data[offset]; offset += 1
        result |= (b & 0x7F) << shift
        if not (b & 0x80): return result, offset
        shift += 7
        if shift > 64: return None, offset
    return None, offset

def decode_protobuf_dict(data):
    result = {}; offset = 0
    while offset < len(data):
        tag, offset = _decode_varint(data, offset)
        if tag is None: break
        wt = tag & 7; fn = str(tag >> 3)
        if wt == 0:
            v, offset = _decode_varint(data, offset)
            result[fn] = {"type": "int", "data": v}
        elif wt == 2:
            ln, offset = _decode_varint(data, offset)
            if ln is None or offset + ln > len(data): break
            vb = data[offset:offset + ln]; offset += ln
            try: result[fn] = {"type": "str", "data": vb.decode("utf-8")}
            except Exception: result[fn] = {"type": "bytes", "data": vb}
        else: break
    return result

def _extract_raw_key_iv(resp_bytes, offset=0):
    try:
        buf = resp_bytes[offset:]; pos = 0; raw = {}
        while pos < len(buf):
            tag, pos = _decode_varint(buf, pos)
            if tag is None: break
            fn, wt = tag >> 3, tag & 7
            if wt == 0: _, pos = _decode_varint(buf, pos)
            elif wt == 2:
                ln, pos = _decode_varint(buf, pos)
                if ln is None or pos + ln > len(buf): break
                raw[fn] = buf[pos:pos + ln]; pos += ln
            elif wt == 1: pos += 8
            elif wt == 5: pos += 4
            else: break
        for kf, vf in ((22, 23), (24, 25), (6, 7)):
            k = raw.get(kf); v = raw.get(vf)
            if isinstance(k, (bytes, bytearray)) and len(k) == 16 and isinstance(v, (bytes, bytearray)) and len(v) == 16:
                return bytes(k), bytes(v)
    except Exception: pass
    return AES_KEY, AES_IV

def build_login_payload(access_token, open_id, platform, version, lang_code="en", region="BD", client_ip=None, device_id=None):
    def f(fn, v):
        if isinstance(v, int): return _gen_varint((fn << 3) | 0) + _gen_varint(v)
        if isinstance(v, str):
            b = v.encode()
            return _gen_varint((fn << 3) | 2) + _gen_varint(len(b)) + b
        if isinstance(v, (bytes, bytearray)):
            return _gen_varint((fn << 3) | 2) + _gen_varint(len(v)) + bytes(v)
        if isinstance(v, dict):
            sub = b"".join(f(int(k), vv) for k, vv in v.items())
            return _gen_varint((fn << 3) | 2) + _gen_varint(len(sub)) + sub
        return b""
    dev = {
        1: device_id or f"Google|{uuid.uuid4()}",
        2: client_ip or "103.230.106.1",
        3: "samsung", 4: "samsung SM-E135F",
        5: "Android OS 14 / API-34", 6: "Mali-G52",
        7: "Google", 8: "en", 9: "googleplay", 10: "Android", 11: 1,
    }
    payload = {1: str(open_id), 2: str(access_token), 3: int(platform), 4: str(version),
               5: lang_code, 6: str(region).upper(), 10: 1, 11: dev}
    return b"".join(f(int(k), v) for k, v in payload.items())

def _gen_varint(n):
    if n < 0: return b""
    out = bytearray()
    while True:
        b = n & 0x7F; n >>= 7
        if n: out.append(b | 0x80)
        else: out.append(b); break
    return bytes(out)

async def major_login(payload, login_url, release_version):
    url = f"{login_url.rstrip('/')}/MajorLogin"
    hdrs = {
        "Host": "loginbp.ppmainecoonghj.com", "Accept": "*/*",
        "Accept-Encoding": "deflate, gzip", "Authorization": "Bearer ",
        "Content-Type": "application/x-www-form-urlencoded",
        "ReleaseVersion": release_version,
        "User-Agent": "UnityPlayer/2018.4.12f1 (UnityWebRequest/1.0, libcurl/8.5.0-DEV)",
        "X-GA": "v1 1", "X-GA-SV": str(int(time.time())),
        "X-Unity-Version": "2018.4.12f1",
    }
    try:
        ctx = ssl.create_default_context(); ctx.check_hostname = False; ctx.verify_mode = ssl.CERT_NONE
        conn = aiohttp.TCPConnector(family=socket.AF_INET, ssl=ctx)
        async with aiohttp.ClientSession(connector=conn, timeout=aiohttp.ClientTimeout(total=12)) as s:
            async with s.post(url, headers=hdrs, data=payload) as r:
                if r.status != 200: return None
                rb = await r.read()
                low = rb.decode("latin1", errors="ignore").lower()
                if any(w in low for w in ("protection bypass", "suspended", "account banned", "modifiers")):
                    return "BANNED"
                best = None; best_score = -1; best_off = 0
                for off in [0, 64, 48, 32, 80, 16, 128, 8, 96, 60, 56, 40, 24, 20]:
                    if off >= len(rb): continue
                    cand = decode_protobuf_dict(rb[off:])
                    if not cand: continue
                    keys = set(cand.keys())
                    has_jwt = "8" in keys
                    has_url = "10" in keys
                    if not has_jwt:
                        st = cand.get("2", {}).get("data") if isinstance(cand.get("2"), dict) else cand.get("2")
                        msg = cand.get("5", {}).get("data") if isinstance(cand.get("5"), dict) else cand.get("5")
                        if st in {2, 3, 8, 9, 10, 14, 15} or (msg and any(w in str(msg).lower() for w in ("ban", "suspend", "frozen", "terminated", "block", "disabled", "restricted", "modifier"))):
                            return "BANNED"
                    score = len(cand) + (100 if has_jwt else 0) + (50 if has_url else 0)
                    if score > best_score:
                        best, best_score, best_off = cand, score, off
                    if has_jwt and has_url: break
                if best:
                    ak, iv = _extract_raw_key_iv(rb, best_off)
                    best["__AES_AK__"] = ak; best["__IV_I__"] = iv
                return best
    except Exception:
        return None

async def get_login_data(payload, jwt_token, server_url, release_version):
    base = (server_url or "https://clientbp.ppmainecoonghj.com").rstrip("/")
    url = f"{base}/GetLoginData"
    host = base.replace("https://", "").replace("http://", "").split("/")[0] or "clientbp.ppmainecoonghj.com"
    hdrs = {
        "Host": host, "Accept": "*/*", "Accept-Encoding": "deflate, gzip",
        "Authorization": f"Bearer {jwt_token}",
        "Content-Type": "application/x-www-form-urlencoded",
        "ReleaseVersion": release_version,
        "User-Agent": "UnityPlayer/2018.4.12f1 (UnityWebRequest/1.0, libcurl/8.5.0-DEV)",
        "X-GA": "v1 1", "X-GA-SV": str(int(time.time())),
        "X-Unity-Version": "2018.4.12f1",
    }
    try:
        ctx = ssl.create_default_context(); ctx.check_hostname = False; ctx.verify_mode = ssl.CERT_NONE
        conn = aiohttp.TCPConnector(family=socket.AF_INET, ssl=ctx)
        async with aiohttp.ClientSession(connector=conn, timeout=aiohttp.ClientTimeout(total=10)) as s:
            async with s.post(url, headers=hdrs, data=payload) as r:
                if r.status != 200: return None
                content = await r.read()
                for off in [0, 64, 48, 32, 80, 16, 128, 8]:
                    if off >= len(content): continue
                    cand = decode_protobuf_dict(content[off:])
                    if cand and len(cand) >= 3: return cand
        return None
    except Exception:
        return None

async def get_version_config(region="BD"):
    reg = canonical_region(region)
    lang = REGION_LANG.get(reg, "en")
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=8)) as s:
            async with s.get(
                "https://version.ggwhitehawk.com/live/ver.php"
                f"?version=1.135.1&lang={lang}&device=android&channel=android"
                f"&appstore=googleplay&region={reg}&whitelist_version=1.3.0&whitelist_sp_version=1.0.0"
            ) as r:
                if r.status == 200:
                    d = await r.json()
                    return (d.get("latest_release_version") or "OB56",
                            d.get("remote_version") or "1.135.3",
                            d.get("server_url") or "https://loginbp.ppmainecoonghj.com/")
    except Exception: pass
    return "OB56", "1.135.3", "https://loginbp.ppmainecoonghj.com/"

async def login_guest(uid, password, region="BD"):
    cached = cache_get(uid)
    if cached: return cached
    region = canonical_region(region)
    release_v, app_version, login_url = await get_version_config(region)
    try:
        hdrs_grant = {
            "Host": "100067.connect.garena.com",
            "User-Agent": "Dalvik/2.1.0 (Linux; U; Android 12; SM-G998B Build/SP1A.210812.016)",
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept-Encoding": "gzip, deflate, br", "Connection": "close",
        }
        grant_data = {"uid": str(uid), "password": password, "response_type": "token",
                      "client_type": "2", "client_secret": HEX_KEY, "client_id": "100067"}
        open_id = access_token = None; platform = 4
        for attempt in range(4):
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as s:
                async with s.post("https://100067.connect.garena.com/oauth/guest/token/grant",
                                  headers=hdrs_grant, data=grant_data) as r:
                    if r.status == 403: return "BANNED"
                    if r.status == 200:
                        rj = await r.json()
                        open_id = rj.get("open_id"); access_token = rj.get("access_token")
                        platform = rj.get("platform", 4)
                        if open_id and access_token: break
            await asyncio.sleep(0.4)
        if not (open_id and access_token): return None
        dev = get_device(uid, region)
        payload = build_login_payload(access_token, open_id, platform, app_version,
                                      lang_code=registration_lang(region), region=region,
                                      client_ip=dev.get("client_ip"), device_id=dev.get("unique_device_id"))
        data_payload = build_login_payload(access_token, open_id, platform, app_version,
                                           lang_code=registration_lang(region), region=region,
                                           client_ip=dev.get("client_ip"), device_id=dev.get("unique_device_id"))
        res_json = await major_login(payload, login_url, release_v)
        if res_json == "BANNED": return "BANNED"
        if not res_json: return None
        def gd(rj, k):
            v = rj.get(str(k))
            if isinstance(v, dict) and "data" in v: return v["data"]
            return v if v is not None else None
        jwt_token = gd(res_json, 8)
        region_res = gd(res_json, 2) or region
        server_url = normalize_server_url(gd(res_json, 10), region_res)
        account_id = gd(res_json, 1)
        server_time = gd(res_json, 21)
        aes_ak = res_json.get("__AES_AK__") or AES_KEY
        iv_i = res_json.get("__IV_I__") or AES_IV
        if not jwt_token: return None
        ld = await get_login_data(data_payload, jwt_token, server_url, release_v)
        def gf(k, d=None):
            if not ld: return d
            v = ld.get(str(k))
            if isinstance(v, dict) and "data" in v: return v["data"]
            return v if v is not None else d
        nickname = gf(4) or "Yazan"
        level = int(gf(6, 1) or 1); exp = int(gf(7, 0) or 0); likes = int(gf(8, 0) or 0)
        func_addrs = gf(14) or "202.81.106.94:39699"
        info_addrs = gf(32) or "202.81.106.13:39801"
        account_data = {
            "uid": str(uid), "password": password,
            "account_id": str(account_id or uid),
            "nickname": nickname, "region": str(region_res or region).upper(),
            "level": level, "exp": exp, "likes": likes,
            "token": jwt_token, "server_url": server_url,
            "functional_addrs": func_addrs, "informational_addrs": info_addrs,
            "access_token": access_token, "aes_ak": aes_ak, "iv_i": iv_i,
            "server_time": int(server_time) if (server_time and str(server_time).isdigit()) else int(time.time()),
        }
        cache_set(uid, account_data)
        return account_data
    except Exception:
        return None

def build_tcp_startup(account_id, token, server_time, key, iv, region="BD"):
    uid_hex = f"{int(account_id):016x}"
    ts_hex = f"{int(server_time):08x}"
    c = AES.new(key if isinstance(key, (bytes, bytearray)) and len(key) == 16 else AES_KEY,
                AES.MODE_CBC,
                iv if isinstance(iv, (bytes, bytearray)) and len(iv) == 16 else AES_IV)
    enc = c.encrypt(pad(token.encode(), AES.block_size)).hex()
    enc_len = f"{len(enc)//2:08x}"
    reg = str(region or "BD").upper()
    pfx = "7319" if reg in ("BD", "ID") else ("7314" if reg == "IND" else "7315")
    return f"{pfx}{uid_hex}{ts_hex}00000000{ts_hex}{enc_len}{enc}"

def keepalive(region="BD"):
    reg = str(region or "BD").upper()
    return bytes.fromhex("0219" if reg in ("BD", "ID") else ("0214" if reg == "IND" else "0215"))