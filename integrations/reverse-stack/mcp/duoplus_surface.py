"""DuoPlus cloud phones for Surface: inventory, lifecycle, AI Gateway and sync.

The OpenAPI surface is an unofficial subset observed live on 2026-12-30. Reads
are list/status; batch power requests are asynchronous and reconciled from
later observations, never from the request acknowledgement alone. Raw provider
fields are preserved on Phone.raw while Phone.summary() stays Surface-safe.
"""

from __future__ import annotations

import base64
import http.client
import json
import os
import re
import secrets
import shlex
import time
from dataclasses import asdict, dataclass, field
from uuid import uuid4

HOST = "openapi.duoplus.net"
BASE = "/api/v1/cloudPhone/"
# Only these documented services live outside the cloud phone namespace.
RESOURCE_ENDPOINTS = {
    "proxies": "/api/v1/proxy/list",
    "numbers": "/api/v1/cloudNumber/numberList",
    "drive": "/api/v1/cloudDisk/list",
    "pushFiles": "/api/v1/cloudDisk/pushFiles",
    "signedUrl": "/api/v1/cloudDisk/signedUrl",
    "orders": "/api/v1/team/order",
}
GATEWAY = "agent-gateway.duoplus.net"
STATES = {
    0: "unconfigured",
    1: "on",
    2: "off",
    3: "expired",
    4: "renewal_due",
    10: "starting",
    11: "configuring",
    12: "configuration_failed",
}
TASKS = {
    0: "pending",
    1: "running",
    2: "paused",
    3: "finished",
    4: "failed",
    5: "cancelled",
}
LIMITS = {"powerOn": 100, "powerOff": 20, "restart": 20}


class ContractError(ValueError):
    pass


def unpack(response):
    if not isinstance(response, dict) or type(response.get("code")) is not int:
        raise ContractError("Expected an OpenAPI envelope with an integer code")
    if response["code"] != 200:
        raise ContractError(f"OpenAPI code {response['code']}")
    if not isinstance(response.get("data"), dict):
        raise ContractError("Missing response data")
    return response["data"]


def rows(response):
    result = unpack(response).get("list")
    if not isinstance(result, list) or not all(isinstance(row, dict) for row in result):
        raise ContractError("Expected data.list of objects")
    return result


def identifier(value):
    if not isinstance(value, str) or not value.strip():
        raise ContractError("Missing string identifier")
    return value


def ids(values):
    if not isinstance(values, list):
        raise ContractError("Expected identifier array")
    result = [identifier(value) for value in values]
    if len(set(result)) != len(result):
        raise ContractError("Duplicate identifiers")
    return result


def status(row):
    code = row.get("status")
    if type(code) is not int:
        raise ContractError("Missing integer status")
    return code


@dataclass(frozen=True)
class Phone:
    id: str
    name: str
    status: int
    os: str = ""
    groups: tuple[str, ...] = ()
    http_enabled: bool = False
    raw: dict = field(default_factory=dict, compare=False, hash=False)

    @classmethod
    def parse(cls, row, previous=None):
        key = identifier(row.get("id"))
        if previous is not None and previous.id != key:
            raise ContractError("Different phone IDs")
        raw = dict(previous.raw) if previous else {}
        raw.update(row)
        groups = previous.groups if previous else ()
        if "group" in row:
            group = row["group"]
            if not isinstance(group, list) or not all(
                isinstance(g, dict) for g in group
            ):
                raise ContractError("Expected group array")
            groups = tuple(identifier(g.get("id")) for g in group)
        name = row.get("name", previous.name if previous else key)
        os_name = row.get("os", previous.os if previous else "")
        if not isinstance(name, str) or not isinstance(os_name, str):
            raise ContractError("Invalid phone metadata")
        if "http_status" in row:
            enabled = str(row["http_status"]) == "1"
        else:
            enabled = previous.http_enabled if previous else False
        return cls(key, name, status(row), os_name, groups, enabled, raw)

    def summary(self):
        # Surface Phone.summary() assumes a connected transport. Inventory has none.
        return {
            "id": "duoplus-" + self.id,
            "name": self.name,
            "platform": "android",
            "android": self.os,
            "provider": "duoplus",
            "provider_id": self.id,
            "provider_status": self.status,
            "power": STATES.get(self.status, "unknown"),
            "answering": False,
            "group_ids": list(self.groups),
            "http_enabled": self.http_enabled,
        }


def snapshot(phones, problem=""):
    return {"devices": [p.summary() for p in phones], "problem": problem}


def ingest(phones, response):
    updated = {}
    for row in rows(response):
        key = identifier(row.get("id"))
        if key in updated:
            raise ContractError("Duplicate phone in response")
        updated[key] = Phone.parse(row, phones.get(key))
    phones.update(updated)
    return updated


def batch_result(operation, requested, response):
    """Reconcile an acknowledged batch without sending any command."""
    requested = ids(requested)
    if operation not in LIMITS or not 1 <= len(requested) <= LIMITS[operation]:
        raise ContractError("Invalid operation or batch size")
    data = unpack(response)
    accepted, failed = set(ids(data.get("success"))), set(ids(data.get("fail")))
    if accepted & failed or (accepted | failed) - set(requested):
        raise ContractError("Contradictory or unexpected batch identifiers")
    return {
        i: "accepted" if i in accepted else "failed" if i in failed else "unreported"
        for i in requested
    }


