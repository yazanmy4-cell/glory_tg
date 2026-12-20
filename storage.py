import json, os, time, hashlib, secrets, uuid

BASE = os.path.dirname(os.path.abspath(__file__))

USERS_FILE   = os.path.join(BASE, "users.json")
COUPONS_FILE = os.path.join(BASE, "coupons.json")
GLORY_FILE   = os.path.join(BASE, "glory.json")
DEVICES_FILE = os.path.join(BASE, "devices.json")
TOKEN_FILE   = os.path.join(BASE, "token_cache.json")
TEAMS_DIR    = os.path.join(BASE, "teams")
ADMINS_FILE  = os.path.join(BASE, "admins.json")

os.makedirs(TEAMS_DIR, exist_ok=True)

def _r(path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default

def _w(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    os.replace(tmp, path)

def load_users():   return _r(USERS_FILE, {})
def save_users(u):  _w(USERS_FILE, u)
def load_coupons(): return _r(COUPONS_FILE, {})
def save_coupons(c):_w(COUPONS_FILE, c)
def load_glory():   return _r(GLORY_FILE, {"glory": 0})
def save_glory(g):  _w(GLORY_FILE, g)
def load_devices(): return _r(DEVICES_FILE, {})
def save_devices(d):_w(DEVICES_FILE, d)
def load_token_cache(): return _r(TOKEN_FILE, {})
def save_token_cache(c):_w(TOKEN_FILE, c)

def load_admins():
    d = _r(ADMINS_FILE, {})
    if "ids" not in d:
        d["ids"] = []
        _w(ADMINS_FILE, d)
    return d

def save_admins(d): _w(ADMINS_FILE, d)

def is_admin(uid):
    return int(uid) in [int(x) for x in load_admins().get("ids", [])]

def add_admin(uid):
    d = load_admins()
    if int(uid) not in [int(x) for x in d["ids"]]:
        d["ids"].append(int(uid))
        save_admins(d)

def ensure_user(uid, username="user"):
    u = load_users()
    k = str(uid)
    if k not in u:
        u[k] = {"id": int(uid), "username": username, "credits": 0, "guilds": [], "created": time.time()}
        save_users(u)
    return u[k]

def get_user(uid):
    return load_users().get(str(uid))

def add_credits(uid, n):
    u = load_users(); k = str(uid)
    if k not in u: return None
    u[k]["credits"] = int(u[k].get("credits", 0)) + int(n)
    save_users(u)
    return u[k]["credits"]

def set_credits(uid, n):
    u = load_users(); k = str(uid)
    if k not in u: return None
    u[k]["credits"] = int(n); save_users(u); return u[k]["credits"]

def deduct_credits(uid, n):
    u = load_users(); k = str(uid)
    if k not in u: return False
    cur = int(u[k].get("credits", 0))
    if cur < n: return False
    u[k]["credits"] = cur - n; save_users(u); return True

def create_coupon(code, credits, created_by):
    c = load_coupons(); code = code.strip().upper()
    if code in c: return False
    c[code] = {"credits": int(credits), "created_by": int(created_by), "created": time.time(), "used_by": None, "used_at": None}
    save_coupons(c); return True

def redeem_coupon(code, uid):
    c = load_coupons(); code = code.strip().upper()
    rec = c.get(code)
    if not rec or rec.get("used_by"): return None
    rec["used_by"] = int(uid); rec["used_at"] = time.time(); c[code] = rec
    save_coupons(c)
    add_credits(uid, rec["credits"])
    return rec["credits"]

def list_teams():
    out = []
    for f in os.listdir(TEAMS_DIR):
        if f.startswith("group_") and f.endswith(".json"):
            try:
                with open(os.path.join(TEAMS_DIR, f), "r", encoding="utf-8") as fp:
                    d = json.load(fp); d["_file"] = f; out.append(d)
            except Exception:
                pass
    return out

def save_team(clan_id, region, accounts, group_id, owner_id, clan_name="", nickname_style="Yazan"):
    path = os.path.join(TEAMS_DIR, f"group_{group_id}.json")
    data = {
        "clan_id": str(clan_id), "clan_name": clan_name or f"Guild {clan_id}",
        "region": str(region).upper(), "group_id": str(group_id),
        "owner_id": int(owner_id), "created_at": time.time(),
        "nickname_style": nickname_style, "accounts": accounts,
    }
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    return path

def next_group_id(clan_id):
    base = str(clan_id).strip()
    if not os.path.exists(os.path.join(TEAMS_DIR, f"group_{base}.json")):
        return base
    i = 2
    while os.path.exists(os.path.join(TEAMS_DIR, f"group_{base}_{i}.json")):
        i += 1
    return f"{base}_{i}"