"""
Database layer — Firebase Realtime Database with SQLite fallback.
Supports: users, balance, deposits, plans, hosted bots, admins + permissions, support.
"""
from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
from datetime import datetime, timezone, timedelta
from typing import Any, Optional

import config

logger = logging.getLogger(__name__)

def _as_dict(data) -> dict:
    """Firebase may return list when keys are 0..n — normalize to dict."""
    if data is None:
        return {}
    if isinstance(data, dict):
        return data
    if isinstance(data, list):
        out = {}
        for i, v in enumerate(data):
            if v is not None:
                out[str(i)] = v
        return out
    return {}



_fb_app = None
_fb_db = None
_use_firebase = False
_use_rest = False  # True = Database secret REST API
_lock = threading.RLock()
_sqlite_path = config.SQLITE_PATH


# ---------------------------------------------------------------------------
# Firebase REST (legacy Database secret) — works without service account
# ---------------------------------------------------------------------------

def _rest_base() -> str:
    url = (config.FIREBASE_DB_URL or "").rstrip("/")
    if url.endswith(".json"):
        url = url[:-5]
    return url


def _rest_url(path: str = "") -> str:
    path = (path or "").strip().strip("/")
    base = _rest_base()
    secret = (getattr(config, "FIREBASE_DB_SECRET", None) or "").strip()
    if path:
        u = f"{base}/{path}.json"
    else:
        u = f"{base}/.json"
    if secret:
        u += f"?auth={secret}"
    return u


def _rest_request(method: str, path: str = "", data=None):
    import urllib.request
    import urllib.error
    url = _rest_url(path)
    body = None
    headers = {"Content-Type": "application/json"}
    if data is not None:
        body = json.dumps(data).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read().decode("utf-8")
            if not raw or raw == "null":
                return None
            return json.loads(raw)
    except urllib.error.HTTPError as e:
        err = e.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Firebase REST {method} {path}: HTTP {e.code} {err}") from e


class _RestRef:
    """Minimal shim matching firebase_admin.db.Reference used in this file."""

    def __init__(self, path: str = ""):
        self.path = (path or "").strip().strip("/")

    def get(self):
        return _rest_request("GET", self.path)

    def set(self, value):
        return _rest_request("PUT", self.path, value)

    def update(self, value: dict):
        return _rest_request("PATCH", self.path, value)

    def delete(self):
        return _rest_request("DELETE", self.path)

    def push(self, value=None):
        # Firebase push generates a key via POST
        import urllib.request
        url = _rest_url(self.path)
        # POST to parent creates push id
        body = json.dumps(value if value is not None else {}).encode("utf-8")
        req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read().decode("utf-8")
            return json.loads(raw) if raw else None

    def child(self, key: str):
        key = str(key).strip().strip("/")
        if self.path:
            return _RestRef(f"{self.path}/{key}")
        return _RestRef(key)


def _ref(path: str = ""):
    """Unified reference: REST secret mode or Admin SDK."""
    path = (path or "").strip().strip("/")
    if _use_rest:
        return _RestRef(path)
    if _fb_db is None:
        raise RuntimeError("Firebase not active")
    return _ref(path or "/")


def _init_firebase() -> bool:
    """Try Admin SDK first; on failure use Database secret REST API."""
    global _fb_app, _fb_db, _use_firebase, _use_rest

    url = (config.FIREBASE_DB_URL or "").strip()
    if not url or "YOUR-PROJECT" in url:
        logger.warning("FIREBASE_DB_URL missing/invalid")
        return False

    # 1) Admin SDK (service account)
    try:
        import firebase_admin
        from firebase_admin import credentials, db as fb_db

        for name, app in list(getattr(firebase_admin, "_apps", {}).items()):
            try:
                firebase_admin.delete_app(app)
            except Exception:
                pass

        cred = None
        for path in (
            config.FIREBASE_CREDENTIALS,
            "firebase_service_account.json",
            "serviceAccount.json",
            "serviceAccountKey.json",
        ):
            if path and os.path.isfile(path):
                cred = credentials.Certificate(path)
                logger.info(f"Firebase credentials file: {path}")
                break
        if cred is None and (config.FIREBASE_CREDENTIALS_JSON or "").strip():
            data = json.loads(config.FIREBASE_CREDENTIALS_JSON)
            pk = data.get("private_key") or ""
            if "\\n" in pk:
                data["private_key"] = pk.replace("\\n", "\n")
            try:
                cred = credentials.Certificate(data)
            except Exception as e:
                logger.warning(f"Service account JSON invalid: {e}")
                cred = None

        if cred is not None:
            _fb_app = firebase_admin.initialize_app(cred, {"databaseURL": url})
            _fb_db = fb_db
            ping = _ref("platform/_ping")
            from datetime import datetime, timezone as _tz
            ping.set({"ok": True, "ts": datetime.now(_tz.utc).isoformat(), "mode": "admin_sdk"})
            _ = ping.get()
            _use_firebase = True
            _use_rest = False
            logger.info(f"Firebase Admin SDK OK → {url}")
            return True
    except Exception as e:
        logger.warning(f"Admin SDK failed ({e}); trying Database secret REST…")
        try:
            import firebase_admin
            for name, app in list(getattr(firebase_admin, "_apps", {}).items()):
                try:
                    firebase_admin.delete_app(app)
                except Exception:
                    pass
        except Exception:
            pass
        _fb_app = None
        _fb_db = None

    # 2) Legacy Database secret via REST
    secret = (getattr(config, "FIREBASE_DB_SECRET", None) or "").strip()
    if not secret:
        logger.error("No FIREBASE_DB_SECRET and Admin SDK failed")
        _use_firebase = False
        _use_rest = False
        return False
    try:
        _use_rest = True
        _use_firebase = True  # logical firebase mode
        from datetime import datetime, timezone as _tz
        _RestRef("platform/_ping").set({
            "ok": True,
            "ts": datetime.now(_tz.utc).isoformat(),
            "mode": "rest_secret",
        })
        got = _RestRef("platform/_ping").get()
        if not got:
            raise RuntimeError("REST ping returned empty — check DB URL / rules / secret")
        logger.info(f"Firebase REST (Database secret) OK → {url}")
        return True
    except Exception as e:
        logger.error(f"Firebase REST failed: {e}")
        _use_firebase = False
        _use_rest = False
        return False