@dataclass
class Pending:
    operation: str
    result: str = "pending"
    saw_start: bool = False

    def observe(self, code):
        if self.result != "pending":
            return
        if code in (3, 4, 12):
            self.result = "blocked"
        elif self.operation == "restart":
            # An old 'on' sample alone cannot prove the phone restarted.
            if code in (2, 10):
                self.saw_start = True
            elif code == 1 and self.saw_start:
                self.result = "cycle_observed"
        elif (self.operation, code) in (("powerOn", 1), ("powerOff", 2)):
            self.result = "target_observed"

class Inventory:
    """One sequential client per API key. No automatic redirects or retries."""

    def __init__(self, key, timeout=15):
        if not key:
            raise ContractError("Set DUOPLUS_API_KEY locally to read inventory")
        self.key = key
        self.timeout = timeout
        self.next_call = {}

    def _request(self, route, body):
        delay = self.next_call.get(route, 0) - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        conn = http.client.HTTPSConnection(HOST, timeout=self.timeout)
        try:
            conn.request(
                "POST",
                RESOURCE_ENDPOINTS.get(route, BASE + route),
                json.dumps(body),
                {
                    "Content-Type": "application/json",
                    "Lang": "en",
                    "DuoPlus-API-Key": self.key,
                },
            )
            res = conn.getresponse()
            if not 200 <= res.status < 300:
                raise ContractError(f"HTTP {res.status}")
            return json.loads(res.read())
        finally:
            conn.close()
            self.next_call[route] = time.monotonic() + 1

    def _read(self, route, body):
        if route not in ("list", "status"):
            raise ContractError("Only inventory reads are available")
        return self._request(route, body)

    def call(self, route, body):
        """Send one documented operation and return its envelope data."""
        return unpack(self._request(route, body))

    def list_phones(self):
        phones, page = {}, 1
        while True:
            response = self._read("list", {"page": page, "pagesize": 100})
            data = unpack(response)
            pages = data.get("total_page")
            if type(pages) is not int or pages < 0 or data.get("page") != page:
                raise ContractError("Unexpected inventory pagination")
            before = len(phones)
            added = ingest(phones, response)
            if len(phones) - before != len(added) or (page < pages and not added):
                raise ContractError("Inconsistent inventory pages")
            if page >= pages:
                return phones
            page += 1

    def refresh(self, phones, requested):
        wanted = ids(requested)
        if not wanted or not set(wanted).issubset(phones):
            raise ContractError("Select phones from current inventory")
        response = self._read("status", {"image_ids": wanted})
        fresh = phones.copy()
        if set(ingest(fresh, response)) != set(wanted):
            raise ContractError("Incomplete or unexpected status response")
        phones.update(fresh)


def _image_format(raw):
    if raw.startswith(b"\x89PNG\r\n\x1a\n") and b"IEND" in raw[-16:]:
        return "PNG"
    if raw.startswith(b"\xff\xd8\xff") and raw.endswith(b"\xff\xd9"):
        return "JPEG"
    if (
        raw[:4] == b"RIFF"
        and raw[8:12] == b"WEBP"
        and int.from_bytes(raw[4:8], "little") + 8 == len(raw)
    ):
        return "WebP"
    raise ContractError("Unrecognized or incomplete screenshot")


