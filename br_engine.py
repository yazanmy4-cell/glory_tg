import asyncio, socket, time
from collections import defaultdict
from datetime import datetime

from packets import (
    AES_KEY, AES_IV, CYCLE_ACTIVE_SECONDS, CYCLE_RECONNECT_WAIT,
    MATCH_IDLE_TIMEOUT, MAX_MATCH_DURATION, TEAM_CREATE_WAIT,
    TEAM_PEER_WAIT, TEAM_READY_DELAY, accept_invite, create_team,
    invite_player, ready_for_game, start_match_team,
)
from login import (
    cache_get, cache_set, cache_invalidate, decode_protobuf_dict,
    login_guest, resolve_host, build_tcp_startup, keepalive,
)
from storage import load_glory, save_glory
from udp import build_startup_packets, run_match

MAX_CONCURRENT_MATCHES = 4

_bot_state = None
_glory_lock = asyncio.Lock()
_glory_memo = None
_group_expected_bots = {}
_live_matches = defaultdict(int)
_SHARED_TEAM_STATES = None
_SHARED_PLAY_MATCHES = None

def set_bot_state(bs):
    global _bot_state
    _bot_state = bs

def set_shared_state(team_states, play_matches):
    global _SHARED_TEAM_STATES, _SHARED_PLAY_MATCHES
    _SHARED_TEAM_STATES = team_states
    _SHARED_PLAY_MATCHES = play_matches

def _load_glory():
    global _glory_memo
    if _glory_memo is not None: return _glory_memo
    d = load_glory(); _glory_memo = int(d.get("glory", 0)); return _glory_memo

def _save_glory(n):
    global _glory_memo
    _glory_memo = int(n)
    save_glory({"glory": int(n), "updated_at": datetime.now().isoformat()})

async def add_glory(n=1):
    async with _glory_lock:
        cur = _load_glory(); new = cur + n; _save_glory(new)
        if _bot_state: _bot_state.log(f"[GLORY] Updated: {cur} -> {new} (+{n})", "success")
        return new

def cache_get_(uid): return cache_get(uid)
def cache_set_(uid, data): cache_set(uid, data)
def cache_inv_(uid): cache_invalidate(uid)

def set_group_expected_bots(gid, count):
    _group_expected_bots[str(gid)] = int(count)

def get_group_expected_bots(gid):
    return _group_expected_bots.get(str(gid), 4)

async def _inc_match(uid):
    _live_matches[str(uid)] += 1; return _live_matches[str(uid)]

async def _dec_match(uid):
    _live_matches[str(uid)] = max(0, _live_matches[str(uid)] - 1); return _live_matches[str(uid)]

async def _get_match_count(uid): return _live_matches.get(str(uid), 0)
async def _get_total_match_count(): return sum(_live_matches.values())

async def refresh_account_profile(uid):
    cache_invalidate(uid)

async def account_loop_guest(uid, password, region_override=None, clan_override=None, group_id="default"):
    uid_str = str(uid)
    if _bot_state is None: return
    while True:
        try:
            _bot_state.update_status(uid_str, "CONNECTING")
            ad = await login_guest(uid_str, password, region_override or "BD")
            if ad == "BANNED":
                _bot_state.update_status(uid_str, "ERROR")
                _bot_state.log(f"[BANNED] {uid_str} — stopping worker", "error")
                break
            if not ad:
                _bot_state.log(f"Login failed for {uid_str}. Retrying in 2s...", "warning")
                await asyncio.sleep(2); continue
            _bot_state.log(f"[AUTHENTICATED] {uid_str} ({ad.get('nickname')}) | Group: {group_id}", "success")
            await _run_account_worker(ad, uid_str, region_override, clan_override, group_id)
            await asyncio.sleep(0.15)
        except asyncio.CancelledError:
            _bot_state.update_status(uid_str, "OFFLINE"); break
        except Exception as e:
            _bot_state.log(f"Loop error for {uid_str}: {e}", "error")
            await asyncio.sleep(1.5)

