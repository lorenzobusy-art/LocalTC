"""The cockpit printer's Pro unlock, the same as the SimBrief OFP Print app's: the same PC code, server and price, so a
PC unlocked there is unlocked here, and the free uses are the same ones.

Free: 3 uses each of the OFP printed, the network check and the ATIS/METAR lookup, counted by the license server
for this PC (not in a local file, which could be edited). Pro (a one-time PayPal payment, for this PC for good):
those without a limit, and the live check in flight.

The server signs the PC's code (ECDSA P-256, SHA-256) once the payment is confirmed; only its public key is here,
and the signature is verified in plain Python (no cryptography package to ship for one check).
"""

import hashlib
import json
import os
import urllib.parse
import urllib.request

PUBLIC_KEY_HEX = (
    "04681da532092c6d8b5f8bcb594d1864c29651549937bcefb2262fce19ccd3c4"
    "09634171cbce6f1a9daf700dcb5d92910fca12b88932adbbc690483f76a38f042b"
)
SERVER = "https://simbrief-ofp-license.liguria118.workers.dev"
PAYPAL_ME_HANDLE = "busonlorenzo"
PRICE_EUR = "4.99"
FREE_USES = 3
FEATURES = ("ofp_import", "network_check", "metar_search")  # the server's names for the free ones
TIMEOUT_S = 10.0


class LicenseError(Exception):
    """The license server unreachable or its answer unreadable."""


# --- the PC's code ----------------------------------------------------------------------------------------------


def machine_id() -> str:
    """A short code for this PC, from Windows' MachineGuid (it changes with a fresh Windows install): "XXXX-XXXX-XXXX-XXXX"."""
    raw = None
    if os.name == "nt":
        try:
            import winreg

            key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography", 0,
                                 winreg.KEY_READ | winreg.KEY_WOW64_64KEY)
            raw, _ = winreg.QueryValueEx(key, "MachineGuid")
        except OSError:
            raw = None
    if not raw:
        raw = os.environ.get("COMPUTERNAME", "") + os.environ.get("USERNAME", "")
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest().upper()[:16]
    return "-".join(digest[i:i + 4] for i in range(0, 16, 4))


# --- ECDSA P-256 verification -------------------------------------------------------------------------------------

_P = 0xFFFFFFFF00000001000000000000000000000000FFFFFFFFFFFFFFFFFFFFFFFF
_A = _P - 3
_B = 0x5AC635D8AA3A93E7B3EBBD55769886BC651D06B0CC53B0F63BCE3C3E27D2604B
_N = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551
_G = (0x6B17D1F2E12C4247F8BCE6E563A440F277037D812DEB33A0F4A13945D898C296,
      0x4FE342E2FE1A7F9B8EE7EB4A7C0F9E162BCE33576B315ECECBB6406837BF51F5)


def _add(p, q):
    if p is None:
        return q
    if q is None:
        return p
    if p[0] == q[0] and (p[1] + q[1]) % _P == 0:
        return None
    if p == q:
        m = (3 * p[0] * p[0] + _A) * pow(2 * p[1], -1, _P) % _P
    else:
        m = (q[1] - p[1]) * pow(q[0] - p[0], -1, _P) % _P
    x = (m * m - p[0] - q[0]) % _P
    return x, (m * (p[0] - x) - p[1]) % _P


def _mul(k: int, point):
    out = None
    while k:
        if k & 1:
            out = _add(out, point)
        point = _add(point, point)
        k >>= 1
    return out


def _public_point(public_hex: str):
    raw = bytes.fromhex(public_hex)
    if len(raw) != 65 or raw[0] != 4:
        raise ValueError("an uncompressed P-256 point")
    point = int.from_bytes(raw[1:33], "big"), int.from_bytes(raw[33:], "big")
    if (point[1] ** 2 - point[0] ** 3 - _A * point[0] - _B) % _P:
        raise ValueError("not on the curve")
    return point


def verify(message: str, signature_hex: str, public_hex: str = PUBLIC_KEY_HEX) -> bool:
    """Whether ``signature_hex`` (r and s, 32 bytes each) is the server's over ``message`` (the PC's code)."""
    try:
        raw = bytes.fromhex((signature_hex or "").strip())
        if not message or len(raw) != 64:
            return False
        r, s = int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big")
        if not (0 < r < _N and 0 < s < _N):
            return False
        z = int.from_bytes(hashlib.sha256(message.encode("utf-8")).digest(), "big")
        w = pow(s, -1, _N)
        point = _add(_mul(z * w % _N, _G), _mul(r * w % _N, _public_point(public_hex)))
        return point is not None and point[0] % _N == r
    except ValueError:
        return False


# --- the license server -----------------------------------------------------------------------------------------


def payment_url() -> str:
    return f"https://paypal.me/{PAYPAL_ME_HANDLE}/{PRICE_EUR}EUR"


def _call(request: urllib.request.Request) -> dict:
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_S) as answer:
            data = json.loads(answer.read().decode("utf-8"))
    except (OSError, ValueError) as exc:
        raise LicenseError(str(exc)) from exc
    if not isinstance(data, dict):
        raise LicenseError("an answer that isn't the license server's")
    return data


def check_unlock(code: str) -> str | None:
    """The server's signature for this PC once its payment is confirmed, else None."""
    data = _call(urllib.request.Request(f"{SERVER}/check?{urllib.parse.urlencode({'machine_id': code})}"))
    return str(data["signature"]) if data.get("unlocked") and data.get("signature") else None


def consume(code: str, feature: str) -> dict:
    """One free use of ``feature`` for this PC, counted by the server: {"allowed", "unlocked", "used", "limit"}."""
    body = json.dumps({"machine_id": code, "feature": feature}).encode("utf-8")
    return _call(urllib.request.Request(f"{SERVER}/consume", data=body, method="POST",
                                        headers={"Content-Type": "application/json"}))


def original_app_signature() -> str:
    """The unlock the SimBrief OFP Print app keeps on this PC, if any (its config.json): bought there, Pro here too."""
    path = os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~"), "SimBriefOFPPrint", "config.json")
    try:
        with open(path, encoding="utf-8") as f:
            return str(json.load(f).get("license_signature") or "")
    except (OSError, ValueError, AttributeError):
        return ""
