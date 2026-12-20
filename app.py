import asyncio, os, time, traceback
from datetime import datetime
from typing import Dict, List

from packets import AES_KEY, AES_IV
from storage import (
    list_teams, save_team, next_group_id, add_credits, deduct_credits,
    ensure_user, create_coupon, redeem_coupon, load_glory, save_glory,
)
import br_engine
from login import cache_get, cache_set, cache_invalidate

class Colors:
    GREEN = "\033[92m"; YELLOW = "\033[93m"; RED = "\033[91m"; CYAN = "\033[96m"; WHITE = "\033[97m"; RESET = "\033[0m"

def print_colored(t, c=Colors.WHITE): print(f"{c}{t}{Colors.RESET}", flush=True)

class BotState:
    def __init__(self):
        self.accounts: Dict[str, dict] = {}
        self.account_workers: Dict[str, asyncio.Task] = {}
        self.auth_to_game_id: Dict[str, str] = {}
        self.game_to_auth_id: Dict[str, str] = {}
        self.writers: Dict[str, list] = {}
        self.logs: List[dict] = []
        self.total_matches = 0
        self.matches_started = 0
        self.total_exp_gained = 0
        self.creating = False
        self.paused: set = set()
        self.start_time = time.time()
        self.group_meta: Dict[str, dict] = {}

    def log(self, msg, level="info"):
        t = datetime.now().strftime("%H:%M:%S")
        self.logs.append({"t": time.time(), "time": t, "message": str(msg), "level": level})
        if len(self.logs) > 800: self.logs = self.logs[-800:]
        c = Colors.CYAN if level == "info" else (Colors.GREEN if level in ("success", "ok") else (Colors.RED if level == "error" else Colors.YELLOW))
        print_colored(f"[{t}] [Yazan-{level.upper()}] {msg}", c)

    def _resolve_uid(self, uid):
        s = str(uid)
        if s in self.accounts: return s
        m = self.auth_to_game_id.get(s)
        if m and m in self.accounts: return m
        m2 = self.game_to_auth_id.get(s)
        if m2 and m2 in self.accounts: return m2
        return m or s

    def get_account(self, uid):
        if not uid: return {}
        return self.accounts.get(self._resolve_uid(uid), {})

    def register_account(self, uid, nickname, region="BD", level=1, exp=0,
                         likes=0, token=None, auth_uid=None, group_id=None, clan_id=None):
        uid = str(uid); auth_s = str(auth_uid) if auth_uid else None
        existing = dict(self.accounts.get(uid, {}))
        if auth_s and auth_s != uid and auth_s in self.accounts:
            old = self.accounts.pop(auth_s)
            for k, v in old.items(): existing.setdefault(k, v)
        if auth_s:
            self.auth_to_game_id[auth_s] = uid; self.game_to_auth_id[uid] = auth_s
        prev_status = existing.get("status")
        cur_status = prev_status if prev_status in ("PAUSED", "IN_MATCH", "SEARCHING", "IN_TEAM") else "ONLINE"
        self.accounts[uid] = {
            "uid": uid, "account_id": uid, "nickname": nickname, "region": region,
            "level": level, "exp": exp, "likes": likes,
            "token": token or existing.get("token"),
            "auth_uid": auth_s or existing.get("auth_uid"),
            "group_id": group_id or existing.get("group_id"),
            "clan_id": clan_id or existing.get("clan_id"),
            "status": cur_status, "current_exp": exp,
            "initial_exp": existing.get("initial_exp", exp),
            "gained_exp": existing.get("gained_exp", 0),
            "matches": existing.get("matches", 0),
            "matches_played": existing.get("matches", 0),
            "active_matches": existing.get("active_matches", 0),
            "last_match_time": existing.get("last_match_time", "Ready"),
            "is_paused": (cur_status == "PAUSED"),
            "updated_at": time.time(),
        }

    def update_status(self, uid, status, matches=None):
        key = self._resolve_uid(uid)
        if key in self.accounts:
            self.accounts[key]["status"] = status
            if matches is not None:
                self.accounts[key]["active_matches"] = int(matches)
            self.accounts[key]["is_paused"] = (status == "PAUSED")
            self.accounts[key]["updated_at"] = time.time()

    def update_exp(self, uid, exp, level=None):
        key = self._resolve_uid(uid)
        if key in self.accounts:
            a = self.accounts[key]; old = a.get("current_exp", 0)
            if exp > old:
                diff = exp - old
                a["gained_exp"] = a.get("gained_exp", 0) + diff
                self.total_exp_gained += diff
            a["current_exp"] = exp; a["exp"] = exp
            if level: a["level"] = level
            a["updated_at"] = time.time()

    def increment_match(self, uid):
        self.total_matches += 1
        key = self._resolve_uid(uid)
        if key in self.accounts:
            m = self.accounts[key].get("matches", 0) + 1
            self.accounts[key]["matches"] = m
            self.accounts[key]["matches_played"] = m
            self.accounts[key]["last_match_time"] = datetime.now().strftime("%H:%M:%S")
            self.accounts[key]["updated_at"] = time.time()

    def increment_match_started(self): self.matches_started += 1

    def is_paused(self, uid):
        s = str(uid); key = self._resolve_uid(s); alt = self.game_to_auth_id.get(key)
        return (s in self.paused) or (key in self.paused) or (bool(alt) and alt in self.paused)

    def toggle_pause(self, uid, state=None):
        s = str(uid); key = self._resolve_uid(s); alt = self.game_to_auth_id.get(key)
        if state is None: state = not self.is_paused(s)
        targets = {x for x in (s, key, alt) if x}
        if state:
            self.paused.update(targets); self.update_status(key, "PAUSED")
        else:
            self.paused.difference_update(targets); self.update_status(key, "ONLINE")
        return state

    def register_writer(self, uid, w): self.writers.setdefault(str(uid), []).append(w)
    def unregister_writer(self, uid, w):
        try: self.writers.get(str(uid), []).remove(w)
        except Exception: pass

    def close_writers_for_account(self, uid):
        for w in list(self.writers.get(str(uid), [])):
            try: w.close()
            except Exception: pass
        self.writers[str(uid)] = []