async def _run_account_worker(account_data, auth_uid, region_override=None, clan_override=None, group_id="default"):
    _team_states = _SHARED_TEAM_STATES or {}
    play_matches = _SHARED_PLAY_MATCHES or []

    uid_str = str(account_data["uid"])
    account_id = str(account_data.get("account_id") or uid_str)
    region = (region_override or account_data.get("region") or "BD").upper()
    _bot_state.register_account(
        uid=uid_str, nickname=account_data.get("nickname", "Yazan"),
        region=region, level=account_data.get("level", 1),
        exp=account_data.get("exp", 0), likes=account_data.get("likes", 0),
        token=account_data.get("token"), auth_uid=auth_uid,
        group_id=group_id, clan_id=clan_override,
    )
    if group_id not in _team_states:
        _team_states[group_id] = {
            "lock": asyncio.Lock(), "peers": {}, "members": set(),
            "leader_uid": None, "group_id": group_id, "status": "LOBBY",
        }
    ts = _team_states[group_id]
    key = account_data.get("aes_ak", AES_KEY)
    iv = account_data.get("iv_i", AES_IV)
    if not isinstance(key, (bytes, bytearray)): key = AES_KEY
    if not isinstance(iv, (bytes, bytearray)): iv = AES_IV
    writer = None; ka_task = None; coord_task = None
    try:
        addrs = str(account_data.get("functional_addrs") or "202.81.106.94:39699").strip()
        if ":" in addrs: host, port_s = addrs.split(":", 1); port = int(port_s)
        else: host, port = addrs, 39699
        rip = await resolve_host(host)
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(rip, port, family=socket.AF_INET), timeout=8.0
        )
        _bot_state.register_writer(uid_str, writer)
        try:
            sock_obj = writer.get_extra_info("socket")
            if sock_obj:
                sock_obj.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                sock_obj.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        except Exception: pass
        tcp_online = build_tcp_startup(account_id=account_id, token=account_data.get("token") or "",
                                       server_time=account_data.get("server_time") or int(time.time()),
                                       key=key, iv=iv, region=region)
        writer.write(bytes.fromhex(tcp_online)); await writer.drain()
        ka = keepalive(region)
        if ka: writer.write(ka); await writer.drain()
        _bot_state.log(f"[GATEWAY] Connected: {uid_str} (IP: {rip}:{port})", "success")
        _bot_state.update_status(uid_str, "ONLINE")
        async def _ka_loop():
            while not _bot_state.is_paused(uid_str):
                await asyncio.sleep(3.0)
                try:
                    if writer and not writer.is_closing():
                        p = keepalive(region)
                        if p: writer.write(p); await writer.drain()
                except Exception: break
        ka_task = asyncio.create_task(_ka_loop())
        async with ts["lock"]:
            ts["peers"][uid_str] = {"writer": writer, "account_id": account_id}
            if ts["leader_uid"] is None or uid_str < str(ts["leader_uid"]):
                ts["leader_uid"] = uid_str
        coord_task = asyncio.create_task(_team_coordinator(writer, ts, uid_str, account_id, key, iv, region, group_id))
        recv_buf = bytearray()
        async def read_frame():
            while True:
                if len(recv_buf) >= 5:
                    if recv_buf[1] == 0:
                        flen = int.from_bytes(recv_buf[2:5], "big"); total = 5 + flen
                        if 0 < flen <= 65536:
                            while len(recv_buf) < total:
                                more = await asyncio.wait_for(reader.read(8192), timeout=2.0)
                                if not more: return b""
                                recv_buf.extend(more)
                            frame = bytes(recv_buf[:total]); del recv_buf[:total]; return frame
                    frame = bytes(recv_buf); recv_buf.clear(); return frame
                if recv_buf:
                    try:
                        more = await asyncio.wait_for(reader.read(8192), timeout=0.15)
                        if not more: return b""
                        recv_buf.extend(more); continue
                    except asyncio.TimeoutError:
                        frame = bytes(recv_buf); recv_buf.clear(); return frame
                chunk = await asyncio.wait_for(reader.read(8192), timeout=1.0)
                if not chunk: return b""
                recv_buf.extend(chunk)
        while not _bot_state.is_paused(uid_str):
            try: data = await read_frame()
            except asyncio.TimeoutError: continue
            if not data: break
            hx = data.hex()
            if hx.startswith("05") and len(data) > 10:
                try:
                    if ts["leader_uid"] != uid_str:
                        acc = accept_invite(int(ts["leader_uid"] or 0), group_id, key, iv, region)
                        if not writer.is_closing(): writer.write(acc); await writer.drain()
                        rdy = ready_for_game(int(account_id), key, iv, region)
                        if not writer.is_closing(): writer.write(rdy); await writer.drain()
                        _bot_state.log(f"[TEAM {group_id}] {uid_str} Accepted Invite", "success")
                except Exception: pass
                continue
            if hx.startswith("0300") and len(data) >= 150:
                _bot_state.log(f"[MATCH FOUND] Gateway dispatched match to {uid_str}!", "success")
                try:
                    body = data[5:]; dec = decode_protobuf_dict(body)
                    r5 = dec.get("5", {}).get("data", {}) if isinstance(dec.get("5"), dict) else {}
                    server_ip_port = r5.get("2", {}).get("data")
                    udp_key = r5.get("3", {}).get("data")
                    token = r5.get("4", {}).get("data")
                    match_code = dec.get("42", {}).get("data") or r5.get("42", {}).get("data") or "30142"
                    block_val = r5.get("1", {}).get("data") or 0
                    if server_ip_port and udp_key and token:
                        thunder, sharma = await build_startup_packets(
                            token=token, udp_key=udp_key, match_code=match_code,
                            account_id=account_id, block_val=block_val,
                            server_ip=server_ip_port, region=region, client_version="1.135.3",
                        )
                        mi = await _inc_match(uid_str)
                        _bot_state.increment_match_started()
                        _bot_state.update_status(uid_str, "IN_MATCH", await _get_match_count(uid_str))
                        mt = asyncio.create_task(run_match(
                            server_ip_port=server_ip_port, thunder=thunder, sharma=sharma,
                            udp_key=udp_key, match_code=match_code, account_id=account_id,
                            region=region, client_version="1.135.3", key=key, iv=iv, match_index=mi,
                            log_fn=_bot_state.log, add_glory_fn=add_glory,
                            on_complete=lambda: refresh_account_profile(account_data),
                            is_paused_fn=lambda: _bot_state.is_paused(uid_str),
                            max_duration=MAX_MATCH_DURATION, idle_timeout=MATCH_IDLE_TIMEOUT,
                        ))
                        play_matches.append(mt)
                        asyncio.create_task(_track_match(mt, uid_str, account_data))
                except Exception as me:
                    _bot_state.log(f"Match parsing error: {me}", "error")
        if coord_task and not coord_task.done(): coord_task.cancel()
        if ka_task and not ka_task.done(): ka_task.cancel()
        if writer and not writer.is_closing():
            writer.close()
            try: await writer.wait_closed()
            except Exception: pass
    except Exception as e:
        _bot_state.log(f"Worker session error for {uid_str}: {e}", "error")
    finally:
        _bot_state.update_status(uid_str, "OFFLINE")
        async with ts["lock"]:
            ts["peers"].pop(uid_str, None)

