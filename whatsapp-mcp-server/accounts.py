"""Each linked device has a private working directory and loopback bridge."""
import atexit
import os
import re
import secrets
import subprocess
import select
import threading
import time
from contextvars import ContextVar
from functools import wraps
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent / "whatsapp-bridge"
BINARY = ROOT / ("bridge.exe" if os.name == "nt" else "bridge")
ACCOUNT = re.compile(r"[a-z0-9][a-z0-9_-]{0,47}")
active = ContextVar("active")
bridges = {}
lock = threading.Lock()


def directory(account):
    if not ACCOUNT.fullmatch(account):
        raise ValueError("Use 1–48 lowercase letters, digits, underscores or hyphens, starting with a letter or digit.")
    return ROOT if account == "default" else ROOT / "accounts" / account


class Bridge:
    def __init__(self, account):
        self.store = directory(account) / "store"
        self.store.mkdir(mode=0o700, parents=True, exist_ok=True)
        token = secrets.token_urlsafe(32)
        self.process = subprocess.Popen(
            [BINARY], cwd=self.store.parent, stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, text=True, env=dict(os.environ, WA_BRIDGE_TOKEN=token),
        )
        if os.name == "posix" and not select.select([self.process.stdout], [], [], 10)[0]:
            self.close()
            raise RuntimeError("Bridge startup timed out. Check MCP stderr.")
        port = self.process.stdout.readline().strip()
        if not port.isdigit():
            self.close()
            raise RuntimeError("Bridge startup failed. Check MCP stderr.")
        self.api = httpx.Client(
            base_url=f"http://127.0.0.1:{int(port)}/api/",
            headers={"Authorization": f"Bearer {token}"}, trust_env=False, timeout=90,
        )

    def close(self):
        self.process.stdin.close()
        try:
            self.process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()
        self.process.stdout.close()
        if hasattr(self, "api"):
            self.api.close()

    def status(self):
        if self.process.poll() is not None:
            return {"status": "stopped"}
        try:
            return self.api.get("status", timeout=3).raise_for_status().json()
        except httpx.TransportError:
            if self.process.poll() is None:
                raise
            return {"status": "stopped"}


def connect(account, *, login=False):
    path = directory(account)
    with lock:
        bridge = bridges.get(account)
        if bridge is None or bridge.process.poll() is not None:
            if not login and not (path / "store/whatsapp.db").exists():
                raise ValueError(f"Call whatsapp_login(account='{account}') first.")
            if bridge:
                bridge.close()
            bridge = bridges[account] = Bridge(account)
    deadline = time.monotonic() + 15
    while True:
        state = bridge.status()
        if state["status"] not in ("connecting", "paired") or time.monotonic() >= deadline:
            return bridge, state
        time.sleep(0.25)


def accounts():
    with lock:
        names = set(bridges)
    if (ROOT / "store/whatsapp.db").exists():
        names.add("default")
    for path in (ROOT / "accounts").glob("*/store/whatsapp.db"):
        names.add(path.parents[1].name)
    return [{"account": name, "status": bridges[name].status()["status"]
             if name in bridges else "inactive"} for name in sorted(names)]


def scoped(func):
    @wraps(func)
    def run(*args, account="default", **kwargs):
        bridge, state = connect(account)
        if state["status"] != "connected":
            raise ValueError(f"{account}: {state['status']}. Call whatsapp_login for this account.")
        token = active.set(bridge)
        try:
            return func(*args, **kwargs)
        finally:
            active.reset(token)
    return run


@atexit.register
def shutdown():
    for bridge in bridges.values():
        bridge.close()