bot_state = BotState()
br_engine.set_bot_state(bot_state)

play_matches: List[asyncio.Task] = []
_team_states: Dict[str, dict] = {}
br_engine.set_shared_state(_team_states, play_matches)

async def create_four_accounts(region, clan_id, count=4, owner_id=None, nickname_style="Yazan",
                               progress_cb=None, region_label=None):
    from guest_generator import AccountGenerator
    bot_state.creating = True
    progress = []
    def _p(s):
        progress.append(s)
        if progress_cb:
            try: progress_cb(s)
            except Exception: pass
        bot_state.log(s, "info")

    try:
        _p(f"[GENERATOR] Starting {count} bots for region {region}...")
        loop = asyncio.get_running_loop()
        accounts = await loop.run_in_executor(
            None,
            lambda: AccountGenerator.generate_batch(
                count=count, region=region, prefix="Yazan",
                active_mode=True, callback=_p
            )
        )
        if not accounts:
            _p("[ERR] Generation failed."); return []
        _p(f"[DONE] Generated {len(accounts)} accounts")

        team_accounts = []
        for a in accounts:
            team_accounts.append({
                "uid": str(a["uid"]), "password": str(a["password"]),
                "account_id": str(a.get("account_id", "")),
                "nickname": nickname_style,
                "jwt_token": str(a.get("jwt_token") or a.get("token") or ""),
                "server_url": a.get("server_url") or "https://clientbp.ppmainecoonghj.com",
                "functional_addrs": str(a.get("functional_addrs") or ""),
                "informational_addrs": str(a.get("informational_addrs") or ""),
                "server_time": int(a.get("server_time") or time.time()),
                "aes_ak": a.get("aes_ak", ""), "iv_i": a.get("iv_i", ""),
                "release_version": "OB56",
                "client_version": str(a.get("client_version") or "1.135.3"),
                "client_version_code": str(a.get("client_version_code") or "2019121489"),
            })

        gid = next_group_id(clan_id)
        save_team(clan_id, region, team_accounts, gid, owner_id or 0, nickname_style=nickname_style)
        br_engine.set_group_expected_bots(gid, len(accounts))
        _p(f"[SAVED] Group {gid} ({len(accounts)} bots)")

        for a, ta in zip(accounts, team_accounts):
            uid_s = str(a["uid"]); tok = a.get("jwt_token") or a.get("token")
            if not tok: continue
            ak = a.get("aes_ak")
            if isinstance(ak, str) and ak:
                try: ak = bytes.fromhex(ak)
                except Exception: ak = AES_KEY
            elif not isinstance(ak, (bytes, bytearray)): ak = AES_KEY
            iv = a.get("iv_i")
            if isinstance(iv, str) and iv:
                try: iv = bytes.fromhex(iv)
                except Exception: iv = AES_IV
            elif not isinstance(iv, (bytes, bytearray)): iv = AES_IV
            entry = {
                "uid": uid_s, "password": str(a["password"]),
                "account_id": str(a.get("account_id") or uid_s),
                "nickname": nickname_style, "region": region,
                "level": int(a.get("level", 2) or 2), "exp": int(a.get("exp", 48) or 48),
                "likes": 0, "token": tok,
                "server_url": a.get("server_url") or "https://clientbp.ppmainecoonghj.com",
                "functional_addrs": a.get("functional_addrs") or "202.81.106.94:39699",
                "informational_addrs": a.get("informational_addrs") or "202.81.106.13:39801",
                "access_token": a.get("access_token"),
                "auth_type": "guest", "auth_uid": uid_s,
                "auth_password": str(a["password"]), "release_version": "OB56",
                "client_version": str(a.get("client_version") or "1.135.3"),
                "client_version_code": str(a.get("client_version_code") or "2019121489"),
                "aes_ak": ak, "iv_i": iv,
                "server_time": int(a.get("server_time") or time.time()),
            }
            existing = cache_get(uid_s)
            if not entry.get("access_token") and isinstance(existing, dict) and existing.get("access_token"):
                entry["access_token"] = existing["access_token"]
            cache_set(uid_s, entry)

        _p(f"[LAUNCH] Starting {len(accounts)} workers...")
        for i, a in enumerate(accounts):
            uid_s = str(a["uid"]); acc_id_s = str(a.get("account_id") or uid_s)
            bot_state.register_account(
                uid=acc_id_s, nickname=nickname_style, region=region,
                level=int(a.get("level", 2) or 2), exp=int(a.get("exp", 48) or 48),
                likes=0, token=a.get("jwt_token") or a.get("token"),
                auth_uid=uid_s, group_id=gid, clan_id=str(clan_id),
            )
            bot_state.update_status(acc_id_s, "CONNECTING", 0)
            task = asyncio.create_task(br_engine.account_loop_guest(
                uid_s, a["password"], region_override=region,
                clan_override=clan_id, group_id=gid,
            ))
            bot_state.account_workers[uid_s] = task
            _p(f"   [OK] Bot {i+1}/{len(accounts)} active (UID: {a['uid']})")

        bot_state.group_meta[gid] = {
            "clan_id": str(clan_id), "region": region,
            "count": len(accounts), "owner_id": owner_id,
            "nickname_style": nickname_style,
            "created_at": time.time(), "accounts": team_accounts,
        }
        cycle_task = asyncio.create_task(br_engine.cycle_manager(gid, team_accounts))
        bot_state.account_workers[f"cycle_{gid}"] = cycle_task
        _p(f"[READY] Group {gid} — all {len(accounts)} bots live!")
        return accounts
    except Exception as e:
        _p(f"[ERR] {e}"); traceback.print_exc(); return []
    finally:
        bot_state.creating = False

