"""Official QR login helpers used by the GuoTrace config flow."""

from __future__ import annotations

from dataclasses import dataclass
import json
import logging
import re
import time
from typing import Any
from urllib.parse import quote, urljoin, urlparse

from aiohttp import ClientError, ClientSession, ClientTimeout, CookieJar
from yarl import URL

from .api import (
    CainiaoAuthError,
    CainiaoConnectionError,
    CainiaoRateLimitError,
    CainiaoResponseError,
    CainiaoVerificationRequired,
)
from .const import CONF_COOKIE


_TAOBAO_LOGIN = "https://login.taobao.com"
_RETURN_URL = "https://h5.m.taobao.com/mlapp/olist.html"
_MTOP_URL = URL("https://h5api.m.taobao.com/h5/")
_MAX_BODY = 2 * 1024 * 1024
_ALLOWED_SUFFIXES = ("taobao.com",)
_LOGGER = logging.getLogger(__name__)
_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


@dataclass(slots=True, frozen=True)
class QrState:
    """Current official QR challenge exposed to the config flow."""

    code_content: str
    status: str


class TaobaoQrUnavailable(CainiaoResponseError):
    """No unused challenge was available to display."""


class TaobaoQrRepeated(TaobaoQrUnavailable):
    """The replacement has the same scan content as a previous code."""