class Gateway:
    """AI-controlled phone HTTP gateway. Coordinates are 0-1000, not 0-1."""

    def __init__(self, key, region, address):
        if not all(isinstance(v, str) and v.strip() for v in (key, region, address)):
            raise ContractError("Missing gateway credentials or address")
        self.key, self.region, self.address = key, region, address

    def _send(self, command):
        timeout = 310 if command["operation"] == "submit" else 15
        connection = http.client.HTTPSConnection(GATEWAY, timeout=timeout)
        try:
            connection.request(
                "POST",
                "/agent-command",
                json.dumps(command),
                {
                    "Authorization": "Bearer " + self.key,
                    "Region": self.region,
                    "CloudIP": self.address,
                    "Content-Type": "application/json",
                },
            )
            response = connection.getresponse()
            if response.status == 503 and command["operation"] == "ready":
                return {"ready": False}
            if not 200 <= response.status < 300:
                raise ContractError(f"Gateway HTTP {response.status}")
            payload = json.loads(response.read())
            if not isinstance(payload, dict):
                raise ContractError("Gateway returned an unexpected response")
            return payload
        finally:
            connection.close()

    def health(self):
        result = self._send({"operation": "health"})
        if (
            result.get("success") is False
            or result.get("healthy") is False
            or result.get("error")
        ):
            raise ContractError("Gateway health check failed")
        return result

    def ready(self, attempts=6, wait=2):
        for attempt in range(attempts):
            result = self._send({"operation": "ready"})
            if result.get("ready") is True or result.get("executor") == "ready":
                return True
            if attempt + 1 < attempts:
                time.sleep(wait)
        raise ContractError("Device executor has not become ready")

    def submit(self, action, **payload):
        task = str(uuid4())
        outer = self._send(
            {
                "operation": "submit",
                "command_id": str(uuid4()),
                "task_id": task,
                "action": action,
                "payload": {
                    "task_type": "ai",
                    "task_id": task,
                    "action": action,
                    "lang": "en",
                    **payload,
                },
            }
        )
        if outer.get("state") != "SUCCEEDED" or outer.get("success") is False:
            raise ContractError("UI request was not confirmed")
        result = outer.get("result_json")
        if isinstance(result, str):
            result = json.loads(result)
        if not isinstance(result, dict) or result.get("success") is not True:
            raise ContractError("Device did not confirm UI action")
        return result

    def ui_state(self):
        result = self.submit("get_ui_state")
        data = result.get("screenshot")
        if not isinstance(data, str) or not data:
            raise ContractError("No screenshot returned")
        raw = base64.b64decode(data.split(",", 1)[-1], validate=True)
        state = dict(result)
        state["screen_format"] = _image_format(raw)
        return state

    def tap(self, x, y, duration=50):
        return self.submit("click", x=int(x), y=int(y), duration=int(duration))

    def long_press(self, x, y, duration=600):
        return self.submit("long_click", x=int(x), y=int(y), duration=int(duration))

    def swipe(self, x1, y1, x2, y2, duration=400):
        return self.submit(
            "swipe",
            start_x=int(x1),
            start_y=int(y1),
            end_x=int(x2),
            end_y=int(y2),
            duration=int(duration),
        )

    def input_text(self, text):
        return self.submit("input_text", text=str(text))

    def shell(self, command):
        return self.submit("shell", command=str(command))

    def function(self, button):
        names = {
            "back": "back",
            "home": "home",
            "switch_app": "recent_apps",
            "volume_up": "volume_up",
            "volume_down": "volume_down",
            "power": "power",
        }
        return self.submit("press_key", key=names.get(button, button))