async def _track_match(task, uid, account_data):
    try: await task
    finally:
        await _dec_match(uid)
        rem = await _get_match_count(uid)
        if _bot_state:
            _bot_state.update_status(uid, "IN_MATCH" if rem > 0 else "ONLINE", rem)

async def _team_coordinator(writer, ts, uid_str, account_id, key, iv, region, group_id):
    try:
        expected = get_group_expected_bots(group_id)
        deadline = time.time() + TEAM_PEER_WAIT
        while time.time() < deadline:
            async with ts["lock"]: n = len(ts["peers"])
            if n >= expected or _bot_state.is_paused(uid_str): break
            await asyncio.sleep(0.02)
        async with ts["lock"]:
            is_leader = (ts["leader_uid"] == uid_str)
            peers_copy = dict(ts["peers"])
        if not is_leader: return
        _bot_state.log(f"[TEAM {group_id}] {uid_str} is Leader — creating BR squad...", "success")
        await asyncio.sleep(TEAM_READY_DELAY)
        pkt = create_team(key, iv, region=region)
        if not writer.is_closing(): writer.write(pkt); await writer.drain()
        await asyncio.sleep(TEAM_CREATE_WAIT)
        targets = [int(p["account_id"]) for u, p in peers_copy.items() if u != uid_str and str(p.get("account_id")).isdigit()]
        for t in targets:
            try:
                inv = invite_player(t, key, iv, region)
                if not writer.is_closing(): writer.write(inv); await writer.drain()
                _bot_state.log(f"[TEAM {group_id}] Invited UID {t}", "info")
            except Exception: pass
            await asyncio.sleep(0.02)
        last_start_at = 0.0
        while not _bot_state.is_paused(uid_str):
            if (time.time() - last_start_at) >= 12.0:
                try:
                    rdy = ready_for_game(int(account_id), key, iv, region)
                    if not writer.is_closing(): writer.write(rdy); await writer.drain()
                    await asyncio.sleep(0.15)
                    sm = start_match_team(int(account_id), key, iv, region)
                    if not writer.is_closing():
                        writer.write(sm); await writer.drain()
                        last_start_at = time.time()
                        _bot_state.log(f"[TEAM {group_id}] Match Search Started by Leader {uid_str}", "info")
                except Exception: pass
            await asyncio.sleep(0.5)
    except asyncio.CancelledError: pass
    except Exception as e:
        _bot_state.log(f"Coordinator error: {e}", "error")

async def cycle_manager(group_id, accounts_snapshot):
    cycle_start = time.time()
    while True:
        if time.time() - cycle_start >= CYCLE_ACTIVE_SECONDS:
            _bot_state.log(f"[CYCLE {group_id}] 9 minutes elapsed — reconnecting all bots...", "info")
            for acc in accounts_snapshot:
                uid_s = str(acc.get("uid", ""))
                t = _bot_state.account_workers.get(uid_s)
                if t and not t.done():
                    try: t.cancel()
                    except Exception: pass
            while await _get_total_match_count() > 0:
                await asyncio.sleep(1.0)
            _bot_state.log(f"[CYCLE {group_id}] Reconnecting in {CYCLE_RECONNECT_WAIT}s...", "info")
            await asyncio.sleep(CYCLE_RECONNECT_WAIT)
            for acc in accounts_snapshot:
                uid_s = str(acc.get("uid", ""))
                pwd = str(acc.get("password", ""))
                reg = str(acc.get("region", "BD")).upper()
                clan = str(acc.get("clan_id", ""))
                if uid_s and pwd:
                    _bot_state.account_workers.pop(uid_s, None)
                    task = asyncio.create_task(account_loop_guest(uid_s, pwd, region_override=reg,
                                                                  clan_override=clan, group_id=group_id))
                    _bot_state.account_workers[uid_s] = task
                    _bot_state.log(f"[CYCLE {group_id}] Reconnected {uid_s}", "success")
            cycle_start = time.time()
            _bot_state.log(f"[CYCLE {group_id}] New 9-minute cycle started!", "success")
        await asyncio.sleep(1.0)