def _sqlite_conn():
    conn = sqlite3.connect(_sqlite_path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def _init_sqlite():
    with _lock:
        conn = _sqlite_conn()
        c = conn.cursor()
        c.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                username TEXT,
                first_name TEXT,
                balance REAL DEFAULT 0,
                blocked INTEGER DEFAULT 0,
                created_at TEXT
            );
            CREATE TABLE IF NOT EXISTS deposits (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                amount REAL,
                method TEXT,
                tx_id TEXT,
                status TEXT DEFAULT 'pending',
                created_at TEXT,
                handled_by INTEGER,
                handled_at TEXT
            );
            CREATE TABLE IF NOT EXISTS plans (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT,
                price REAL,
                duration_days INTEGER,
                bot_limit INTEGER,
                status TEXT DEFAULT 'available'
            );
            CREATE TABLE IF NOT EXISTS user_plans (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                plan_id INTEGER,
                plan_name TEXT,
                bot_limit INTEGER,
                activated_at TEXT,
                expires_at TEXT,
                active INTEGER DEFAULT 1
            );
            CREATE TABLE IF NOT EXISTS bots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                bot_name TEXT,
                original_filename TEXT,
                file_path TEXT,
                status TEXT DEFAULT 'pending',
                uploaded_at TEXT,
                approved_at TEXT,
                approved_by INTEGER,
                notes TEXT,
                pid INTEGER,
                last_error TEXT
            );
            CREATE TABLE IF NOT EXISTS admins (
                user_id INTEGER PRIMARY KEY,
                username TEXT,
                permissions TEXT,
                added_by INTEGER,
                created_at TEXT
            );
            CREATE TABLE IF NOT EXISTS support_tickets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                username TEXT,
                first_name TEXT,
                message TEXT,
                status TEXT DEFAULT 'open',
                admin_reply TEXT,
                handled_by INTEGER,
                created_at TEXT,
                handled_at TEXT
            );
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT
            );
            CREATE TABLE IF NOT EXISTS payment_methods (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT,
                number TEXT,
                enabled INTEGER DEFAULT 1,
                created_at TEXT
            );
            CREATE TABLE IF NOT EXISTS logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                admin_id INTEGER,
                action TEXT,
                details TEXT,
                created_at TEXT
            );
            """
        )
        conn.commit()
        conn.close()


async def init_db():
    global _use_firebase
    # Always prepare SQLite so we can fall back instantly if Firebase dies mid-run
    if config.USE_SQLITE_FALLBACK:
        _init_sqlite()
    ok = _init_firebase()
    if not ok:
        if config.USE_SQLITE_FALLBACK:
            _use_firebase = False
            logger.warning(
                "⚠️ Firebase unavailable — using SQLite (hosting_bot.db). "
                "Fix: put a fresh serviceAccount JSON as firebase_service_account.json "
                "and set FIREBASE_DB_URL to your Realtime Database URL."
            )
        else:
            raise RuntimeError("Firebase not configured and SQLite fallback disabled")
    else:
        # Ensure platform root keys exist
        try:
            ref = _ref("platform")
            existing = ref.get()
            if existing is None:
                ref.set({
                    "users": {}, "deposits": {}, "plans": {}, "user_plans": {},
                    "admins": {}, "support": {}, "bots": {},
                    "payment_methods": {},
                    "settings": {"support_enabled": True},
                    "counters": {
                        "deposit": 0, "plan": 0, "bot": 0,
                        "support": 0, "user_plan": 0, "payment": 0,
                    },
                })
            else:
                # ensure missing sections
                if not isinstance(existing, dict):
                    existing = {}
                for key, default in (
                    ("payment_methods", {}),
                    ("bots", {}),
                    ("settings", {"support_enabled": True}),
                ):
                    if key not in existing:
                        _ref(f"platform/{key}").set(default)
                counters = _as_dict(_ref("platform/counters").get())
                if "payment" not in counters:
                    _ref("platform/counters/payment").set(0)
            # Seed main admins into Firebase admins node
            for aid in config.ADMIN_IDS:
                path = f"platform/admins/{aid}"
                if _ref(path).get() is None:
                    _ref(path).set({
                        "user_id": aid,
                        "username": "",
                        "permissions": list(config.PERMISSIONS),  # full
                        "added_by": aid,
                        "created_at": _now(),
                        "is_main": True,
                    })
            logger.info("Firebase platform ready")
        except Exception as e:
            logger.error(f"Firebase seed: {e}")
            if config.USE_SQLITE_FALLBACK:
                _init_sqlite()
                _use_firebase = False
                logger.warning("Falling back to SQLite after Firebase seed error")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


# ---------------------------------------------------------------------------
# Low-level Firebase helpers
# ---------------------------------------------------------------------------

def fb_get_raw(path: str = ""):
    if not _use_firebase:
        return None
    path = (path or "").strip().strip("/")
    ref = _ref(path or "/")
    return ref.get()


def fb_set_raw(path: str, value):
    if not _use_firebase:
        raise RuntimeError("Firebase not active")
    path = (path or "").strip().strip("/")
    _ref(path).set(value)


def fb_update_raw(path: str, value: dict):
    if not _use_firebase:
        raise RuntimeError("Firebase not active")
    path = (path or "").strip().strip("/")
    _ref(path).update(value)


def fb_delete_raw(path: str):
    if not _use_firebase:
        raise RuntimeError("Firebase not active")
    path = (path or "").strip().strip("/")
    if not path:
        raise ValueError("Root delete forbidden")
    _ref(path).delete()


def fb_list_children(path: str = ""):
    data = fb_get_raw(path)
    if isinstance(data, dict):
        return list(data.keys())
    return []


def fb_replace_root(data: dict):
    if not _use_firebase:
        raise RuntimeError("Firebase not active")
    _ref("/").set(data)


def fb_delete_root():
    if not _use_firebase:
        raise RuntimeError("Firebase not active")
    _ref("/").delete()


def _counter(name: str) -> int:
    """Atomic-ish counter for Firebase IDs."""
    if not _use_firebase:
        return 0
    ref = _ref(f"platform/counters/{name}")
    cur = ref.get() or 0
    try:
        cur = int(cur)
    except Exception:
        cur = 0
    cur += 1
    ref.set(cur)
    return cur


# ---------------------------------------------------------------------------
# Users
# ---------------------------------------------------------------------------

async def add_user(user_id: int, username: str = None, first_name: str = None):
    uid = int(user_id)
    if _use_firebase:
        ref = _ref(f"platform/users/{uid}")
        existing = ref.get()
        if existing:
            updates = {}
            if username is not None:
                updates["username"] = username
            if first_name is not None:
                updates["first_name"] = first_name
            if updates:
                ref.update(updates)
        else:
            ref.set({
                "user_id": uid,
                "username": username or "",
                "first_name": first_name or "",
                "balance": 0,
                "blocked": False,
                "created_at": _now(),
            })
        return
    with _lock:
        conn = _sqlite_conn()
        c = conn.cursor()
        c.execute(
            "INSERT OR IGNORE INTO users (user_id, username, first_name, balance, blocked, created_at) VALUES (?,?,?,0,0,?)",
            (uid, username or "", first_name or "", _now()),
        )
        if username is not None or first_name is not None:
            c.execute(
                "UPDATE users SET username=COALESCE(?,username), first_name=COALESCE(?,first_name) WHERE user_id=?",
                (username, first_name, uid),
            )
        conn.commit()
        conn.close()


async def get_user(user_id: int) -> Optional[dict]:
    uid = int(user_id)
    if _use_firebase:
        data = _ref(f"platform/users/{uid}").get()
        if not data:
            return None
        data["user_id"] = uid
        return data
    with _lock:
        conn = _sqlite_conn()
        row = conn.execute("SELECT * FROM users WHERE user_id=?", (uid,)).fetchone()
        conn.close()
        return dict(row) if row else None


async def get_all_users() -> list:
    if _use_firebase:
        data = _as_dict(_ref("platform/users").get())
        out = []
        for k, v in data.items():
            if isinstance(v, dict):
                v = dict(v)
                v["user_id"] = int(v.get("user_id") or k)
                out.append(v)
        return out
    with _lock:
        conn = _sqlite_conn()
        rows = conn.execute("SELECT * FROM users ORDER BY user_id").fetchall()
        conn.close()
        return [dict(r) for r in rows]


async def get_balance(user_id: int) -> float:
    u = await get_user(user_id)
    if not u:
        return 0.0
    try:
        return float(u.get("balance") or 0)
    except Exception:
        return 0.0


async def set_balance(user_id: int, amount: float):
    await add_user(user_id)
    uid = int(user_id)
    amount = float(amount)
    if _use_firebase:
        _ref(f"platform/users/{uid}/balance").set(amount)
        return
    with _lock:
        conn = _sqlite_conn()
        conn.execute("UPDATE users SET balance=? WHERE user_id=?", (amount, uid))
        conn.commit()
        conn.close()


async def add_balance(user_id: int, amount: float):
    bal = await get_balance(user_id)
    await set_balance(user_id, bal + float(amount))


async def deduct_balance(user_id: int, amount: float) -> bool:
    bal = await get_balance(user_id)
    amount = float(amount)
    if bal < amount:
        return False
    await set_balance(user_id, bal - amount)
    return True


async def update_user(user_id: int, **kwargs):
    uid = int(user_id)
    allowed = {"username", "first_name", "balance", "blocked"}
    data = {k: v for k, v in kwargs.items() if k in allowed}
    if not data:
        return
    if "balance" in data:
        data["balance"] = float(data["balance"])
    if "blocked" in data:
        data["blocked"] = bool(data["blocked"])
    if _use_firebase:
        await add_user(uid)
        _ref(f"platform/users/{uid}").update(data)
        return
    with _lock:
        conn = _sqlite_conn()
        parts = []
        vals = []
        for k, v in data.items():
            parts.append(f"{k}=?")
            vals.append(1 if (k == "blocked" and v) else (0 if k == "blocked" else v))
        vals.append(uid)
        conn.execute(f"UPDATE users SET {', '.join(parts)} WHERE user_id=?", vals)
        conn.commit()
        conn.close()


async def block_user(user_id: int, blocked: bool = True):
    await update_user(user_id, blocked=blocked)


async def delete_user(user_id: int) -> bool:
    uid = int(user_id)
    if _use_firebase:
        ref = _ref(f"platform/users/{uid}")
        if ref.get() is None:
            return False
        ref.delete()
        return True
    with _lock:
        conn = _sqlite_conn()
        cur = conn.execute("DELETE FROM users WHERE user_id=?", (uid,))
        conn.commit()
        ok = cur.rowcount > 0
        conn.close()
        return ok


# ---------------------------------------------------------------------------
# Admins + permissions
# ---------------------------------------------------------------------------

async def is_admin(user_id: int) -> bool:
    uid = int(user_id)
    if uid in config.ADMIN_IDS:
        return True
    if _use_firebase:
        data = _ref(f"platform/admins/{uid}").get()
        return bool(data)
    with _lock:
        conn = _sqlite_conn()
        row = conn.execute("SELECT user_id FROM admins WHERE user_id=?", (uid,)).fetchone()
        conn.close()
        return row is not None


async def is_main_admin(user_id: int) -> bool:
    return int(user_id) in config.ADMIN_IDS


async def get_admin_permissions(user_id: int) -> list:
    """Return list of permission keys. Main admins get ALL."""
    uid = int(user_id)
    if uid in config.ADMIN_IDS:
        return list(config.PERMISSIONS)
    if _use_firebase:
        data = _ref(f"platform/admins/{uid}").get()
        if not data:
            return []
        perms = data.get("permissions") or []
        if isinstance(perms, dict):
            perms = [k for k, v in perms.items() if v]
        return list(perms)
    with _lock:
        conn = _sqlite_conn()
        row = conn.execute("SELECT permissions FROM admins WHERE user_id=?", (uid,)).fetchone()
        conn.close()
        if not row:
            return []
        try:
            return json.loads(row["permissions"] or "[]")
        except Exception:
            return []


async def has_permission(user_id: int, perm: str) -> bool:
    if not await is_admin(user_id):
        return False
    if await is_main_admin(user_id):
        return True
    perms = await get_admin_permissions(user_id)
    return perm in perms


async def get_all_admins() -> list:
    out = []
    # main admins
    for aid in config.ADMIN_IDS:
        out.append({
            "user_id": aid,
            "username": "",
            "permissions": list(config.PERMISSIONS),
            "is_main": True,
            "added_by": aid,
            "created_at": "",
        })
    if _use_firebase:
        data = _as_dict(_ref("platform/admins").get())
        for k, v in data.items():
            if not isinstance(v, dict):
                continue
            uid = int(v.get("user_id") or k)
            if uid in config.ADMIN_IDS:
                continue
            v = dict(v)
            v["user_id"] = uid
            v["is_main"] = False
            if isinstance(v.get("permissions"), dict):
                v["permissions"] = [p for p, on in v["permissions"].items() if on]
            out.append(v)
        return out
    with _lock:
        conn = _sqlite_conn()
        rows = conn.execute("SELECT * FROM admins").fetchall()
        conn.close()
        for r in rows:
            d = dict(r)
            d["is_main"] = False
            try:
                d["permissions"] = json.loads(d.get("permissions") or "[]")
            except Exception:
                d["permissions"] = []
            if int(d["user_id"]) not in config.ADMIN_IDS:
                out.append(d)
        return out


async def add_admin(user_id: int, permissions: list = None, added_by: int = 0, username: str = ""):
    uid = int(user_id)
    perms = list(permissions) if permissions is not None else list(config.DEFAULT_ADMIN_PERMISSIONS)
    # never give "admins" to non-main unless main explicitly sets it
    if "admins" not in perms and uid not in config.ADMIN_IDS:
        pass
    if _use_firebase:
        _ref(f"platform/admins/{uid}").set({
            "user_id": uid,
            "username": username or "",
            "permissions": perms,
            "added_by": int(added_by or 0),
            "created_at": _now(),
            "is_main": uid in config.ADMIN_IDS,
        })
        return
    with _lock:
        conn = _sqlite_conn()
        conn.execute(
            "INSERT OR REPLACE INTO admins (user_id, username, permissions, added_by, created_at) VALUES (?,?,?,?,?)",
            (uid, username or "", json.dumps(perms), int(added_by or 0), _now()),
        )
        conn.commit()
        conn.close()


async def remove_admin(user_id: int) -> bool:
    uid = int(user_id)
    if uid in config.ADMIN_IDS:
        return False  # cannot remove main
    if _use_firebase:
        ref = _ref(f"platform/admins/{uid}")
        if ref.get() is None:
            return False
        ref.delete()
        return True
    with _lock:
        conn = _sqlite_conn()
        cur = conn.execute("DELETE FROM admins WHERE user_id=?", (uid,))
        conn.commit()
        ok = cur.rowcount > 0
        conn.close()
        return ok


async def set_admin_permissions(user_id: int, permissions: list) -> bool:
    uid = int(user_id)
    if uid in config.ADMIN_IDS:
        return True  # main always full
    perms = list(permissions or [])
    if _use_firebase:
        ref = _ref(f"platform/admins/{uid}")
        if ref.get() is None:
            return False
        ref.update({"permissions": perms})
        return True
    with _lock:
        conn = _sqlite_conn()
        cur = conn.execute(
            "UPDATE admins SET permissions=? WHERE user_id=?",
            (json.dumps(perms), uid),
        )
        conn.commit()
        ok = cur.rowcount > 0
        conn.close()
        return ok


# ---------------------------------------------------------------------------
# Deposits
# ---------------------------------------------------------------------------

async def create_deposit(user_id: int, amount: float, method: str, tx_id: str) -> int:
    uid = int(user_id)
    amount = float(amount)
    if _use_firebase:
        dep_id = _counter("deposit")
        _ref(f"platform/deposits/{dep_id}").set({
            "id": dep_id,
            "user_id": uid,
            "amount": amount,
            "method": method,
            "tx_id": tx_id,
            "status": "pending",
            "created_at": _now(),
            "handled_by": None,
            "handled_at": None,
        })
        return dep_id
    with _lock:
        conn = _sqlite_conn()
        c = conn.cursor()
        c.execute(
            "INSERT INTO deposits (user_id, amount, method, tx_id, status, created_at) VALUES (?,?,?,?, 'pending', ?)",
            (uid, amount, method, tx_id, _now()),
        )
        dep_id = c.lastrowid
        conn.commit()
        conn.close()
        return dep_id


async def get_deposit(dep_id: int) -> Optional[dict]:
    dep_id = int(dep_id)
    if _use_firebase:
        data = _ref(f"platform/deposits/{dep_id}").get()
        if data:
            data["id"] = dep_id
        return data
    with _lock:
        conn = _sqlite_conn()
        row = conn.execute("SELECT * FROM deposits WHERE id=?", (dep_id,)).fetchone()
        conn.close()
        return dict(row) if row else None


async def get_pending_deposits() -> list:
    if _use_firebase:
        data = _as_dict(_ref("platform/deposits").get())
        out = []
        for k, v in data.items():
            if isinstance(v, dict) and (v.get("status") or "") == "pending":
                v = dict(v)
                v["id"] = int(v.get("id") or k)
                out.append(v)
        out.sort(key=lambda x: x.get("id") or 0)
        return out
    with _lock:
        conn = _sqlite_conn()
        rows = conn.execute(
            "SELECT * FROM deposits WHERE status='pending' ORDER BY id ASC"
        ).fetchall()
        conn.close()
        return [dict(r) for r in rows]


async def approve_deposit(dep_id: int, admin_id: int) -> bool:
    d = await get_deposit(dep_id)
    if not d or d.get("status") != "pending":
        return False
    await add_balance(int(d["user_id"]), float(d["amount"]))
    if _use_firebase:
        _ref(f"platform/deposits/{dep_id}").update({
            "status": "approved",
            "handled_by": int(admin_id),
            "handled_at": _now(),
        })
        return True
    with _lock:
        conn = _sqlite_conn()
        conn.execute(
            "UPDATE deposits SET status='approved', handled_by=?, handled_at=? WHERE id=?",
            (int(admin_id), _now(), int(dep_id)),
        )
        conn.commit()
        conn.close()
        return True


async def reject_deposit(dep_id: int, admin_id: int) -> bool:
    d = await get_deposit(dep_id)
    if not d or d.get("status") != "pending":
        return False
    if _use_firebase:
        _ref(f"platform/deposits/{dep_id}").update({
            "status": "rejected",
            "handled_by": int(admin_id),
            "handled_at": _now(),
        })
        return True
    with _lock:
        conn = _sqlite_conn()
        conn.execute(
            "UPDATE deposits SET status='rejected', handled_by=?, handled_at=? WHERE id=?",
            (int(admin_id), _now(), int(dep_id)),
        )
        conn.commit()
        conn.close()
        return True


# ---------------------------------------------------------------------------
# Plans
# ---------------------------------------------------------------------------

async def create_plan(name: str, price: float, duration_days: int, bot_limit: int) -> int:
    if _use_firebase:
        pid = _counter("plan")
        _ref(f"platform/plans/{pid}").set({
            "id": pid,
            "name": name,
            "price": float(price),
            "duration_days": int(duration_days),
            "bot_limit": int(bot_limit),
            "status": "available",
        })
        return pid
    with _lock:
        conn = _sqlite_conn()
        c = conn.cursor()
        c.execute(
            "INSERT INTO plans (name, price, duration_days, bot_limit, status) VALUES (?,?,?,?, 'available')",
            (name, float(price), int(duration_days), int(bot_limit)),
        )
        pid = c.lastrowid
        conn.commit()
        conn.close()
        return pid


async def get_plan(plan_id: int) -> Optional[dict]:
    plan_id = int(plan_id)
    if _use_firebase:
        data = _ref(f"platform/plans/{plan_id}").get()
        if data:
            data["id"] = plan_id
        return data
    with _lock:
        conn = _sqlite_conn()
        row = conn.execute("SELECT * FROM plans WHERE id=?", (plan_id,)).fetchone()
        conn.close()
        return dict(row) if row else None


async def get_all_plans(only_available: bool = True) -> list:
    if _use_firebase:
        data = _as_dict(_ref("platform/plans").get())
        out = []
        for k, v in data.items():
            if not isinstance(v, dict):
                continue
            v = dict(v)
            v["id"] = int(v.get("id") or k)
            if only_available and (v.get("status") or "") != "available":
                continue
            out.append(v)
        out.sort(key=lambda x: x.get("id") or 0)
        return out
    with _lock:
        conn = _sqlite_conn()
        if only_available:
            rows = conn.execute(
                "SELECT * FROM plans WHERE status='available' ORDER BY id"
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM plans ORDER BY id").fetchall()
        conn.close()
        return [dict(r) for r in rows]


async def update_plan(plan_id: int, **kwargs):
    plan_id = int(plan_id)
    allowed = {"name", "price", "duration_days", "bot_limit", "status"}
    data = {k: v for k, v in kwargs.items() if k in allowed}
    if not data:
        return
    if _use_firebase:
        _ref(f"platform/plans/{plan_id}").update(data)
        return
    with _lock:
        conn = _sqlite_conn()
        parts = [f"{k}=?" for k in data]
        vals = list(data.values()) + [plan_id]
        conn.execute(f"UPDATE plans SET {', '.join(parts)} WHERE id=?", vals)
        conn.commit()
        conn.close()


async def delete_plan(plan_id: int):
    plan_id = int(plan_id)
    if _use_firebase:
        _ref(f"platform/plans/{plan_id}").delete()
        return
    with _lock:
        conn = _sqlite_conn()
        conn.execute("DELETE FROM plans WHERE id=?", (plan_id,))
        conn.commit()
        conn.close()


async def activate_user_plan(user_id: int, plan_id: int) -> bool:
    plan = await get_plan(plan_id)
    if not plan or (plan.get("status") or "") != "available":
        return False
    price = float(plan.get("price") or 0)
    days = int(plan.get("duration_days") or 30)
    # unlimited hosting during plan (bot_limit stored as 0)
    limit = 0
    name = plan.get("name") or f"Plan #{plan_id}"
    now = datetime.now(timezone.utc)
    expires = (now + timedelta(days=days)).isoformat()

    # Write plan record FIRST, then deduct — avoid charging if write fails
    try:
        if _use_firebase:
            all_up = _as_dict(_ref("platform/user_plans").get())
            for k, v in all_up.items():
                if not isinstance(v, dict):
                    continue
                if int(v.get("user_id") or 0) == int(user_id) and v.get("active"):
                    try:
                        _ref(f"platform/user_plans/{k}").update({"active": False})
                    except Exception as e:
                        logger.warning(f"deactivate old plan {k}: {e}")
            up_id = _counter("user_plan")
            _ref(f"platform/user_plans/{up_id}").set({
                "id": up_id,
                "user_id": int(user_id),
                "plan_id": int(plan_id),
                "plan_name": name,
                "bot_limit": limit,
                "activated_at": now.isoformat(),
                "expires_at": expires,
                "active": True,
            })
        else:
            with _lock:
                conn = _sqlite_conn()
                conn.execute(
                    "UPDATE user_plans SET active=0 WHERE user_id=? AND active=1",
                    (int(user_id),),
                )
                conn.execute(
                    """INSERT INTO user_plans (user_id, plan_id, plan_name, bot_limit, activated_at, expires_at, active)
                       VALUES (?,?,?,?,?,?,1)""",
                    (int(user_id), int(plan_id), name, limit, now.isoformat(), expires),
                )
                conn.commit()
                conn.close()
    except Exception as e:
        logger.error(f"activate_user_plan write failed: {e}", exc_info=True)
        return False

    if price > 0:
        if not await deduct_balance(user_id, price):
            # rollback activation
            logger.error(f"deduct failed after plan write user={user_id}")
            try:
                if _use_firebase:
                    all_up = _as_dict(_ref("platform/user_plans").get())
                    for k, v in all_up.items():
                        if isinstance(v, dict) and int(v.get("user_id") or 0) == int(user_id) and v.get("active"):
                            _ref(f"platform/user_plans/{k}").update({"active": False})
            except Exception:
                pass
            return False
    return True


async def get_active_user_plan(user_id: int) -> Optional[dict]:
    uid = int(user_id)
    now = datetime.now(timezone.utc)
    if _use_firebase:
        data = _as_dict(_ref("platform/user_plans").get())
        best = None
        for k, v in data.items():
            if not isinstance(v, dict):
                continue
            if int(v.get("user_id") or 0) != uid or not v.get("active"):
                continue
            exp = v.get("expires_at") or ""
            try:
                exp_dt = datetime.fromisoformat(exp.replace("Z", "+00:00"))
                if exp_dt.tzinfo is None:
                    exp_dt = exp_dt.replace(tzinfo=timezone.utc)
                if exp_dt < now:
                    _ref(f"platform/user_plans/{k}").update({"active": False})
                    continue
            except Exception:
                pass
            best = dict(v)
            best["id"] = int(v.get("id") or k)
        return best
    with _lock:
        conn = _sqlite_conn()
        row = conn.execute(
            "SELECT * FROM user_plans WHERE user_id=? AND active=1 ORDER BY id DESC LIMIT 1",
            (uid,),
        ).fetchone()
        if not row:
            conn.close()
            return None
        d = dict(row)
        try:
            exp_dt = datetime.fromisoformat((d.get("expires_at") or "").replace("Z", "+00:00"))
            if exp_dt.tzinfo is None:
                exp_dt = exp_dt.replace(tzinfo=timezone.utc)
            if exp_dt < now:
                conn.execute("UPDATE user_plans SET active=0 WHERE id=?", (d["id"],))
                conn.commit()
                conn.close()
                return None
        except Exception:
            pass
        conn.close()
        return d


async def user_has_active_plan(user_id: int) -> bool:
    return (await get_active_user_plan(user_id)) is not None


async def get_user_bot_limit(user_id: int) -> int:
    """Unlimited while plan is active (0 means no plan / cannot add)."""
    plan = await get_active_user_plan(user_id)
    if not plan:
        return 0
    return 999999  # unlimited files during active plan period


async def count_user_bots(user_id: int) -> int:
    bots = await get_user_bots(user_id)
    return sum(1 for b in bots if (b.get("status") or "") not in ("rejected", "deleted"))


async def can_user_add_bot(user_id: int) -> tuple:
    """Active plan = unlimited uploads. No per-plan bot count limit."""
    plan = await get_active_user_plan(user_id)
    if not plan:
        return False, "Active plan নেই। 📦 Plans থেকে প্ল্যান কিনুন — plan থাকলে যত খুশি file add করতে পারবেন।"
    return True, "ok"


async def get_expired_active_plans() -> list:
    """Find active plans that are past expiry and mark inactive."""
    now = datetime.now(timezone.utc)
    expired = []
    if _use_firebase:
        data = _as_dict(_ref("platform/user_plans").get())
        for k, v in data.items():
            if not isinstance(v, dict) or not v.get("active"):
                continue
            try:
                exp_dt = datetime.fromisoformat((v.get("expires_at") or "").replace("Z", "+00:00"))
                if exp_dt.tzinfo is None:
                    exp_dt = exp_dt.replace(tzinfo=timezone.utc)
                if exp_dt < now:
                    _ref(f"platform/user_plans/{k}").update({"active": False})
                    v = dict(v)
                    v["id"] = int(v.get("id") or k)
                    expired.append(v)
            except Exception:
                continue
        return expired
    with _lock:
        conn = _sqlite_conn()
        rows = conn.execute("SELECT * FROM user_plans WHERE active=1").fetchall()
        for r in rows:
            d = dict(r)
            try:
                exp_dt = datetime.fromisoformat((d.get("expires_at") or "").replace("Z", "+00:00"))
                if exp_dt.tzinfo is None:
                    exp_dt = exp_dt.replace(tzinfo=timezone.utc)
                if exp_dt < now:
                    conn.execute("UPDATE user_plans SET active=0 WHERE id=?", (d["id"],))
                    expired.append(d)
            except Exception:
                continue
        conn.commit()
        conn.close()
        return expired


# ---------------------------------------------------------------------------
# Hosted bots (Python file hosting)
# ---------------------------------------------------------------------------

async def add_bot(user_id: int, bot_name: str, original_filename: str, file_path: str) -> int:
    uid = int(user_id)
    if _use_firebase:
        bid = _counter("bot")
        _ref(f"platform/bots/{bid}").set({
            "id": bid,
            "user_id": uid,
            "bot_name": bot_name,
            "original_filename": original_filename,
            "file_path": file_path,
            "status": "pending",
            "uploaded_at": _now(),
            "approved_at": None,
            "approved_by": None,
            "notes": None,
            "pid": None,
            "last_error": None,
        })
        return bid
    with _lock:
        conn = _sqlite_conn()
        c = conn.cursor()
        c.execute(
            """INSERT INTO bots (user_id, bot_name, original_filename, file_path, status, uploaded_at)
               VALUES (?,?,?,?, 'pending', ?)""",
            (uid, bot_name, original_filename, file_path, _now()),
        )
        bid = c.lastrowid
        conn.commit()
        conn.close()
        return bid


async def get_bot(bot_id: int) -> Optional[dict]:
    bot_id = int(bot_id)
    if _use_firebase:
        data = _ref(f"platform/bots/{bot_id}").get()
        if data:
            data["id"] = bot_id
        return data
    with _lock:
        conn = _sqlite_conn()
        row = conn.execute("SELECT * FROM bots WHERE id=?", (bot_id,)).fetchone()
        conn.close()
        return dict(row) if row else None


async def get_user_bots(user_id: int) -> list:
    uid = int(user_id)
    if _use_firebase:
        data = _as_dict(_ref("platform/bots").get())
        out = []
        for k, v in data.items():
            if isinstance(v, dict) and int(v.get("user_id") or 0) == uid:
                v = dict(v)
                v["id"] = int(v.get("id") or k)
                out.append(v)
        out.sort(key=lambda x: x.get("id") or 0, reverse=True)
        return out
    with _lock:
        conn = _sqlite_conn()
        rows = conn.execute(
            "SELECT * FROM bots WHERE user_id=? ORDER BY id DESC", (uid,)
        ).fetchall()
        conn.close()
        return [dict(r) for r in rows]


async def get_pending_bots() -> list:
    if _use_firebase:
        data = _as_dict(_ref("platform/bots").get())
        out = []
        for k, v in data.items():
            if isinstance(v, dict) and (v.get("status") or "") == "pending":
                v = dict(v)
                v["id"] = int(v.get("id") or k)
                out.append(v)
        out.sort(key=lambda x: x.get("id") or 0)
        return out
    with _lock:
        conn = _sqlite_conn()
        rows = conn.execute(
            "SELECT * FROM bots WHERE status='pending' ORDER BY id ASC"
        ).fetchall()
        conn.close()
        return [dict(r) for r in rows]


async def get_all_bots() -> list:
    if _use_firebase:
        data = _as_dict(_ref("platform/bots").get())
        out = []
        for k, v in data.items():
            if isinstance(v, dict):
                v = dict(v)
                v["id"] = int(v.get("id") or k)
                out.append(v)
        out.sort(key=lambda x: x.get("id") or 0, reverse=True)
        return out
    with _lock:
        conn = _sqlite_conn()
        rows = conn.execute("SELECT * FROM bots ORDER BY id DESC").fetchall()
        conn.close()
        return [dict(r) for r in rows]


async def update_bot_status(
    bot_id: int,
    status: str,
    approved_by: int = None,
    notes: str = None,
    pid: int = None,
    file_path: str = None,
    last_error: str = None,
):
    bot_id = int(bot_id)
    updates = {"status": status}
    if notes is not None:
        updates["notes"] = notes
    if pid is not None:
        updates["pid"] = pid
    if file_path is not None:
        updates["file_path"] = file_path
    if last_error is not None:
        updates["last_error"] = last_error
    if status in ("approved", "running"):
        updates["approved_at"] = _now()
        if approved_by is not None:
            updates["approved_by"] = int(approved_by)
    if _use_firebase:
        _ref(f"platform/bots/{bot_id}").update(updates)
        return
    with _lock:
        conn = _sqlite_conn()
        # build dynamic
        parts = []
        vals = []
        for k, v in updates.items():
            parts.append(f"{k}=?")
            vals.append(v)
        vals.append(bot_id)
        conn.execute(f"UPDATE bots SET {', '.join(parts)} WHERE id=?", vals)
        conn.commit()
        conn.close()


async def delete_bot_record(bot_id: int):
    bot_id = int(bot_id)
    if _use_firebase:
        _ref(f"platform/bots/{bot_id}").delete()
        return
    with _lock:
        conn = _sqlite_conn()
        conn.execute("DELETE FROM bots WHERE id=?", (bot_id,))
        conn.commit()
        conn.close()


# ---------------------------------------------------------------------------
# Support
# ---------------------------------------------------------------------------

async def is_support_enabled() -> bool:
    if _use_firebase:
        v = _ref("platform/settings/support_enabled").get()
        return True if v is None else bool(v)
    with _lock:
        conn = _sqlite_conn()
        row = conn.execute("SELECT value FROM settings WHERE key='support_enabled'").fetchone()
        conn.close()
        if not row:
            return True
        return row["value"] not in ("0", "false", "False")


async def set_support_enabled(enabled: bool):
    if _use_firebase:
        _ref("platform/settings/support_enabled").set(bool(enabled))
        return
    with _lock:
        conn = _sqlite_conn()
        conn.execute(
            "INSERT OR REPLACE INTO settings (key, value) VALUES ('support_enabled', ?)",
            ("1" if enabled else "0",),
        )
        conn.commit()
        conn.close()


async def create_support_ticket(user_id: int, username: str, first_name: str, message: str) -> int:
    if _use_firebase:
        tid = _counter("support")
        _ref(f"platform/support/{tid}").set({
            "id": tid,
            "user_id": int(user_id),
            "username": username or "",
            "first_name": first_name or "",
            "message": message,
            "status": "open",
            "admin_reply": None,
            "handled_by": None,
            "created_at": _now(),
            "handled_at": None,
        })
        return tid
    with _lock:
        conn = _sqlite_conn()
        c = conn.cursor()
        c.execute(
            """INSERT INTO support_tickets (user_id, username, first_name, message, status, created_at)
               VALUES (?,?,?,?, 'open', ?)""",
            (int(user_id), username or "", first_name or "", message, _now()),
        )
        tid = c.lastrowid
        conn.commit()
        conn.close()
        return tid


async def get_support_tickets(status: str = "open", limit: int = 40) -> list:
    if _use_firebase:
        data = _as_dict(_ref("platform/support").get())
        out = []
        for k, v in data.items():
            if isinstance(v, dict) and (not status or v.get("status") == status):
                v = dict(v)
                v["id"] = int(v.get("id") or k)
                out.append(v)
        out.sort(key=lambda x: x.get("id") or 0, reverse=True)
        return out[:limit]
    with _lock:
        conn = _sqlite_conn()
        if status:
            rows = conn.execute(
                "SELECT * FROM support_tickets WHERE status=? ORDER BY id DESC LIMIT ?",
                (status, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM support_tickets ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        conn.close()
        return [dict(r) for r in rows]


async def get_support_ticket(tid: int) -> Optional[dict]:
    tid = int(tid)
    if _use_firebase:
        data = _ref(f"platform/support/{tid}").get()
        if data:
            data["id"] = tid
        return data
    with _lock:
        conn = _sqlite_conn()
        row = conn.execute("SELECT * FROM support_tickets WHERE id=?", (tid,)).fetchone()
        conn.close()
        return dict(row) if row else None


async def reply_support_ticket(tid: int, admin_id: int, reply: str) -> bool:
    t = await get_support_ticket(tid)
    if not t or t.get("status") != "open":
        return False
    if _use_firebase:
        _ref(f"platform/support/{tid}").update({
            "status": "replied",
            "admin_reply": reply,
            "handled_by": int(admin_id),
            "handled_at": _now(),
        })
        return True
    with _lock:
        conn = _sqlite_conn()
        conn.execute(
            """UPDATE support_tickets SET status='replied', admin_reply=?, handled_by=?, handled_at=?
               WHERE id=?""",
            (reply, int(admin_id), _now(), int(tid)),
        )
        conn.commit()
        conn.close()
        return True


async def reject_support_ticket(tid: int, admin_id: int) -> bool:
    t = await get_support_ticket(tid)
    if not t or t.get("status") != "open":
        return False
    if _use_firebase:
        _ref(f"platform/support/{tid}").update({
            "status": "rejected",
            "handled_by": int(admin_id),
            "handled_at": _now(),
        })
        return True
    with _lock:
        conn = _sqlite_conn()
        conn.execute(
            "UPDATE support_tickets SET status='rejected', handled_by=?, handled_at=? WHERE id=?",
            (int(admin_id), _now(), int(tid)),
        )
        conn.commit()
        conn.close()
        return True


# ---------------------------------------------------------------------------
# Payment methods (admin-managed — show on Deposit screen)
# ---------------------------------------------------------------------------

async def add_payment_method(name: str, number: str) -> int:
    name = (name or "").strip()[:64]
    number = (number or "").strip()[:128]
    if _use_firebase:
        pid = _counter("payment")
        _ref(f"platform/payment_methods/{pid}").set({
            "id": pid,
            "name": name,
            "number": number,
            "enabled": True,
            "created_at": _now(),
        })
        return pid
    with _lock:
        conn = _sqlite_conn()
        c = conn.cursor()
        c.execute(
            "INSERT INTO payment_methods (name, number, enabled, created_at) VALUES (?,?,1,?)",
            (name, number, _now()),
        )
        pid = c.lastrowid
        conn.commit()
        conn.close()
        return pid


async def get_payment_methods(only_enabled: bool = True) -> list:
    if _use_firebase:
        data = _as_dict(_ref("platform/payment_methods").get())
        out = []
        for k, v in data.items():
            if not isinstance(v, dict):
                continue
            v = dict(v)
            v["id"] = int(v.get("id") or k)
            if only_enabled and not v.get("enabled", True):
                continue
            out.append(v)
        out.sort(key=lambda x: x.get("id") or 0)
        return out
    with _lock:
        conn = _sqlite_conn()
        if only_enabled:
            rows = conn.execute(
                "SELECT * FROM payment_methods WHERE enabled=1 ORDER BY id"
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM payment_methods ORDER BY id").fetchall()
        conn.close()
        return [dict(r) for r in rows]


async def get_payment_method(pid: int) -> Optional[dict]:
    pid = int(pid)
    if _use_firebase:
        data = _ref(f"platform/payment_methods/{pid}").get()
        if data:
            data["id"] = pid
        return data
    with _lock:
        conn = _sqlite_conn()
        row = conn.execute("SELECT * FROM payment_methods WHERE id=?", (pid,)).fetchone()
        conn.close()
        return dict(row) if row else None


async def update_payment_method(pid: int, **kwargs):
    pid = int(pid)
    allowed = {"name", "number", "enabled"}
    data = {k: v for k, v in kwargs.items() if k in allowed}
    if not data:
        return
    if _use_firebase:
        _ref(f"platform/payment_methods/{pid}").update(data)
        return
    with _lock:
        conn = _sqlite_conn()
        parts, vals = [], []
        for k, v in data.items():
            parts.append(f"{k}=?")
            if k == "enabled":
                vals.append(1 if v else 0)
            else:
                vals.append(v)
        vals.append(pid)
        conn.execute(f"UPDATE payment_methods SET {', '.join(parts)} WHERE id=?", vals)
        conn.commit()
        conn.close()


async def delete_payment_method(pid: int):
    pid = int(pid)
    if _use_firebase:
        _ref(f"platform/payment_methods/{pid}").delete()
        return
    with _lock:
        conn = _sqlite_conn()
        conn.execute("DELETE FROM payment_methods WHERE id=?", (pid,))
        conn.commit()
        conn.close()


# ---------------------------------------------------------------------------
# Stats / logs
# ---------------------------------------------------------------------------

async def get_stats() -> dict:
    users = await get_all_users()
    bots = await get_all_bots()
    pending_dep = await get_pending_deposits()
    pending_bots = [b for b in bots if b.get("status") == "pending"]
    running = [b for b in bots if b.get("status") == "running"]
    approved = [b for b in bots if b.get("status") in ("approved", "running", "stopped")]
    return {
        "users": len(users),
        "bots": len(bots),
        "pending_bots": len(pending_bots),
        "approved_bots": len(approved),
        "running": len(running),
        "pending_deposits": len(pending_dep),
    }


async def log_action(admin_id: int, action: str, details: str = ""):
    if _use_firebase:
        try:
            _ref("platform/logs").push({
                "admin_id": int(admin_id),
                "action": action,
                "details": details,
                "created_at": _now(),
            })
        except Exception:
            pass
        return
    with _lock:
        conn = _sqlite_conn()
        conn.execute(
            "INSERT INTO logs (admin_id, action, details, created_at) VALUES (?,?,?,?)",
            (int(admin_id), action, details, _now()),
        )
        conn.commit()
        conn.close()


async def get_platform_snapshot() -> dict:
    if _use_firebase:
        return fb_get_raw("platform") or {}
    return {
        "users": {str(u["user_id"]): u for u in await get_all_users()},
        "bots": {str(b["id"]): b for b in await get_all_bots()},
        "plans": {str(p["id"]): p for p in await get_all_plans(only_available=False)},
        "note": "SQLite mode snapshot",
    }