class SurfaceDuoPlusFarm:
    """Surface view of a DuoPlus team. Inventory is separate from connected devices."""

    LOOK_TTL = 30.0

    def __init__(self, key=None, client=None):
        key = (key if key is not None else os.getenv("DUOPLUS_API_KEY") or "").strip()
        self.key = key
        self.client = client or (Inventory(key) if key else None)
        self.phones = {}
        self.pending = {}
        self.loaded = 0.0

    def available(self):
        return self.client is not None

    def _client(self):
        if self.client is None:
            raise ContractError("Set DUOPLUS_API_KEY to use DuoPlus")
        return self.client

    def _observe(self, changed):
        for key, phone in changed.items():
            op = self.pending.get(key)
            if op:
                op.observe(phone.status)

    def discover(self, force=False):
        if self.client is None:
            return snapshot([], "Set DUOPLUS_API_KEY to read DuoPlus inventory")
        now = time.monotonic()
        if not force and self.loaded and now - self.loaded < self.LOOK_TTL:
            return self.snapshot()
        try:
            phones = self._client().list_phones()
        except (
            ContractError,
            OSError,
            ValueError,
            TypeError,
            KeyError,
            http.client.HTTPException,
        ) as error:
            return snapshot(list(self.phones.values()), str(error))
        changed = {
            key: phone
            for key, phone in phones.items()
            if not self.phones.get(key) or self.phones[key].status != phone.status
        }
        self.phones = phones
        self.loaded = now
        self._observe(changed)
        return self.snapshot()

    def snapshot(self):
        result = snapshot(list(self.phones.values()))
        result["operations"] = {
            key: asdict(op) for key, op in self.pending.items() if op.result == "pending"
        }
        return result

    def refresh(self, phone_ids=None):
        client = self._client()
        if phone_ids:
            before = dict(self.phones)
            client.refresh(self.phones, phone_ids)
            changed = {
                key: phone
                for key, phone in self.phones.items()
                if before.get(key) is not phone
            }
        else:
            fresh = client.list_phones()
            changed = {
                key: phone
                for key, phone in fresh.items()
                if not self.phones.get(key) or self.phones[key].status != phone.status
            }
            self.phones = fresh
        self.loaded = time.monotonic()
        self._observe(changed)
        return self.snapshot()

    def _batch(self, operation, phone_ids):
        wanted = ids(phone_ids)
        data = self._client().call(operation, {"image_ids": wanted})
        result = batch_result(operation, wanted, {"code": 200, "data": data})
        for key, outcome in result.items():
            if outcome == "accepted":
                self.pending[key] = Pending(operation)
        return {"operation": operation, "results": result}

    def power_on(self, phone_ids):
        return self._batch("powerOn", phone_ids)

    def power_off(self, phone_ids):
        return self._batch("powerOff", phone_ids)

    def restart(self, phone_ids):
        return self._batch("restart", phone_ids)

    def info(self, phone_id):
        return self._client().call("info", {"image_id": identifier(phone_id)})

    def call(self, route, body):
        return self._client().call(route, body)

    def purchase(self, body):
        return self._client().call("purchase", body)

    def delete_configuration(self, phone_ids):
        return self._client().call("deleteConfiguration", {"image_ids": ids(phone_ids)})

    def gateway(self, phone_id):
        phone = self.phones.get(phone_id)
        if not phone:
            raise ContractError("Unknown DuoPlus phone")
        if phone.status != 1:
            label = STATES.get(phone.status, "unknown")
            raise ContractError(f"Phone is {label}. Power it on first.")
        if not phone.http_enabled:
            raise ContractError("HTTP control is disabled")
        region, address = phone.raw.get("region"), phone.raw.get("ip")
        if not all(isinstance(v, str) and v.strip() for v in (region, address)):
            raise ContractError("Missing device routing data")
        return Gateway(self.key, region, address)

    # ---- proxy and network -------------------------------------------------
    def proxies(self, page=1, pagesize=100):
        """List the team's proxies, with credentials stripped."""
        data = self._client().call("proxies", {"page": page, "pagesize": pagesize})
        return [public_proxy(row) for row in data.get("list") or [] if isinstance(row, dict)]

    def assign_proxy(self, phone_id, proxy_id):
        """Bind a proxy to one phone. Empty proxy_id clears the binding."""
        key = identifier(phone_id)
        if proxy_id:
            proxy = {"id": identifier(proxy_id)}
        else:
            proxy = {}
        data = self._client().call(
            "update", {"images": [{"image_id": key, "proxy": proxy}]}
        )
        ok = key in (data.get("success") or [])
        if not ok:
            raise ContractError("DuoPlus did not confirm the proxy change")
        phone = self.phones.get(key)
        if phone is not None:
            phone.raw["proxy"] = proxy if proxy else None
        return {"phone": key, "proxy_id": proxy_id or "", "accepted": True}

    def clear_proxy(self, phone_id):
        return self.assign_proxy(phone_id, "")

    def network(self, phone_id):
        """Current network metadata for a phone; secrets stay out."""
        key = identifier(phone_id)
        phone = self.phones.get(key)
        if phone is None:
            self.refresh([key])
            phone = self.phones.get(key)
        if phone is None:
            raise ContractError("Unknown DuoPlus phone")
        raw = phone.raw
        proxy = raw.get("proxy") if isinstance(raw.get("proxy"), dict) else {}
        return {
            "phone": key,
            "provider": "duoplus",
            "network": {
                "ip": raw.get("ip") or "",
                "region": raw.get("region") or "",
                "area": raw.get("area") or "",
                "proxy": public_proxy(proxy) if proxy else None,
                "timezone": raw.get("timezone") or "",
                "locale": raw.get("language") or raw.get("locale") or "",
                "dns": raw.get("dns") or "",
            },
        }

    def set_network(self, phone_id, proxy_id=None, timezone=None, locale=None):
        """Change a phone's proxy and (where allowed) its Android timezone/locale."""
        key = identifier(phone_id)
        changed = {}
        if proxy_id is not None:
            changed["proxy"] = self.assign_proxy(key, proxy_id)
            try:
                self.refresh([key])
            except (ContractError, OSError, ValueError, TypeError,
                    KeyError, http.client.HTTPException):
                pass
        if timezone is not None:
            valid = run_shell(self.gateway(key), f"settings put global auto_time_zone 0; "
                             f"settings put global time_zone {shlex.quote(str(timezone))}")
            changed["timezone"] = {"requested": timezone, "output": valid}
        if locale is not None:
            valid = run_shell(self.gateway(key), f"settings put system system_locales "
                             f"{shlex.quote(str(locale))}")
            changed["locale"] = {"requested": locale, "output": valid}
        verified = {}
        if proxy_id is not None:
            verified["proxy_id"] = (self.network(key)["network"].get("proxy") or {}).get("id") or ""
        if timezone is not None:
            verified["timezone"] = run_shell(self.gateway(key), "settings get global time_zone")
        if locale is not None:
            verified["locale"] = run_shell(self.gateway(key), "settings get system system_locales")
        return {"phone": key, "changed": changed, "verified": verified}

    # ---- identity and anti-detection --------------------------------------
    def identity(self, phone_id):
        """Read the phone's identity from inventory and the device shell."""
        key = identifier(phone_id)
        phone = self.phones.get(key)
        if phone is None:
            self.refresh([key])
            phone = self.phones.get(key)
        if phone is None:
            raise ContractError("Unknown DuoPlus phone")
        raw = phone.raw
        result = {
            "phone": key,
            "provider": "duoplus",
            "raw": {k: raw[k] for k in IDENTITY_RAW_KEYS if k in raw},
        }
        try:
            gateway = self.gateway(key)
        except ContractError:
            gateway = None
        if gateway is not None:
            result["device"] = read_identity(gateway)
        return result

    def reset_identity(self, phone_id, android_id=None, device_name=None, props=None):
        """Rotate the mutable Android identity; optional root props via resetprop."""
        key = identifier(phone_id)
        gateway = self.gateway(key)
        new_android_id = android_id or secrets.token_hex(8)
        if not isinstance(new_android_id, str) or not new_android_id:
            raise ContractError("Invalid android_id")
        verified = {}
        run_shell(gateway, f"settings put secure android_id {shlex.quote(new_android_id)}")
        verified["android_id"] = run_shell(gateway, "settings get secure android_id").strip()
        if device_name:
            run_shell(gateway, f"settings put global device_name {shlex.quote(str(device_name))}")
            verified["device_name"] = run_shell(gateway, "settings get global device_name")
        if props:
            prop_map = {"model": "ro.product.model", "brand": "ro.product.brand",
                        "serial": "ro.serialno", "build_fingerprint": "ro.build.fingerprint",
                        "device": "ro.product.device", "manufacturer": "ro.product.manufacturer"}
            for name, value in props.items():
                prop = prop_map.get(name, name)
                run_shell(gateway, f"su -c resetprop {shlex.quote(prop)} "
                                   f"{shlex.quote(str(value))}")
                verified[prop] = run_shell(gateway, f"getprop {shlex.quote(prop)}").strip()
        return {
            "phone": key,
            "requested": {"android_id": new_android_id, "device_name": device_name,
                          "props": props or {}},
            "verified": verified,
            "unsupported": ["imei", "imsi", "mac", "google_id"],
        }

    def anti_detection(self, phone_id):
        """Probe root/emulator/debug/network signs through the device shell."""
        key = identifier(phone_id)
        gateway = self.gateway(key)
        script = "; ".join([
            'echo "MODEL=$(getprop ro.product.model)"',
            'echo "BRAND=$(getprop ro.product.brand)"',
            'echo "DEVICE=$(getprop ro.product.device)"',
            'echo "TAGS=$(getprop ro.build.tags)"',
            'echo "DEBUGGABLE=$(getprop ro.debuggable)"',
            'echo "SECURE=$(getprop ro.secure)"',
            'echo "QEMU=$(getprop ro.kernel.qemu)"',
            'echo "HARDWARE=$(getprop ro.hardware)"',
            'echo "FINGERPRINT=$(getprop ro.build.fingerprint)"',
            'echo "BOOT=$(getprop ro.boot.verifiedbootstate)"',
            'echo "FLASHLOCK=$(getprop ro.boot.flash.locked)"',
            'echo "SELINUX=$(getenforce 2>/dev/null)"',
            'echo "SU=$(which su 2>/dev/null)"',
            'echo "PROXY=$(settings get global http_proxy 2>/dev/null)"',
            'echo "VPN=$(dumpsys connectivity 2>/dev/null | grep -ci vpn)"',
            'echo "GMS=$(pm list packages 2>/dev/null | grep -c com.google.android.gms)"',
            'echo "MAGISK=$(pm list packages 2>/dev/null | grep -ciE "magisk|topjohnwu")"',
            'echo "XPOSED=$(pm list packages 2>/dev/null | grep -ciE "xposed|edxposed|lsposed")"',
            'echo "FRIDA=$(ps -A 2>/dev/null | grep -ci frida)"',
        ])
        output = run_shell(gateway, script)
        checks = {}
        for line in output.splitlines():
            if "=" in line:
                field, _, value = line.partition("=")
                if re.fullmatch(r"[A-Z_]+", field.strip()):
                    checks[field.strip()] = value.strip()
        flags = []
        if "test-keys" in checks.get("TAGS", "").lower():
            flags.append("build_test_keys")
        if checks.get("DEBUGGABLE") == "1":
            flags.append("debuggable")
        if checks.get("QEMU") == "1" or checks.get("HARDWARE", "").lower() in (
                "goldfish", "ranchu", "qemu"):
            flags.append("emulator")
        if checks.get("SU"):
            flags.append("su_binary")
        if checks.get("SELINUX", "").lower() == "permissive":
            flags.append("selinux_permissive")
        if checks.get("FLASHLOCK") == "0":
            flags.append("bootloader_unlocked")
        for name, flag in (("MAGISK", "magisk"), ("XPOSED", "xposed"), ("FRIDA", "frida")):
            value = checks.get(name, "")
            try:
                if int(value or 0) > 0:
                    flags.append(flag)
            except ValueError:
                pass
        if checks.get("GMS", "") in ("0", ""):
            flags.append("no_gms")
        proxy = checks.get("PROXY", "")
        vpn = checks.get("VPN", "")
        return {
            "phone": key,
            "checks": checks,
            "proxy": proxy,
            "vpn": vpn,
            "output": output[:4000],
            "flags": sorted(set(flags)),
            "clean": not flags,
            "nextSteps": [
                "use a device/profile without test-keys, su, magisk/xposed/frida",
                "bootloader locked and verified boot green for strict apps",
                "GMS present for Play Integrity capable apps",
            ] if flags else [],
        }

    def screen(self, phone_id):
        """Screenshot via the gateway; returns (mime, bytes)."""
        gateway = self.gateway(identifier(phone_id))
        state = gateway.ui_state()
        data = state.get("screenshot")
        if not isinstance(data, str) or not data:
            raise ContractError("No screenshot returned")
        raw = base64.b64decode(data.split(",", 1)[-1], validate=True)
        fmt = _image_format(raw)
        mime = {"PNG": "image/png", "JPEG": "image/jpeg", "WebP": "image/webp"}[fmt]
        return mime, raw

    def gateway_api(self, phone_id=None):
        """Adapter letting phone_harness drive DuoPlus phones like Surface devices."""
        return GatewayDeviceApi(self, phone_id)


