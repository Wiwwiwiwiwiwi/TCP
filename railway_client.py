#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Railway TCP Proxy Client (reusable engine)
==========================================
کلاینت GraphQL دایرش برای Railway برای مدیریت TCP Proxy ها.

منطق چرخش از ریپوی railway-tcp-proxy-rotator استخراج شده، ولی بدون وابستگی
به Telegram — جدا و testable. ربات تلگرامی هم از همین ماژول استفاده می‌کند.

شباهت رابط با rotate.py ولی با API کمی تمیزتر:
    - RailClient(token, env_id, port, timeout) → یک وهله
    - .list_proxies(service_id)
    - .create_proxy(service_id)
    - .delete_proxy(proxy_id)
    - .rotate(service_id, targets, max_tries, cooldown, on_progress, cancel_check)
        → (domain, port) یا None
    - .test_domain(domain, port)
"""

import json
import os
import socket
import time
import urllib.request

RAILWAY_URL = "https://backboard.railway.com/graphql/v2"

# دامنه‌های train-station (هستند ولی فقط برای نمایش؛ هدف واقعی از env/کاربر می‌آید)
KNOWN_DOMAINS_EXAMPLE = (
    "monorail,nozomi,turntable,trolley,reseau,autorack,metro,hopper,"
    "kodama,interchange,switchyard,junction"
)

# دامنه‌های تأیید (GOOD) — همان لیست ۱۲تایی پیشنهادی
DEFAULT_GOOD_DOMAINS = (
    "monorail,nozomi,turntable,trolley,reseau,autorack,metro,hopper,"
    "kodama,interchange,switchyard,junction"
)


def normalize_domains(raw: str) -> set:
    """تبدیل رشته‌ی کاما-جدا به مجموعه دامنه‌های کامل .proxy.rlwy.net."""
    out = set()
    for d in (raw or "").split(","):
        d = d.strip().rstrip(".")
        if not d:
            continue
        if not d.endswith(".proxy.rlwy.net"):
            d = d + ".proxy.rlwy.net"
        out.add(d)
    return out


class RailClient:
    """کلاینت GraphQL برای TCP Proxy های Railway."""

    def __init__(self, token, env_id, port=443, timeout=30):
        self.token = token
        self.env_id = env_id
        self.port = int(port)
        self.timeout = timeout

    def gql(self, query, variables=None):
        body = json.dumps({"query": query, "variables": variables or {}}).encode()
        req = urllib.request.Request(RAILWAY_URL, data=body, headers={
            "Authorization": "Bearer " + self.token,
            "Content-Type": "application/json",
            "User-Agent": "railway-cli/5.30.4",
            "Accept": "*/*",
        })
        with urllib.request.urlopen(req, timeout=self.timeout) as r:
            return json.loads(r.read().decode())

    def _check(self, r):
        if "data" not in r:
            raise RuntimeError("Railway API error: " + json.dumps(r)[:300])
        return r["data"]

    # ── عملیات پایه ────────────────────────────────────
    def list_proxies(self, service_id, env_id=None):
        q = ('query($e: String!, $s: String!) { tcpProxies(environmentId: $e, serviceId: $s) '
             '{ id domain proxyPort applicationPort syncStatus } }')
        e = env_id or self.env_id
        data = self._check(self.gql(q, {"e": e, "s": service_id}))
        return (data or {}).get("tcpProxies", [])

    def create_proxy(self, service_id, env_id=None):
        r = self.gql(
            'mutation($input: TCPProxyCreateInput!) { tcpProxyCreate(input: $input) '
            '{ id domain proxyPort applicationPort syncStatus } }',
            {"input": {"applicationPort": self.port,
                       "environmentId": env_id or self.env_id, "serviceId": service_id}})
        data = self._check(r)
        return (data or {}).get("tcpProxyCreate") or {}

    def delete_proxy(self, proxy_id):
        data = self._check(self.gql(
            'mutation($id: String!) { tcpProxyDelete(id: $id) }', {"id": proxy_id}))
        return bool(data and data.get("tcpProxyDelete"))

    # ── کشف منابع (Discovery) ──────────────────────────
    def list_workspaces(self):
        """لیست workspace های قابل دسترسی با این توکن."""
        data = self._check(self.gql("{ me { workspaces { id name } } }"))
        return (data or {}).get("me", {}).get("workspaces") or []

    def list_projects(self, workspace_id):
        """لیست پروژه‌های یک workspace."""
        data = self._check(self.gql(
            'query($wid: String!){ projects(workspaceId: $wid) '
            '{ edges { node { id name } } } }', {"wid": workspace_id}))
        edges = (data or {}).get("projects", {}).get("edges") or []
        return [e["node"] for e in edges]

    def list_environments(self, project_id):
        """لیست environment های یک پروژه (اولویت با production)."""
        data = self._check(self.gql(
            'query($pid: String!){ environments(projectId: $pid) '
            '{ edges { node { id name } } } }', {"pid": project_id}))
        edges = (data or {}).get("environments", {}).get("edges") or []
        return [e["node"] for e in edges]

    def find_env_id(self, project_id):
        """Environment production (یا اولین موجود) یک پروژه."""
        envs = self.list_environments(project_id)
        for e in envs:
            if (e.get("name") or "").lower() == "production":
                return e.get("id")
        return envs[0].get("id") if envs else None

    def list_services(self, project_id):
        """لیست سرویس‌های یک پروژه."""
        data = self._check(self.gql(
            'query($id: String!){ project(id: $id) '
            '{ services { edges { node { id name } } } } }', {"id": project_id}))
        edges = (data or {}).get("project", {}).get("services", {}).get("edges") or []
        return [e["node"] for e in edges]

    # ── ابزارها ────────────────────────────────────────
    def ensure_no_live_proxies(self, service_id, timeout=150):
        deadline = time.time() + timeout
        while time.time() < deadline:
            proxies = self.list_proxies(service_id)
            live = [p for p in proxies if p.get("syncStatus") not in ("DELETED", "DELETING")]
            if not live:
                return True
            time.sleep(4)
        return False

    def wait_proxy_active(self, service_id, timeout=240):
        deadline = time.time() + timeout
        last = None
        while time.time() < deadline:
            proxies = self.list_proxies(service_id)
            live = [p for p in proxies if p.get("syncStatus") == "ACTIVE"]
            if len(live) == 1:
                return live[0]
            if live:
                last = live[0]
            time.sleep(5)
        return last

    def test_domain(self, domain, port, timeout=5):
        try:
            s = socket.create_connection((domain, port), timeout=timeout)
            s.close()
            return True
        except Exception:
            return False

    # ── چرخش ───────────────────────────────────────────
    def rotate(self, service_id, targets, max_tries=60, cooldown=8,
               on_progress=None, cancel_check=None):
        """چرخش TCP Proxy تا رسیدن به دامنه‌ی هدف (یا اولین دامنه‌ی OK اگه targets خالی بود).

        Returns:
            (domain, port) در صورت موفقیت، وگرنه None.
        on_progress(str)      — callback برای خطا/خروجی زنده
        cancel_check()       — callable؛ اگر True برگرداند، متوقف می‌شود
        """
        targets = targets or set()
        seen = set()

        def log(msg):
            if on_progress:
                on_progress(msg)

        for attempt in range(1, max_tries + 1):
            if cancel_check and cancel_check():
                log("CANCELLED:  توسط کاربر متوقف شد")
                return None
            # ۱) حذف proxy های غیرهدف
            proxies = self.list_proxies(service_id)
            for p in proxies:
                if (p.get("domain") not in targets
                        and p.get("syncStatus") not in ("DELETED", "DELETING")):
                    log(f"  [{attempt}] حذف {p['id'][:8]} ({p.get('domain')}:{p.get('proxyPort')})")
                    try:
                        self.delete_proxy(p["id"])
                    except Exception as e:
                        log(f"  [{attempt}] حذف ناموفق: {e}")
            if proxies and not self.ensure_no_live_proxies(service_id):
                log(f"  [{attempt}] هشدار: هنوز proxy بعد از delete مانده")
                time.sleep(10)
            time.sleep(max(cooldown - 2, 3))

            # ۲) ساخت جدید
            created = self.create_proxy(service_id)
            if not created:
                log(f"  [{attempt}] ساخت ناموفق، تکرار...")
                time.sleep(cooldown)
                continue
            domain = (created.get("domain") or "?").rstrip(".")
            seen.add(domain)
            log(f"  [{attempt}] ساخت -> {domain}:{created.get('proxyPort')}")

            # ۳) منتظر ACTIVE
            proxy = self.wait_proxy_active(service_id, timeout=240)
            if proxy:
                final_domain = (proxy.get("domain") or "").rstrip(".")
                if final_domain and final_domain != domain:
                    seen.add(final_domain)
                    domain = final_domain
                    log(f"  [{attempt}] -> نهایی {domain}:{proxy.get('proxyPort')}")

            proxy_port = (proxy or created).get("proxyPort") or self.port
            hit = False
            if targets:
                if domain in targets:
                    hit = True
            else:
                ok = self.test_domain(domain, proxy_port)
                log(f"  [{attempt}] تست اتصال {domain}:{proxy_port} -> {'OK ✓' if ok else 'FAIL ✗'}")
                if ok:
                    hit = True

            if hit:
                log(f"*** HIT: {service_id} -> {domain}:{proxy_port} ***")
                return (domain, proxy_port)

            time.sleep(cooldown)

        log(f"✗ {service_id}: بعد از {max_tries} تلاش به هدف نرسید. دیده‌شدگان: {sorted(seen)[:10]}")
        return None