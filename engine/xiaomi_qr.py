"""Xiaomi Account sign-in for the assistant service, scoped to one flow."""

from __future__ import annotations

import asyncio
from base64 import b64encode
from hashlib import sha1
import json
import time
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit

from aiohttp import ClientError, ClientSession, ClientTimeout, CookieJar, SocketTimeoutError
from yarl import URL

from .api import (
    CainiaoAuthError,
    CainiaoConnectionError,
    CainiaoRateLimitError,
    CainiaoResponseError,
    CainiaoVerificationRequired,
)
from .const import CONF_SERVICE_TOKEN, CONF_USER_ID
from .qr_login import QrState, _USER_AGENT

_ACCOUNT = "https://account.xiaomi.com"
_STS = "https://api.assistant.miui.com/sts"


def _account_url(value: Any, path: str) -> str:
    """Only use HTTPS account URLs for the expected stage."""
    try:
        url = URL(value) if isinstance(value, str) else URL()
        host = url.raw_host or ""
        if (
            url.scheme == "https"
            and url.port == 443
            and url.user is None
            and (host == "account.xiaomi.com" or host.endswith(".account.xiaomi.com"))
            and url.raw_path == path
            and not url.fragment
        ):
            return value
    except ValueError:
        pass
    raise CainiaoResponseError("无法识别小米账号扫码地址")