IDENTITY_RAW_KEYS = (
    "model", "brand", "android_id", "imei", "imsi", "mac", "serial",
    "build_fingerprint", "google_id", "timezone", "language",
)


def public_proxy(row):
    """Keep proxy inventory fields that are safe to show in Surface."""
    if not isinstance(row, dict):
        return {}
    out = {}
    for key, value in row.items():
        if key.lower() in ("password", "pass", "user", "username", "username_password",
                           "secret", "token", "raw"):
            continue
        out[key] = value
    return out


def run_shell(gateway, command):
    """Run one shell command through the gateway and return combined text."""
    result = gateway.shell(command)
    if isinstance(result, dict):
        for key in ("output", "stdout", "result", "data", "text"):
            value = result.get(key)
            if isinstance(value, str):
                return value
        return json.dumps(result)[:4000]
    return str(result or "")


def read_identity(gateway):
    """Read mutable and immutable identity fields through the device shell."""
    script = "; ".join([
        "getprop ro.product.model",
        "getprop ro.product.brand",
        "getprop ro.serialno",
        "getprop ro.build.fingerprint",
        "settings get secure android_id",
        "settings get global device_name",
        "settings get global time_zone",
        "settings get system system_locales",
    ])
    lines = run_shell(gateway, script).splitlines()
    keys = ("model", "brand", "serial", "build_fingerprint", "android_id",
            "device_name", "timezone", "locale")
    return {key: (lines[i].strip() if i < len(lines) else "") for i, key in enumerate(keys)}


