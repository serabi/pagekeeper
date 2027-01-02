"""BookFusion's device authorization and user-library API for reading positions."""

import os
import secrets
import threading
from dataclasses import dataclass
from time import monotonic

import requests

from src.api.bookfusion_client import BASE_URL, bookfusion_enabled

USER_API = f"{BASE_URL}/api/user"
TOKEN_KEY = "BOOKFUSION_ACCESS_TOKEN"


class ReaderError(Exception):
    """A public error message with no remote response body or credentials."""

    def __init__(self, message, status=502):
        super().__init__(message)
        self.status = status


@dataclass
class _DeviceLink:
    owner: str
    device_code: str
    expires: float
    interval: int
    next_poll: float


def _seconds(value, default):
    try:
        return max(1, min(3600, int(value)))
    except (ValueError, TypeError, OverflowError):
        return default


def _authors(value):
    authors = value if isinstance(value, list) else [value]
    return ", ".join(str(a.get("name", "") if isinstance(a, dict) else a) for a in authors if a)


class BookFusionReader:
    def __init__(self, database_service):
        self.db = database_service
        self.lock = threading.RLock()
        self._pending = None
        self._client_id = os.getenv("BOOKFUSION_CLIENT_ID", "koreader")

    @staticmethod
    def has_account():
        return bool(os.getenv(TOKEN_KEY, "").strip())

    @classmethod
    def is_configured(cls):
        return bookfusion_enabled() and cls.has_account()

    def _request(self, method, path, *, form=None, data=None):
        if not bookfusion_enabled():
            raise ReaderError("Enable BookFusion and save settings first.", 409)
        headers = {"Accept": "application/json; api_version=10"}
        if form is None:
            token = os.getenv(TOKEN_KEY, "").strip()
            if not token:
                raise ReaderError("Connect BookFusion in Settings first.", 409)
            headers["Authorization"] = f"Bearer {token}"
        try:
            response = requests.request(
                method, USER_API + path, data=form, json=data, headers=headers, timeout=(5, 15), allow_redirects=False
            )
            if response.status_code in (401, 403):
                raise ReaderError("BookFusion declined access. Reconnect in Settings.")
            if response.status_code == 429:
                raise ReaderError("BookFusion is busy. Try again later.", 429)
            if response.status_code not in (200, 201, 204) and not (form and response.status_code == 400):
                raise ReaderError(f"BookFusion returned HTTP {response.status_code}.")
            if method == "POST" and not response.content and response.ok:
                return {}
            result = response.json()
        except (requests.RequestException, ValueError):
            raise ReaderError("Could not read a response from BookFusion.") from None
        if response.status_code == 400 and isinstance(result, dict):
            return {"error": result.get("error")}
        return result

    def start(self):
        with self.lock:
            if self.is_configured():
                raise ReaderError("Disconnect the current account first.", 409)
            data = self._request("POST", "/auth/device", form={"client_id": self._client_id})
            if not isinstance(data, dict) or not all(
                isinstance(data.get(k), str) and data[k].strip() for k in ("user_code", "device_code")
            ):
                raise ReaderError("BookFusion did not provide a device code.")
            interval = _seconds(data.get("interval"), 5)
            expires = _seconds(data.get("expires_in"), 600)
            now = monotonic()
            self._pending = _DeviceLink(
                secrets.token_urlsafe(), data["device_code"], now + expires, interval, now + interval
            )
            return self._pending.owner, {"user_code": data["user_code"], "interval": interval, "expires_in": expires}

    def poll(self, owner):
        with self.lock:
            pending = self._pending
            now = monotonic()
            if not pending or owner != pending.owner or pending.expires <= now or self.is_configured():
                raise ReaderError("Start a new BookFusion connection.", 409)
            if now >= pending.next_poll:
                pending.next_poll = now + pending.interval
                result = self._request(
                    "POST",
                    "/auth/token",
                    form={
                        "client_id": self._client_id,
                        "device_code": pending.device_code,
                        "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                    },
                )
                if not isinstance(result, dict):
                    raise ReaderError("BookFusion did not return a valid authorization.")
                token = result.get("access_token")
                if isinstance(token, str) and token.strip() and bookfusion_enabled():
                    self.db.set_bookfusion_access_token(token.strip())
                    os.environ[TOKEN_KEY] = token.strip()
                    self._pending = None
                    return {"status": "connected"}
                if result.get("error") == "slow_down":
                    pending.interval += 5
                    pending.next_poll = now + pending.interval
                elif result.get("error") != "authorization_pending":
                    self._pending = None
                    raise ReaderError("BookFusion authorization expired or was declined. Try again.", 409)
            return {"status": "pending", "interval": pending.interval}

    def disconnect(self):
        with self.lock:
            self.db.set_bookfusion_access_token("")
            os.environ[TOKEN_KEY] = ""
            self._pending = None

    def search(self, query):
        data = self._request(
            "POST", "/books/search", data={"q": query, "page": 1, "per_page": 50, "sort": "added_at-desc"}
        )
        if isinstance(data, dict):
            data = next((data[k] for k in ("books", "items", "data") if k in data), None)
        if not isinstance(data, list):
            raise ReaderError("Could not read the BookFusion library.")
        books = []
        for item in data:
            if not isinstance(item, dict):
                continue
            user_id = str(item.get("id") or "")
            title = str(item.get("title") or item.get("name") or "").strip()
            if user_id.isascii() and user_id.isdecimal() and title:
                books.append(
                    {
                        "id": user_id,
                        "title": title,
                        "author": _authors(item.get("authors") or item.get("author")),
                        "filename": str(item.get("filename") or ""),
                    }
                )
        return books

    def get_position(self, user_book_id):
        data = self._request("GET", f"/books/{user_book_id}/reading_position")
        if (
            not isinstance(data, dict)
            or data.get("error")
            or data.get("errors")
            or data.get("success") is False
            or isinstance(data.get("percentage"), bool)
            or (data.get("cfi") is not None and not isinstance(data["cfi"], str))
        ):
            raise ReaderError("Missing BookFusion reading position.")
        try:
            percentage = float(data.get("percentage"))
        except (ValueError, TypeError, OverflowError):
            raise ReaderError("Missing BookFusion reading percentage.") from None
        if not 0 <= percentage <= 100:
            raise ReaderError("Invalid BookFusion reading percentage.")
        return data

    def put_position(self, user_book_id, position):
        response = self._request("POST", f"/books/{user_book_id}/reading_position", data=position)
        if (
            not isinstance(response, dict)
            or response.get("error")
            or response.get("errors")
            or response.get("success") is False
        ):
            raise ReaderError("BookFusion did not accept the reading position.")
