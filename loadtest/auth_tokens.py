"""
Provision or load 2 real Supabase test accounts and return their JWT access tokens.

Checks LOADTEST_TOKEN_A / LOADTEST_TOKEN_B env vars first. If absent, loads
SUPABASE_URL / SUPABASE_ANON_KEY / SUPABASE_SERVICE_ROLE_KEY from backend/.env,
ensures two confirmed test users exist via Supabase Admin/GoTrue API, signs in,
and caches credentials/tokens in loadtest/runtime/tokens.json (gitignored).
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import requests
from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
BACKEND_ENV = PROJECT_ROOT / "backend" / ".env"
RUNTIME_DIR = Path(__file__).resolve().parent / "runtime"
TOKENS_FILE = RUNTIME_DIR / "tokens.json"

ACCOUNT_A_EMAIL = os.environ.get("LOADTEST_EMAIL_A", "loadtest.user.a@datalyst-loadtest.org")
ACCOUNT_A_PASS = os.environ.get("LOADTEST_PASS_A", "LoadTest#AccountA_2026!")
ACCOUNT_B_EMAIL = os.environ.get("LOADTEST_EMAIL_B", "loadtest.user.b@datalyst-loadtest.org")
ACCOUNT_B_PASS = os.environ.get("LOADTEST_PASS_B", "LoadTest#AccountB_2026!")


def _load_supabase_env() -> tuple[str, str, str]:
    load_dotenv(BACKEND_ENV)
    url = os.environ.get("SUPABASE_URL", "").strip().rstrip("/")
    anon = os.environ.get("SUPABASE_ANON_KEY", "").strip()
    service = os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "").strip()
    if not url or not anon:
        raise RuntimeError("SUPABASE_URL and SUPABASE_ANON_KEY must be set in backend/.env")
    return url, anon, service


def _login_password(url: str, anon: str, email: str, password: str) -> dict | None:
    r = requests.post(
        f"{url}/auth/v1/token?grant_type=password",
        headers={"apikey": anon, "Content-Type": "application/json"},
        json={"email": email, "password": password},
        timeout=20,
    )
    if r.status_code in (200, 201):
        data = r.json()
        return {
            "access_token": data["access_token"],
            "refresh_token": data.get("refresh_token", ""),
            "user_id": data["user"]["id"],
            "email": email,
            "password": password,
            "session": data,
        }
    return None


def _ensure_user(url: str, anon: str, service: str, email: str, password: str) -> dict:
    # Try login first
    res = _login_password(url, anon, email, password)
    if res is not None:
        return res

    # Create confirmed user via Admin API if service role key is present
    if service:
        r_admin = requests.post(
            f"{url}/auth/v1/admin/users",
            headers={
                "apikey": service,
                "Authorization": f"Bearer {service}",
                "Content-Type": "application/json",
            },
            json={"email": email, "password": password, "email_confirm": True},
            timeout=20,
        )
        if r_admin.status_code in (200, 201, 422):
            res2 = _login_password(url, anon, email, password)
            if res2 is not None:
                return res2

    # Fallback: regular signup
    r_su = requests.post(
        f"{url}/auth/v1/signup",
        headers={"apikey": anon, "Content-Type": "application/json"},
        json={"email": email, "password": password},
        timeout=20,
    )
    if r_su.status_code in (200, 201):
        data = r_su.json()
        tok = data.get("access_token") or (data.get("session") or {}).get("access_token")
        uid = data.get("id") or (data.get("user") or {}).get("id")
        if tok:
            return {
                "access_token": tok,
                "refresh_token": (data.get("session") or {}).get("refresh_token", ""),
                "user_id": uid,
                "email": email,
                "password": password,
                "session": data.get("session") or data,
            }
    raise RuntimeError(f"Could not provision/sign in Supabase user {email}")


def get_two_account_sessions(force_refresh: bool = False) -> dict:
    """Return {'account_a': {...}, 'account_b': {...}} with valid tokens."""
    env_a = os.environ.get("LOADTEST_TOKEN_A", "").strip()
    env_b = os.environ.get("LOADTEST_TOKEN_B", "").strip()
    if env_a and env_b and not force_refresh:
        return {
            "account_a": {"access_token": env_a, "email": ACCOUNT_A_EMAIL, "password": ACCOUNT_A_PASS},
            "account_b": {"access_token": env_b, "email": ACCOUNT_B_EMAIL, "password": ACCOUNT_B_PASS},
        }

    url, anon, service = _load_supabase_env()
    RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    acc_a = _ensure_user(url, anon, service, ACCOUNT_A_EMAIL, ACCOUNT_A_PASS)
    acc_b = _ensure_user(url, anon, service, ACCOUNT_B_EMAIL, ACCOUNT_B_PASS)

    payload = {"account_a": acc_a, "account_b": acc_b}
    TOKENS_FILE.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return payload


if __name__ == "__main__":
    sessions = get_two_account_sessions(force_refresh=True)
    print(f"Account A ready: user_id={sessions['account_a'].get('user_id')} email={sessions['account_a'].get('email')}")
    print(f"Account B ready: user_id={sessions['account_b'].get('user_id')} email={sessions['account_b'].get('email')}")
    print(f"Saved runtime tokens to {TOKENS_FILE}")