def get_glory(): return br_engine._load_glory()

def get_group_stats(group_id):
    teams = [t for t in list_teams() if str(t.get("group_id")) == str(group_id)]
    if not teams: return None
    team = teams[0]; accs = team.get("accounts", [])
    cid = str(team.get("clan_id", "")); reg = str(team.get("region", "BD")).upper()
    live_status = []; active = 0; closed = 0; total_gained = 0
    for a in accs:
        uid = str(a["uid"]); acc_id = str(a.get("account_id", uid))
        live = bot_state.get_account(uid) or bot_state.get_account(acc_id)
        st = str(live.get("status") or "OFFLINE").upper()
        paused = bool(live.get("is_paused"))
        if not paused and any(k in st for k in ("ONLINE", "IN_MATCH", "SEARCHING", "IN_TEAM", "JOINING", "CONNECTING")):
            active += 1
        mp = int(live.get("matches_played", live.get("matches", 0)) or 0)
        closed += mp
        gx = int(live.get("gained_exp", 0) or 0)
        total_gained += gx
        live_status.append({
            "uid": uid, "account_id": acc_id,
            "nickname": live.get("nickname") or a.get("nickname") or "Yazan",
            "status": st, "is_paused": paused,
            "matches_played": mp, "gained_exp": gx,
            "level": int(live.get("level") or a.get("level") or 2),
            "exp": int(live.get("exp") or a.get("exp") or 48),
            "active_matches": int(live.get("active_matches", 0) or 0),
            "glory": int(live.get("clan_glory", 0) or 0),
            "gained_glory": int(live.get("gained_glory", 0) or 0),
        })
    return {
        "group_id": group_id, "clan_id": cid, "region": reg,
        "accounts": live_status, "active": active, "closed_matches": closed,
        "total_gained_exp": total_gained, "total_glory_global": get_glory(),
        "team_name": team.get("clan_name") or f"Guild {cid}",
        "nickname_style": team.get("nickname_style", "Yazan"),
    }

def list_user_groups(owner_id):
    return [t for t in list_teams() if int(t.get("owner_id") or 0) == int(owner_id)]

def list_all_groups(): return list_teams()