class GatewayDeviceApi:
    """Surface-shaped API for one DuoPlus phone (look/actions/tree)."""

    def __init__(self, farm, phone_id=None):
        self.farm = farm
        self.phone_id = phone_id
        self.look = 0
        self.last_state = {}

    def _id(self, serial):
        key = str(serial or self.phone_id or "")
        return key[len("duoplus-"):] if key.startswith("duoplus-") else key

    def call(self, method, path, body=None, timeout=None):
        serial = self._id(self.phone_id)
        parts = [p for p in str(path).split("?")[0].split("/") if p]
        # Strip the Surface prefix: /v1/devices/<serial>/...
        if parts[:2] == ["v1", "devices"]:
            serial = self._id(parts[2] if len(parts) > 2 else serial)
            parts = parts[3:]
        gateway = self.farm.gateway(serial)
        if method == "GET" and parts == ["look"]:
            state = gateway.ui_state()
            self.last_state = state
            self.look += 1
            screen, app = screen_from_state(state)
            return {"look": self.look, "app": app, "screen": screen,
                    "width": 1000, "height": 1000}
        if method == "GET" and parts == ["tree"]:
            state = gateway.ui_state()
            return {"layers": state_layers(state)}
        if method == "POST" and parts == ["actions"]:
            actions = (body or {}).get("actions") or []
            for action in actions:
                self._perform(gateway, action)
            if (body or {}).get("then") == "look":
                look = self._look(gateway)
                look["done"] = len(actions)
                return look
            return {"ok": True, "done": len(actions)}
        raise ContractError("Unsupported DuoPlus device route")

    def _look(self, gateway):
        state = gateway.ui_state()
        self.last_state = state
        self.look += 1
        screen, app = screen_from_state(state)
        return {"ok": True, "app": app, "screen": screen,
                "look": self.look, "width": 1000, "height": 1000}

    def _resolve(self, action):
        query = action.get("query")
        if not isinstance(query, dict) or not query:
            return action
        layers = state_layers(self.last_state)
        def exact(row):
            for k, v in query.items():
                text = f"{row.get('text','')} {row.get('label','')} {row.get('name','')}"
                if k == "contains":
                    if str(v) not in text:
                        return False
                elif str(row.get(k, "")) != str(v):
                    return False
            return True
        def loose(row):
            text = f"{row.get('text','')} {row.get('label','')} {row.get('name','')}"
            for k, v in query.items():
                if k == "contains":
                    if str(v) not in text:
                        return False
                elif str(row.get(k, "")) != str(v) and str(v) not in text:
                    return False
            return True
        matches = [row for row in layers if exact(row)]
        if not matches:
            matches = [row for row in layers if loose(row)]
        if not matches:
            raise ContractError("target not found")
        if len(matches) > 1:
            raise ContractError("ambiguous element: multiple elements match")
        frame = matches[0].get("frame") or {}
        out = dict(action)
        out["x"] = frame.get("x", 500) + frame.get("w", 0) / 2
        out["y"] = frame.get("y", 500) + frame.get("h", 0) / 2
        out.pop("query", None)
        return out

    @staticmethod
    def _coords(action):
        x, y = action.get("x", 0), action.get("y", 0)
        if isinstance(action.get("from"), (list, tuple)):
            return float(x), float(y)
        return int(round(float(x))), int(round(float(y)))

    def _perform(self, gateway, action):
        action = self._resolve(action)
        kind = action.get("type")
        if kind in ("tap", "click"):
            x, y = self._coords(action)
            gateway.tap(max(0, min(1000, x)), max(0, min(1000, y)),
                        int(action.get("ms", 50)))
        elif kind == "long_press":
            x, y = self._coords(action)
            gateway.long_press(max(0, min(1000, x)), max(0, min(1000, y)),
                               int(action.get("ms", 600)))
        elif kind == "swipe":
            x1, y1 = self._coords(action)
            x2, y2 = action.get("to") or [0, 0]
            gateway.swipe(max(0, min(1000, int(x1))), max(0, min(1000, int(y1))),
                          max(0, min(1000, int(x2))), max(0, min(1000, int(y2))),
                          int(action.get("ms", 400)))
        elif kind == "type":
            gateway.input_text(str(action.get("text", "")))
        elif kind in ("back", "home", "switch_app"):
            gateway.function(kind)
        elif kind == "wait":
            time.sleep(min(30.0, max(0.0, float(action.get("ms", 500)) / 1000.0)))
        elif kind in ("launch", "open"):
            package = action.get("app") or action.get("package") or ""
            if not package:
                raise ContractError("launch requires app/package")
            run_shell(gateway, f"monkey -p {shlex.quote(str(package))} -c "
                               f"android.intent.category.LAUNCHER 1")
        elif kind == "shell":
            run_shell(gateway, str(action.get("command", "")))
        else:
            raise ContractError(f"Unsupported DuoPlus action {kind}")


