#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Persistent token/key-value state store, optionally encrypted.

ذخیره‌ی دائمی توکن‌ها به‌صورت اختیاری رمزنگاری‌شده. روی Railway یه volume
روی /data می‌چسبونه تا بعد از ری‌استارت از بین نرفتن؛ اگه volume نباشه،
فایل همچنان در محل ست‌شده می‌ماند (شاید موقتی).

استفاده:
    store = TokenStore(path=os.environ.get("STATE_FILE", "/data/tokens.json"),
                       secret=os.environ.get("STATE_SECRET", ""))
    store.set(uid, {"token": "..."})
    data = store.get(uid)          # None اگر نبود
    store.delete(uid)
    store.all()                     # تیکه‌ی کامل

امنیت:
    - اگر STATE_SECRET (کلید Fernet) ست شود، توکن‌ها قبل از ذخیره رمزنگاری می‌شوند.
    - اگر ست نشود، به‌صورت plaintext با یک لاگ هشدار ذخیره می‌شوند
      (برای محیط‌های تست؛ برای تولید حتماً STATE_SECRET بذار).
"""

import json
import logging
import os
import threading

logger = logging.getLogger(__name__)

try:
    from cryptography.fernet import Fernet
    _HAS_FERNET = True
except Exception:  # pragma: no cover
    _HAS_FERNET = False


class TokenStore:
    def __init__(self, path="/data/tokens.json", secret=""):
        self.path = os.path.expanduser(path)
        self._lock = threading.Lock()
        self._data = {}
        self._cipher = None

        secret = (secret or "").strip()
        if secret and _HAS_FERNET:
            try:
                self._cipher = Fernet(secret.encode())
            except Exception:
                self._cipher = None
                logger.warning("STATE_SECRET نامعتبر بود — رمزنگاری غیرفعال است.")
        elif not secret:
            logger.warning("STATE_SECRET تنظیم نشده — توکن‌ها plaintext ذخیره می‌شوند. "
                           "برای تولید STATE_SECRET را ست کن.")
        self._load()

    # ── رمزنگاری ────────────────────────────────────────
    def _enc(self, value):
        if self._cipher and isinstance(value, str):
            try:
                return "__fernet__:" + self._cipher.encrypt(value.encode()).decode()
            except Exception:
                return value
        return value

    def _dec(self, value):
        if isinstance(value, str) and value.startswith("__fernet__:"):
            if not self._cipher:
                return value[len("__fernet__:"):]
            try:
                return self._cipher.decrypt(value[len("__fernet__:"):].encode()).decode()
            except Exception:
                return value
        return value

    # ── اتصال به فایل ───────────────────────────────────
    def _load(self):
        try:
            if os.path.exists(self.path):
                with open(self.path, "r", encoding="utf-8") as f:
                    raw = json.load(f)
                # نگاشت uid -> {"token": enc_or_plain, ...}
                self._data = raw if isinstance(raw, dict) else {}
        except Exception as e:
            logger.warning("خواندن state ناموفق: %s", e)
            self._data = {}

    def _save(self):
        tmp = self.path + ".tmp"
        try:
            os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self._data, f, ensure_ascii=False, indent=2)
            os.replace(tmp, self.path)
        except Exception as e:
            logger.warning("ذخیره state ناموفق: %s", e)

    # ── API عمومی ───────────────────────────────────────
    def get(self, uid):
        with self._lock:
            entry = self._data.get(str(uid))
            if not entry:
                return None
            entry = dict(entry)
            if "token" in entry:
                entry["token"] = self._dec(entry["token"])
            return entry

    def set(self, uid, entry):
        with self._lock:
            e = dict(entry)
            if "token" in e:
                e["token"] = self._enc(e["token"])
            self._data[str(uid)] = e
            self._save()

    def delete(self, uid):
        with self._lock:
            removed = self._data.pop(str(uid), None)
            if removed is not None:
                self._save()
                return True
            return False

    def has(self, uid):
        with self._lock:
            return str(uid) in self._data

    def all(self):
        with self._lock:
            return {k: dict(v) for k, v in self._data.items()}


def make_secret():
    """ساخت یک کلید Fernet جدید (برای STATE_SECRET)."""
    if _HAS_FERNET:
        return Fernet.generate_key().decode()
    return ""