class TaobaoQrLogin:
    """Keep one account-isolated Taobao QR session in memory."""

    def __init__(self, session: ClientSession) -> None:
        self._session = session
        self._cookies = CookieJar()
        self._csrf = ""
        self._umid = ""
        self._t = ""
        self._ck = ""
        self._code_content = ""
        self._created_at = 0.0
        self._confirmation: QrState | None = None

    @property
    def credentials(self) -> dict[str, str]:
        return {CONF_COOKIE: self.cookie_header}

    @staticmethod
    def _allowed(url: str) -> bool:
        try:
            parsed = urlparse(url)
            host = (parsed.hostname or "").casefold()
            return (
                parsed.scheme == "https"
                and parsed.port in (None, 443)
                and parsed.username is None
                and any(
                    host == suffix or host.endswith("." + suffix)
                    for suffix in _ALLOWED_SUFFIXES
                )
            )
        except ValueError:
            return False

    @property
    def cookie_header(self) -> str:
        """Return the authenticated cookies without logging or exposing them."""

        cookies = self._cookies.filter_cookies(_MTOP_URL)
        return "; ".join(f"{name}={cookie.coded_value}" for name, cookie in cookies.items())

    async def _request(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        data: dict[str, Any] | None = None,
        referer: str = "",
        redirects: int = 0,
        optional_redirect: bool = False,
    ) -> tuple[int, bytes, str]:
        current = url
        current_method = method
        current_data = data
        for redirect_index in range(redirects + 1):
            if not self._allowed(current):
                raise CainiaoResponseError("淘宝登录返回了不受信任的跳转地址")
            headers = {
                "User-Agent": _USER_AGENT,
                "Accept": "application/json,text/plain,*/*",
                "Cache-Control": "no-store, no-cache",
            }
            if referer:
                headers["Referer"] = referer
            if current_method == "POST":
                headers["Origin"] = _TAOBAO_LOGIN
            cookies = self._cookies.filter_cookies(URL(current))
            try:
                async with self._session.request(
                    current_method,
                    current,
                    params=params if redirect_index == 0 else None,
                    data=current_data,
                    headers=headers,
                    cookies=cookies,
                    timeout=ClientTimeout(total=12),
                    allow_redirects=False,
                ) as response:
                    body = bytearray()
                    async for chunk in response.content.iter_chunked(65536):
                        body.extend(chunk)
                        if len(body) > _MAX_BODY:
                            raise CainiaoResponseError("淘宝登录响应超过大小限制")
                    raw = bytes(body)
                    status = response.status
                    location = response.headers.get("Location", "")
                    self._cookies.update_cookies(response.cookies, response.url)
            except (ClientError, TimeoutError) as err:
                raise CainiaoConnectionError("连接淘宝扫码登录服务失败") from err
            if status == 429:
                raise CainiaoRateLimitError("淘宝登录请求频繁")
            if status not in {301, 302, 303, 307, 308} or not location:
                return status, raw, current
            if redirect_index >= redirects:
                return status, raw, current
            target = urljoin(current, location)
            if optional_redirect and not self._allowed(target):
                return status, raw, current
            current = target
            if status in {301, 302, 303}:
                current_method = "GET"
                current_data = None
        raise CainiaoResponseError("淘宝登录跳转次数过多")

    @staticmethod
    def _json(raw: bytes, context: str) -> dict[str, Any]:
        try:
            value = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as err:
            raise CainiaoResponseError(f"{context}未返回 JSON") from err
        if not isinstance(value, dict):
            raise CainiaoResponseError(f"{context}响应结构无效")
        return value

    def _clear_challenge(self) -> None:
        self._confirmation = None
        self._cookies.clear()
        self._code_content = self._t = self._ck = ""
        self._csrf = self._umid = ""

    async def async_start(self) -> QrState:
        """Confirm the code is unused before displaying it. Retry one expired code."""
        ready = False
        expired_content = ""
        try:
            for attempt in range(2):
                self._clear_challenge()
                await self._generate()
                status, _ = await self._query_status()
                if status == "NEW":
                    if self._code_content == expired_content:
                        raise TaobaoQrRepeated()
                    ready = True
                    return QrState(self._code_content, status)
                if status != "EXPIRED" or attempt:
                    break
                expired_content = self._code_content
            raise TaobaoQrUnavailable("淘宝未返回待扫码的新二维码")
        finally:
            if not ready:
                self._clear_challenge()

    async def _generate(self) -> None:
        login_url = (
            f"{_TAOBAO_LOGIN}/havanaone/login/login.htm"
            f"?bizName=taobao&f=top&redirectURL={quote(_RETURN_URL, safe='')}"
        )
        status, raw, _final = await self._request("GET", login_url, redirects=3)
        if status != 200:
            raise CainiaoConnectionError(f"淘宝登录页 HTTP {status}")
        text = raw.decode("utf-8", errors="replace")
        csrf = re.search(r'"_csrf"\s*:\s*"([^"]+)"', text)
        umid = re.search(r'"umidToken"\s*:\s*"([^"]+)"', text)
        self._csrf = csrf.group(1) if csrf else ""
        self._umid = umid.group(1) if umid else ""

        status, raw, _final = await self._request(
            "GET",
            f"{_TAOBAO_LOGIN}/havanaone/loginLegacy/qrCode/generate.do",
            params={
                "bizEntrance": "taobao_pc",
                "bizName": "taobao",
                "hitRSA2048Gray": "true",
                "_csrf": self._csrf,
                "umidToken": self._umid,
                "lang": "zh_CN",
                "returnUrl": _RETURN_URL,
                "umidTag": "NOT_INIT",
            },
            referer=login_url,
        )
        if status != 200:
            raise CainiaoConnectionError(f"淘宝二维码接口 HTTP {status}")
        payload = self._json(raw, "淘宝二维码接口")
        content = payload.get("content")
        qr_data = content.get("data") if isinstance(content, dict) else None
        if payload.get("hasError") or not isinstance(qr_data, dict):
            raise CainiaoResponseError("淘宝二维码接口返回失败")
        self._t = str(qr_data.get("t") or "")
        self._ck = str(qr_data.get("ck") or "")
        self._code_content = str(qr_data.get("codeContent") or "")
        if not self._t or not self._ck or not self._code_content:
            raise CainiaoResponseError("淘宝二维码响应缺少必要字段")
        if not self._allowed(self._code_content):
            raise CainiaoResponseError("淘宝二维码内容不是受信任的官方地址")
        self._created_at = time.monotonic()

    async def _finish_redirects(self, data: dict[str, Any]) -> None:
        urls = data.get("asyncUrls")
        if isinstance(urls, list):
            for value in urls[:8]:
                if isinstance(value, str) and value:
                    target = urljoin(_TAOBAO_LOGIN, value)
                    if not self._allowed(target):
                        continue
                    try:
                        await self._request(
                            "GET",
                            target,
                            referer=_TAOBAO_LOGIN + "/",
                            redirects=3,
                            optional_redirect=True,
                        )
                    except (CainiaoConnectionError, CainiaoResponseError):
                        _LOGGER.debug("An optional Taobao login hop did not complete")
        main_url = data.get("iframeRedirectUrl")
        if isinstance(main_url, str) and main_url:
            target = urljoin(_TAOBAO_LOGIN, main_url)
            if not self._allowed(target):
                return
            _status, _raw, final = await self._request(
                "GET",
                target,
                referer=_TAOBAO_LOGIN + "/",
                redirects=4,
                optional_redirect=True,
            )
            if "login_unusual" in urlparse(final).path.casefold():
                raise CainiaoVerificationRequired("淘宝要求在官方页面完成额外安全验证")

    async def async_check(self) -> QrState:
        """Poll once and finalize cookies after mobile confirmation."""

        if self._confirmation is not None:
            return self._confirmation
        if not self._t or not self._ck or not self._code_content:
            raise CainiaoAuthError("尚未生成淘宝登录二维码")
        if time.monotonic() - self._created_at > 180:
            # No request was made. Only the platform can report EXPIRED.
            return QrState(self._code_content, "LOCAL_TIMEOUT")
        qr_status, query_data = await self._query_status()
        if qr_status == "CONFIRMED":
            await self._finish_redirects(query_data)
            if not self.cookie_header:
                raise CainiaoAuthError("淘宝扫码成功但未获得登录会话")
            self._confirmation = QrState(self._code_content, qr_status)
            return self._confirmation
        return QrState(self._code_content, qr_status)

    async def _query_status(self) -> tuple[str, dict[str, Any]]:
        """Read the status without completing a login or following redirects."""
        status, raw, _final = await self._request(
            "POST",
            f"{_TAOBAO_LOGIN}/havanaone/loginLegacy/qrCode/query.do",
            params={"bizEntrance": "taobao_pc", "bizName": "taobao"},
            data={
                "t": self._t,
                "ck": self._ck,
                "ua": "",
                "hitRSA2048Gray": "true",
                "bizEntrance": "taobao_pc",
                "bizName": "taobao",
                "renderRefer": "https://www.taobao.com/",
                "_csrf": self._csrf,
                "lang": "zh_CN",
                "umidToken": self._umid,
                "umidTag": "NOT_INIT",
                "navLanguage": "zh-CN",
                "navUserAgent": _USER_AGENT,
                "navPlatform": "Win32",
                "isIframe": "false",
                "banThirdPartyCookie": "true",
                "documentReferer": "https://www.taobao.com/",
                "defaultView": "sms",
                "deviceId": "",
            },
            referer=_TAOBAO_LOGIN + "/",
        )
        if status != 200:
            raise CainiaoConnectionError(f"淘宝扫码状态接口 HTTP {status}")
        payload = self._json(raw, "淘宝扫码状态接口")
        content = payload.get("content")
        query_data = content.get("data") if isinstance(content, dict) else None
        if not isinstance(query_data, dict):
            raise CainiaoResponseError("淘宝扫码状态接口返回失败")
        qr_status = str(query_data.get("qrCodeStatus") or "ERROR").strip().upper()
        if str(query_data.get("iframeRedirect")).lower() in {"true", "1"}:
            raise CainiaoVerificationRequired("淘宝要求在官方页面完成额外安全验证")
        if payload.get("hasError") and qr_status not in {"EXPIRED", "CANCELED", "CANCELLED"}:
            raise CainiaoResponseError("淘宝扫码状态接口返回失败")
        if qr_status == "CANCELLED":
            qr_status = "CANCELED"
        return qr_status, query_data
