import asyncio, socket, struct, time, random
from login import resolve_host

async def uleb_encode(n):
    res = bytearray()
    while True:
        b = n & 0x7F; n >>= 7
        if n: res.append(b | 0x80)
        else: res.append(b); break
    return bytes(res)

async def tea_enc(v0, v1, k0, k1, k2, k3):
    delta = 0x9E3779B9; s = 0; MASK = 0xFFFFFFFF
    for _ in range(32):
        s = (s + delta) & MASK
        v0 = (v0 + ((((v1 << 4) & MASK) + k0) ^ ((v1 + s) & MASK) ^ (((v1 >> 5) & MASK) + k1))) & MASK
        v1 = (v1 + ((((v0 << 4) & MASK) + k2) ^ ((v0 + s) & MASK) ^ (((v0 >> 5) & MASK) + k3))) & MASK
    return v0, v1

async def tea_cbc_encrypt(padded, key_bytes):
    k = struct.unpack(">4I", key_bytes[:16])
    blocks = [padded[i:i + 8] for i in range(0, len(padded), 8)]
    out = bytearray(); iv0 = iv1 = 0
    for blk in blocks:
        v0, v1 = struct.unpack(">2I", blk)
        v0 ^= iv0; v1 ^= iv1
        ev0, ev1 = await tea_enc(v0, v1, *k)
        out += struct.pack(">2I", ev0, ev1)
        iv0, iv1 = ev0, ev1
    return bytes(out)

async def crc7_buff(crc, buf):
    for b in buf:
        crc ^= b
        for _ in range(8):
            crc = ((crc >> 1) ^ 0x8C) if (crc & 1) else (crc >> 1)
    return crc & 0x7F

async def sv_frame(msg_key, cmd, content, key, encrypted=True):
    hdr = bytearray([msg_key, 0, cmd & 0xFF, (cmd >> 8) & 0xFF, 0, 0])
    tot = len(content)
    hdr.extend([tot & 0xFF, (tot >> 8) & 0xFF])
    raw = bytes(hdr) + content
    pad_len = (8 - (len(raw) % 8)) % 8
    padded = raw + bytes([pad_len] * pad_len) if pad_len else raw
    body = await tea_cbc_encrypt(padded, key) if encrypted else padded
    pkt = bytearray([0x5A, 0, len(body) & 0xFF, (len(body) >> 8) & 0xFF]) + body
    pkt[1] = await crc7_buff(0, pkt[2:])
    return bytes(pkt)

async def build_hello(text, key):
    return (await sv_frame(0x5B, 1, text.encode("utf-8"), key, encrypted=True)).hex()

async def build_startup_packets(token, udp_key, match_code, account_id, block_val,
                                server_ip="", region="BD", client_version="1.135.2",
                                access_token="", client_version_code="2019121489"):
    k = bytes.fromhex(udp_key)
    hello = await build_hello(f"{account_id}_2585", k)
    data = f"{token}|{match_code}|{account_id}|{block_val}|{region}|{client_version}".encode()
    pad_len = (8 - (len(data) % 8)) % 8
    padded = data + bytes([pad_len] * pad_len) if pad_len else data
    enc = await tea_cbc_encrypt(padded, k)
    frame = bytearray([0x5A, 0, len(enc) & 0xFF, (len(enc) >> 8) & 0xFF]) + enc
    frame[1] = await crc7_buff(0, frame[2:])
    return hello, bytes(frame).hex()

async def run_match(server_ip_port, thunder, sharma, udp_key, match_code, account_id,
                    region, client_version, key, iv, match_index,
                    log_fn=None, add_glory_fn=None, on_complete=None,
                    is_paused_fn=None, max_duration=1500, idle_timeout=30.0):
    t0 = time.time(); sock = None; completed = False; stop_event = asyncio.Event()
    try:
        if ":" not in server_ip_port:
            if log_fn: log_fn(f"[MATCH #{match_index}] Invalid server: {server_ip_port}", "error")
            return False
        ip, port_s = server_ip_port.split(":", 1); port = int(port_s)
        rip = await resolve_host(ip)
        loop = asyncio.get_event_loop()
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try: sock.bind(("0.0.0.0", 0))
        except Exception: pass
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 262144)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 262144)
        except Exception: pass
        sock.setblocking(False)
        udp_key_bytes = bytes.fromhex(udp_key)
        hello_hex = await build_hello(f"{account_id}_2585", udp_key_bytes)
        await loop.sock_sendto(sock, bytes.fromhex(hello_hex), (rip, port))
        if log_fn: log_fn(f"[MATCH #{match_index}] UDP Handshake -> {server_ip_port} (DNS: {rip})", "info")
        await asyncio.sleep(0.3)
        await loop.sock_sendto(sock, bytes.fromhex(thunder), (rip, port))
        await asyncio.sleep(0.2)
        await loop.sock_sendto(sock, bytes.fromhex(sharma), (rip, port))
        if log_fn: log_fn(f"[MATCH #{match_index}] Startup Packets Delivered", "success")
        async def keepalive():
            while not stop_event.is_set():
                try:
                    ping = await sv_frame(0x6D, 1, b"\x01", udp_key_bytes)
                    await loop.sock_sendto(sock, ping, (rip, port))
                except Exception: pass
                await asyncio.sleep(3.0)
        async def anti_afk():
            while not stop_event.is_set():
                try:
                    await asyncio.sleep(random.uniform(2.0, 4.0))
                    fire = await sv_frame(0x68, 104, b"\x01\x00", udp_key_bytes)
                    await loop.sock_sendto(sock, fire, (rip, port))
                except Exception: pass
        ping_t = asyncio.create_task(keepalive()); afk_t = asyncio.create_task(anti_afk())
        last_activity = time.time()
        while time.time() - t0 < max_duration:
            if is_paused_fn and is_paused_fn(): break
            try:
                resp, _ = await asyncio.wait_for(loop.sock_recvfrom(sock, 65535), timeout=2.0)
                if resp:
                    last_activity = time.time()
                    if len(resp) >= 4:
                        cmd = resp[2] | (resp[3] << 8)
                        if cmd in (103, 107):
                            if log_fn: log_fn(f"[MATCH #{match_index}] Server Match Finished! (CMD: {cmd})", "success")
                            completed = True
                            if add_glory_fn: await add_glory_fn(1)
                            break
            except asyncio.TimeoutError:
                if time.time() - last_activity > idle_timeout:
                    if log_fn: log_fn(f"[MATCH #{match_index}] Natural Match Complete (Idle Timeout)", "success")
                    completed = True
                    if add_glory_fn: await add_glory_fn(1)
                    break
            except Exception: await asyncio.sleep(0.5)
        stop_event.set(); ping_t.cancel(); afk_t.cancel()
    except Exception as e:
        if log_fn: log_fn(f"[MATCH #{match_index}] Match error: {e}", "error")
    finally:
        stop_event.set()
        if sock:
            try: sock.close()
            except Exception: pass
        if completed and on_complete:
            try: asyncio.create_task(on_complete())
            except Exception: pass
    return completed