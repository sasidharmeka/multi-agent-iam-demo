"""Owner-bound, encrypted offline Gmail OAuth grants; never exposed to model/browser."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import secrets
import time
from urllib.parse import urlencode, urlsplit
from uuid import uuid4

import httpx
from cryptography.fernet import Fernet, InvalidToken

from iam_agent.email_service import EmailError

GMAIL_SCOPE = "https://www.googleapis.com/auth/gmail.send"
TOKEN_URL = "https://oauth2.googleapis.com/token"


class GmailConnection:
    def __init__(self, settings, store, *, transport=None):
        self.settings, self.store, self.transport = settings, store, transport
        key = settings.gmail_token_encryption_key.get_secret_value()
        self.cipher = Fernet(key.encode()) if key else None

    @property
    def configured(self):
        s = self.settings
        uri = urlsplit(s.gmail_oauth_redirect_uri)
        return bool(s.web_google_client_id and s.gmail_oauth_client_secret.get_secret_value()
                    and self.cipher and uri.scheme == "https" and uri.netloc
                    and uri.path == "/web/gmail/callback" and not uri.query and not uri.fragment)

    def seal(self, owner, **data):
        return self.cipher.encrypt(json.dumps({**data, "owner": owner}).encode()).decode()

    def unseal(self, owner, ciphertext):
        try:
            data = json.loads(self.cipher.decrypt(ciphertext.encode()))
            if data["owner"] != owner:
                raise ValueError("Owner mismatch")
            return data
        except (InvalidToken, ValueError, KeyError, AttributeError) as exc:
            raise EmailError("Reconnect Gmail for automatic sending.", 409) from exc

    async def status(self, owner):
        item = await asyncio.to_thread(self.store.get, "gmail_connections", owner, "gmail")
        connected = bool(self.configured and item and item.get("connected")
                         and item.get("expires_at", float("inf")) > time.time())
        if connected:
            try:
                self.unseal(owner, item["encrypted_token"])
            except EmailError:
                connected = False
        return {"configured": self.configured, "connected": connected,
                "email": owner if connected else ""}

    async def begin(self, owner):
        if not self.configured:
            raise EmailError("Gmail connection needs the server OAuth configuration.", 503)
        current = await asyncio.to_thread(self.store.get, "gmail_connections", owner, "gmail")
        state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(64)
        await asyncio.to_thread(self.store.put, "gmail_oauth_states", "oauth", state, {
            "principal": owner, "epoch": (current or {}).get("epoch", ""),
            "expires_at": time.time() + 600,
            "encrypted_verifier": self.seal(owner, verifier=verifier),
        })
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        params = {
            "client_id": self.settings.web_google_client_id,
            "redirect_uri": self.settings.gmail_oauth_redirect_uri,
            "response_type": "code", "scope": "openid email " + GMAIL_SCOPE,
            "access_type": "offline", "prompt": "consent", "login_hint": owner,
            "state": state, "code_challenge": challenge.rstrip(b"=").decode(),
            "code_challenge_method": "S256",
        }
        return state, "https://accounts.google.com/o/oauth2/v2/auth?" + urlencode(params)

    def _consume(self, state):
        def consume(item):
            if not item or item.get("used") or item["expires_at"] <= time.time():
                raise EmailError("Gmail connection expired. Start again from the app.", 409)
            return {**item, "used": True}
        return self.store.mutate_private("gmail_oauth_states", "oauth", state, consume)

    async def complete(self, state, code):
        if not self.configured:
            raise EmailError("Gmail connection is not configured.", 503)
        pending = await asyncio.to_thread(self._consume, state)
        owner = pending["principal"]
        verifier = self.unseal(owner, pending["encrypted_verifier"])["verifier"]
        async with httpx.AsyncClient(timeout=20, transport=self.transport) as client:
            try:
                response = await client.post(TOKEN_URL, data={
                    "client_id": self.settings.web_google_client_id,
                    "client_secret": self.settings.gmail_oauth_client_secret.get_secret_value(),
                    "code": code, "code_verifier": verifier,
                    "redirect_uri": self.settings.gmail_oauth_redirect_uri,
                    "grant_type": "authorization_code",
                })
                if response.status_code != 200:
                    raise EmailError("Google could not complete the connection. Try again.", 400)
                token = response.json()
                if GMAIL_SCOPE not in token.get("scope", "").split():
                    raise EmailError("Grant Gmail sending permission to enable automatic email.")
                profile = await client.get(
                    "https://openidconnect.googleapis.com/v1/userinfo",
                    headers={"Authorization": "Bearer " + token["access_token"]},
                )
                identity = profile.json() if profile.status_code == 200 else {}
                if identity.get("email_verified") is not True or str(
                    identity.get("email", "")
                ).casefold() != owner:
                    raise EmailError(
                        "Connect the same Gmail account used to sign into the app.", 403,
                    )
                if not token.get("refresh_token"):
                    raise EmailError("Google did not grant offline access. Reconnect Gmail.", 409)
            except (httpx.HTTPError, KeyError, ValueError) as exc:
                raise EmailError("Could not complete Gmail connection. Please try again.", 502) \
                    from exc
        record = {"connected": True, "epoch": uuid4().hex, "updated_at": time.time(),
                  "encrypted_token": self.seal(owner, refresh_token=token["refresh_token"])}
        if token.get("refresh_token_expires_in"):
            record["expires_at"] = time.time() + int(token["refresh_token_expires_in"])

        def save(current):
            if (current or {}).get("epoch", "") != pending["epoch"]:
                raise EmailError("Connection changed during consent. Please start again.", 409)
            return record
        await asyncio.to_thread(
            self.store.mutate_private, "gmail_connections", owner, "gmail", save,
        )
        return owner

    async def access_token(self, owner):
        if not (await self.status(owner))["connected"]:
            raise EmailError("Connect Gmail for automatic sending in Automations.", 409)
        item = await asyncio.to_thread(self.store.get, "gmail_connections", owner, "gmail")
        refresh = self.unseal(owner, (item or {}).get("encrypted_token", ""))["refresh_token"]
        try:
            async with httpx.AsyncClient(timeout=20, transport=self.transport) as client:
                response = await client.post(TOKEN_URL, data={
                    "client_id": self.settings.web_google_client_id,
                    "client_secret": self.settings.gmail_oauth_client_secret.get_secret_value(),
                    "refresh_token": refresh, "grant_type": "refresh_token",
                })
        except httpx.HTTPError as exc:
            raise EmailError(
                "Gmail authorization is temporarily unavailable. Try later.", 502,
            ) from exc
        try:
            payload = response.json()
            if not isinstance(payload, dict):
                raise ValueError("Invalid token response")
        except ValueError as exc:
            raise EmailError(
                "Gmail authorization is temporarily unavailable. Try later.", 502,
            ) from exc
        if response.status_code != 200:
            if response.status_code == 400 and payload.get("error") == "invalid_grant":
                def invalidate(current):
                    if (current or {}).get("epoch") == item["epoch"]:
                        return {"connected": False, "epoch": uuid4().hex}
                    return current
                await asyncio.to_thread(self.store.mutate_private, "gmail_connections",
                                        owner, "gmail", invalidate)
                raise EmailError("Gmail permission expired or was revoked. Reconnect Gmail.", 409)
            raise EmailError("Gmail authorization failed. Try later or reconnect Gmail.", 502)
        # A disconnect/reconnect during token refresh must prevent this send.
        current = await asyncio.to_thread(self.store.get, "gmail_connections", owner, "gmail")
        if not current or current.get("epoch") != item["epoch"] or not current.get("connected"):
            raise EmailError("Gmail connection changed. This email was not sent.", 409)
        if not isinstance(payload.get("access_token"), str) or not payload["access_token"]:
            raise EmailError("Gmail authorization returned no token. Try later.", 502)
        return payload["access_token"]

    async def disconnect(self, owner):
        previous = {}

        def clear(item):
            previous.update(item or {})
            return {"connected": False, "epoch": uuid4().hex, "updated_at": time.time()}
        await asyncio.to_thread(
            self.store.mutate_private, "gmail_connections", owner, "gmail", clear,
        )
        # Local access is removed even if Google's revocation endpoint is unavailable.
        revoked = True
        if previous.get("encrypted_token") and self.cipher:
            try:
                refresh = self.unseal(owner, previous["encrypted_token"])["refresh_token"]
                async with httpx.AsyncClient(timeout=10, transport=self.transport) as client:
                    response = await client.post("https://oauth2.googleapis.com/revoke",
                                                 data={"token": refresh})
                    revoked = response.status_code in {200, 400}
            except (httpx.HTTPError, EmailError):
                revoked = False
        return {"connected": False, "revoked": revoked}