class XiaomiQrLogin:
    """The phone authorizes the session. No Xiaomi account password is used."""

    def __init__(self, session: ClientSession) -> None:
        self._session = session
        self._jar = CookieJar()
        self._poll = ""
        self._code = ""
        self._expires = 0.0
        self._credentials: dict[str, str] = {}
        self._waiter: asyncio.Task[QrState] | None = None

    @property
    def credentials(self) -> dict[str, str]:
        if not self._credentials:
            raise CainiaoAuthError("小米账号尚未确认")
        return dict(self._credentials)

    async def _get(
        self, url: str, *, params: dict[str, str] | None = None,
        poll: bool = False, callback: bool = False, image: bool = False,
    ) -> dict[str, Any]:
        try:
            async with self._session.get(
                URL(url, encoded=True),
                headers={"User-Agent": _USER_AGENT, "Accept": "image/png" if image else "application/json,text/plain,*/*"},
                params=params,
                cookies={} if callback else self._jar.filter_cookies(URL(url)),
                allow_redirects=False,
                timeout=(ClientTimeout(total=None, sock_connect=10, sock_read=125)
                         if poll else ClientTimeout(total=12, sock_read=10)),
            ) as response:
                if response.status == 429:
                    raise CainiaoRateLimitError("小米扫码请求频繁")
                if response.status in {401, 403}:
                    raise CainiaoVerificationRequired("请在小米账号中确认登录")
                if callback and response.status in {200, 301, 302, 303, 307, 308}:
                    return {
                        key: item.value for key, item in response.cookies.items()
                        if key in {"assistant_serviceToken", "serviceToken", "cUserId"}
                    }
                if response.status != 200:
                    raise CainiaoConnectionError(f"小米登录服务 HTTP {response.status}")
                if not poll:
                    self._jar.update_cookies(response.cookies, response.url)
                raw = bytearray()
                async for chunk in response.content.iter_chunked(16384):
                    raw.extend(chunk)
                    if len(raw) > 262144:
                        raise CainiaoResponseError("小米登录响应过大")
        except SocketTimeoutError as err:
            if poll:
                return {"pending": True}
            raise CainiaoConnectionError("小米登录超时") from err
        except (ClientError, TimeoutError) as err:
            raise CainiaoConnectionError("无法连接小米登录服务") from err
        if image:
            if not raw.startswith(b"\x89PNG\r\n\x1a\n"):
                raise CainiaoResponseError("小米没有返回可用的二维码")
            return {}
        try:
            data = json.loads(raw.strip().removeprefix(b"&&&START&&&"))
        except (UnicodeDecodeError, ValueError) as err:
            raise CainiaoResponseError("小米账号响应格式错误") from err
        if not isinstance(data, dict):
            raise CainiaoResponseError("小米账号响应格式错误")
        if data.get("notificationUrl") or data.get("captchaUrl"):
            raise CainiaoVerificationRequired("小米需要额外验证")
        return data

    async def async_start(self) -> QrState:
        """Retry one transport failure with a fresh ticket before showing a code."""
        try:
            return await self._new_challenge()
        except CainiaoConnectionError:
            self.close()
            await asyncio.sleep(0.6)
            return await self._new_challenge()

    async def _new_challenge(self) -> QrState:
        self.close()
        result = await self._get(
            f"{_ACCOUNT}/pass/serviceLogin",
            params={"sid": "assistant", "_json": "true", "_locale": "zh_CN"},
        )
        location = _account_url(result.get("location"), "/fe/service/login")
        params = dict(parse_qsl(urlsplit(location).query))
        if params.get("sid") != "assistant" or params.get("callback") != _STS:
            raise CainiaoResponseError("小米快递授权地址不匹配")
        params.update(_hasLogo="false", _qrsize="240", _dc=str(int(time.time() * 1000)))
        challenge = await self._get(f"{_ACCOUNT}/longPolling/loginUrl", params=params)
        if str(challenge.get("code")) != "0":
            raise CainiaoResponseError("无法生成小米登录二维码")
        code = _account_url(challenge.get("loginUrl"), "/longPolling/login")
        poll = _account_url(challenge.get("lp"), "/lp/s")
        if (URL(code).query.get("sid") != "assistant" or not URL(code).query.get("ticket")
                or not URL(poll).query.get("k")):
            raise CainiaoResponseError("小米扫码缺少授权参数")
        ttl = str(challenge.get("timeout", 300))
        self._expires = time.monotonic() + (min(300, int(ttl)) if ttl.isdecimal() and len(ttl) <= 5 else 300)
        if challenge.get("qr"):
            image = _account_url(challenge["qr"], "/pass/qr/login")
            if URL(image).query.get("ticket") != URL(code).query["ticket"]:
                raise CainiaoResponseError("小米二维码票据不一致")
            await self._get(image, image=True)
        self._code, self._poll = code, poll
        # Register the long poll before displaying the QR. Starting it only
        # after the phone has scanned can leave no listener for confirmation.
        self._waiter = asyncio.create_task(self._wait_for_phone(), name="guotrace_xiaomi_qr")
        self._waiter.add_done_callback(self._observe)
        await asyncio.sleep(0)
        return QrState(code, "NEW")

    @staticmethod
    def _observe(task: asyncio.Task[QrState]) -> None:
        if not task.cancelled():
            task.exception()

    def close(self) -> None:
        if self._waiter is not None:
            self._waiter.cancel()
            self._waiter = None
        self._poll = self._code = ""
        self._jar.clear()
        self._credentials.clear()

    async def _wait_for_phone(self) -> QrState:
        try:
            async with asyncio.timeout_at(asyncio.get_running_loop().time() + max(0, self._expires - time.monotonic())):
                while True:
                    state = await self._poll_once()
                    if state.status != "NEW":
                        return state
                    await asyncio.sleep(0.5)
        except TimeoutError:
            return QrState(self._code, "EXPIRED")

    async def async_check(self) -> QrState:
        if self._credentials:
            return QrState(self._code, "CONFIRMED")
        if self._waiter is None or time.monotonic() >= self._expires:
            return QrState(self._code, "EXPIRED")
        done, _ = await asyncio.wait({self._waiter}, timeout=1.5)
        if not done:
            return QrState(self._code, "NEW")
        return self._waiter.result()

    async def _poll_once(self) -> QrState:
        result = await self._get(self._poll, poll=True)
        if result.get("pending"):
            return QrState(self._code, "NEW")
        if str(result.get("code")) != "0":
            reason = str(result.get("desc") or result.get("description") or "").lower()
            if any(key in reason for key in ("expired", "过期", "失效")):
                return QrState(self._code, "EXPIRED")
            if "取消" in reason or "cancel" in reason:
                return QrState(self._code, "CANCELED")
            if any(term in reason for term in ("安全", "验证", "verify")):
                raise CainiaoVerificationRequired("小米需要安全验证")
            raise CainiaoResponseError("小米登录未返回有效确认")
        callback = result.get("location")
        if not isinstance(callback, str) or not callback.startswith(_STS + "?"):
            raise CainiaoResponseError("小米快递回调地址不匹配")
        # The service ticket goes only to assistant's STS endpoint. Never
        # forward the account-domain cookies or save the master passToken.
        if result.get("nonce") is not None and result.get("ssecurity"):
            message = f"nonce={result['nonce']}&{result['ssecurity']}".encode()
            signature = b64encode(sha1(message, usedforsecurity=False).digest()).decode()
            callback += "&" + urlencode({"clientSign": signature, "_userIdNeedEncrypt": "true"})
        cookies = await self._get(callback, callback=True)
        token = cookies.get("assistant_serviceToken") or cookies.get("serviceToken")
        user = result.get("cUserId") or cookies.get("cUserId")
        if not token or not user:
            raise CainiaoAuthError("小米未签发快递服务会话")
        self._credentials = {CONF_SERVICE_TOKEN: token, CONF_USER_ID: str(user)}
        self._jar.clear()
        self._poll = ""
        return QrState(self._code, "CONFIRMED")