def state_screen_lines(state):
    """Extract visible text from a gateway ui_state payload."""
    if not isinstance(state, dict):
        return []
    lines = []
    for key in ("xml", "ui_xml", "hierarchy", "tree"):
        value = state.get(key)
        if isinstance(value, str) and value.strip().startswith("<"):
            import re as _re
            for match in _re.finditer(r'(?:text|content-desc)="([^"]+)"', value):
                if match.group(1).strip():
                    lines.append(match.group(1).strip())
            return lines
    nodes = state.get("nodes") or state.get("elements") or state.get("items")
    if isinstance(nodes, list):
        for node in nodes:
            if isinstance(node, dict):
                text = node.get("text") or node.get("label") or node.get("content_desc") or ""
                if str(text).strip():
                    lines.append(str(text).strip())
    return lines


def screen_from_state(state):
    lines = state_screen_lines(state)
    app = ""
    if isinstance(state, dict):
        app = str(state.get("app") or state.get("package") or
                  state.get("current_activity") or state.get("activity") or "")
    screen = "\n".join(f"{i+1} text \"{line}\"" for i, line in enumerate(lines[:80]))
    return screen, app


def state_layers(state):
    """Return semantic layers with 0-1000 frames when bounds are present."""
    if not isinstance(state, dict):
        return []
    layers = []
    for key in ("xml", "ui_xml", "hierarchy", "tree"):
        value = state.get(key)
        if isinstance(value, str) and value.strip().startswith("<"):
            parsed = []
            max_x = max_y = 0
            for match in re.finditer(r"<node\b([^>]+)>", value):
                attrs = dict(re.findall(r'(\w[\w-]*)="([^"]*)"', match.group(1)))
                text = attrs.get("text") or attrs.get("content-desc") or ""
                bounds = attrs.get("bounds", "")
                b = re.match(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", bounds)
                rect = tuple(map(int, b.groups())) if b else None
                if rect:
                    max_x = max(max_x, rect[2])
                    max_y = max(max_y, rect[3])
                if b:
                    parsed.append((attrs, rect, text))
            if max_x <= 0 or max_y <= 0:
                return []
            for attrs, rect, text in parsed:
                x1, y1, x2, y2 = rect
                frame = {"x": x1 * 1000.0 / max_x, "y": y1 * 1000.0 / max_y,
                         "w": (x2 - x1) * 1000.0 / max_x,
                         "h": (y2 - y1) * 1000.0 / max_y}
                if str(text).strip():
                    layers.append({"id": len(layers) + 1, "text": text,
                                   "label": text, "name": attrs.get("resource-id", ""),
                                   "frame": frame})
            return layers[:120]
    nodes = state.get("nodes") or state.get("elements") or state.get("items")
    if isinstance(nodes, list):
        for node in nodes:
            if not isinstance(node, dict):
                continue
            text = node.get("text") or node.get("label") or node.get("content_desc") or ""
            frame = node.get("frame") or node.get("bounds") or {"x": 0, "y": 0, "w": 0, "h": 0}
            if isinstance(frame, (list, tuple)) and len(frame) == 4:
                frame = {"x": frame[0], "y": frame[1], "w": frame[2], "h": frame[3]}
            if str(text).strip():
                layers.append({"id": len(layers) + 1, "text": text, "label": text,
                               "name": node.get("id") or node.get("resource_id") or "",
                               "frame": frame if isinstance(frame, dict) else {"x": 0, "y": 0, "w": 0, "h": 0}})
    return layers[:120]


class SyncController:
    """Send the same touch to a master phone and its followers."""

    def __init__(self, farm, master, followers=None):
        self.farm = farm
        self.master = identifier(master)
        followers = [identifier(f) for f in (followers or [])]
        if self.master in followers or len(set(followers)) != len(followers):
            raise ContractError("Duplicate sync phone")
        self.followers = followers
        self.active = True
        self._gateways = {}
        self._check()

    def _check(self):
        for key in [self.master, *self.followers]:
            phone = self.farm.phones.get(key)
            if not phone:
                raise ContractError("Unknown sync phone " + key)
            if phone.status != 1:
                raise ContractError("Sync requires powered-on phones")

    def _targets(self):
        if not self.active:
            raise ContractError("Sync stopped")
        self._check()
        result = []
        for key in [self.master, *self.followers]:
            if key not in self._gateways:
                self._gateways[key] = self.farm.gateway(key)
            result.append((key, self._gateways[key]))
        return result

    @staticmethod
    def norm(value):
        if (
            not isinstance(value, (int, float))
            or isinstance(value, bool)
            or not 0 <= value <= 1
        ):
            raise ContractError("Coordinates must be 0-1")
        return round(value * 1000)

    def tap(self, x, y, duration=50):
        px, py = self.norm(x), self.norm(y)
        return {key: gateway.tap(px, py, duration) for key, gateway in self._targets()}

    def long_press(self, x, y, duration=600):
        px, py = self.norm(x), self.norm(y)
        return {
            key: gateway.long_press(px, py, duration)
            for key, gateway in self._targets()
        }

    def swipe(self, x1, y1, x2, y2, duration=400):
        coords = [self.norm(v) for v in (x1, y1, x2, y2)]
        return {
            key: gateway.swipe(*coords, duration)
            for key, gateway in self._targets()
        }

    def swipe_left(self, y=0.5, duration=400):
        return self.swipe(0.8, y, 0.2, y, duration)

    def swipe_right(self, y=0.5, duration=400):
        return self.swipe(0.2, y, 0.8, y, duration)

    def function(self, button):
        return {
            key: gateway.function(button) for key, gateway in self._targets()
        }

    def clipboard(self, mode, text=None, per_phone=None):
        if mode not in ("unified", "differentiated"):
            raise ContractError("Unknown clipboard mode")
        result = {}
        for key, gateway in self._targets():
            if mode == "unified":
                if not isinstance(text, str) or not text:
                    raise ContractError("Clipboard text required")
                value = text
            else:
                value = (per_phone or {}).get(key)
                if not isinstance(value, str) or not value:
                    raise ContractError("Missing per-phone clipboard text")
            result[key] = gateway.input_text(value)
        return result

    def stop(self):
        self.active = False
        self._gateways = {}


def viewer_html(phone_id):
    """Minimal interactive viewer: screenshot polling + tap/type controls."""
    ident = json.dumps(str(phone_id))
    return """<!doctype html>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Surface · DuoPlus viewer</title>
<style>
body{font:14px system-ui;margin:12px;background:#111;color:#eee}
main{display:flex;gap:16px;flex-wrap:wrap}
img{max-height:78vh;border:1px solid #444;background:#000;cursor:crosshair}
button,input{padding:6px 10px;margin:2px}
</style>
<h2>DuoPlus phone <span id="name"></span></h2>
<div>
  <button id="home">Home</button><button id="back">Back</button>
  <button id="reload">Reload</button>
  <input id="text" placeholder="text to type"><button id="send">Type</button>
</div>
<main><img id="screen" alt="phone screen"></main>
<p id="status"></p>
<script>
const id = __PHONE__;
const qs = new URLSearchParams(location.search);
let token = qs.get('token') || localStorage.getItem('surface.token') || '';
if (!token) { token = prompt('Surface access token') || ''; localStorage.setItem('surface.token', token); }
const headers = () => ({Authorization: 'Bearer ' + token});
const base = '/v1/devices/duoplus-' + encodeURIComponent(id);
const status = document.getElementById('status');
function refresh() {
  const img = document.getElementById('screen');
  img.src = '/v1/devices/duoplus/stream/' + encodeURIComponent(id) + '?token=' + encodeURIComponent(token);
  status.textContent = 'Live';
}
async function act(actions) {
  const r = await fetch(base + '/actions', {method: 'POST',
    headers: {...headers(), 'Content-Type': 'application/json'},
    body: JSON.stringify({actions})});
  if (!r.ok) status.textContent = await r.text();
  else { await refresh(); }
}
document.getElementById('home').onclick = () => act([{type: 'home'}]);
document.getElementById('back').onclick = () => act([{type: 'back'}]);
document.getElementById('reload').onclick = refresh;
document.getElementById('send').onclick = () => {
  const text = document.getElementById('text').value;
  if (text) act([{type: 'type', text}]);
};
let down = null;
const screen = document.getElementById('screen');
function point(e) {
  const r = screen.getBoundingClientRect();
  return [Math.round((e.clientX - r.left) / r.width * 1000),
          Math.round((e.clientY - r.top) / r.height * 1000)];
}
screen.onpointerdown = (e) => { down = {p: point(e), t: Date.now()}; screen.setPointerCapture(e.pointerId); };
screen.onpointerup = (e) => {
  if (!down) return;
  const p = point(e), start = down.p, started = down.t, moved = Math.hypot(p[0] - start[0], p[1] - start[1]);
  down = null;
  if (moved > 25) act([{type: 'swipe', from: start, to: p, ms: Math.max(120, Date.now() - started)}]);
  else act([{type: 'tap', x: p[0], y: p[1]}]);
};
refresh();
</script>""".replace("__PHONE__", ident)
