"""Multi-platform parcel providers for GuoTrace.

The protocol shapes are derived from the GPL-3.0-only ParcelHelper sources.
Every client is account-scoped and only uses credentials supplied by the user.
"""

from __future__ import annotations

import asyncio
import base64
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from hashlib import md5, sha1, sha256
from html import unescape
from html.parser import HTMLParser
from http.cookies import CookieError, SimpleCookie
import json
import logging
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Any, Protocol
from urllib.parse import parse_qs, unquote, urlparse
import uuid

from aiohttp import ClientError, ClientSession, ClientTimeout
from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.asymmetric import padding as asymmetric_padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.serialization import load_der_public_key

from .api import (
    CainiaoAuthError,
    CainiaoClient,
    CainiaoConnectionError,
    CainiaoError,
    CainiaoRateLimitError,
    CainiaoResponseError,
    CainiaoSessionExpired,
    CainiaoVerificationRequired,
    _cainiao_time,
    _find_image,
    _first,
    _list,
    _mapping,
    _pickup_code,
    _shipment_hints,
    _pickup_withheld,
    _station_fields,
    cookie_identity,
    format_cookie_header,
    parse_cookie_header,
)
from .const import (
    CONF_ACCESS_TOKEN,
    CONF_COOKIE,
    CONF_PHONE,
    CONF_PHONE_NUMBERS,
    CONF_SERVICE_TOKEN,
    CONF_USER_ID,
    DEFAULT_USER_AGENT,
    PLATFORM_CAINIAO,
    PLATFORM_FENGCHAO,
    PLATFORM_JD,
    PLATFORM_PDD,
    PLATFORM_TAOBAO,
    PLATFORM_XIAOMI,
    PROVIDERS,
)
from .models import (
    COMPLETED_STATUSES, PICKUP_LABEL, DetailRotation, Parcel, ParcelSnapshot, ParcelStatus, TrackingEvent,
    _parse_event_time, newest_event, normalize_status,
)
from .web_login import LOGIN_PAGES, SessionImportError, validate_jd_hk_pair

_LOGGER = logging.getLogger(__name__)

_MAIL_RE = re.compile(r"^[A-Za-z0-9-]{8,48}$")
_PHONE_RE = re.compile(r"^1\d{10}$")
_SMS_RE = re.compile(r"^\d{4,8}$")
_TRACKING_KEYS = (
    "mailNo",
    "mail_no",
    "trackingNumber",
    "tracking_number",
    "waybillNo",
    "waybillCode",
    "carriageId",
    "expressNo",
    "logisticsNo",
    "shippingNo",
)


@dataclass(slots=True, frozen=True)
class ProviderValidation:
    """A validated provider account and normalized credentials."""

    account_id: str
    account_hint: str
    credentials: dict[str, Any]


@dataclass(slots=True)
class FengchaoChallenge:
    """Short-lived Fengchao SMS challenge kept only in the config flow."""

    phone: str
    public_key: str
    timestamp: str
    client_ip: str
    request_code: str
    created_at: datetime


class ParcelProvider(Protocol):
    """Shape shared by all provider clients."""

    account_id: str
    account_hint: str
    platform: str

    @property
    def credential_updates(self) -> dict[str, Any]: ...

    async def async_validate(self) -> ProviderValidation: ...

    async def async_timeline(self, tracking: str) -> list[TrackingEvent] | None: ...

    async def async_refresh_parcel(self, parcel: Parcel) -> bool: ...

    async def async_fetch_snapshot(
        self,
        account_name: str,
        *,
        detail_limit: int,
    ) -> ParcelSnapshot: ...


def provider_name(platform: str) -> str:
    """Return a localized display name for a provider key."""

    return PROVIDERS.get(platform, {}).get("name", platform)


def _opaque_account_id(platform: str, material: str) -> str:
    return f"{platform}-{sha256(material.encode()).hexdigest()[:24]}"


def web_account_id(platform: str, credentials: Any) -> str:
    """Prefer the same stable identity for new sessions on the same site."""
    cookies = parse_cookie_header(str(credentials.get(CONF_COOKIE, "")))
    if platform == PLATFORM_JD:
        pin = (cookies.get("pt_pin") if cookies.get("pt_key") else "") or cookies.get("pin")
        if pin:
            return _opaque_account_id(platform, "pin=" + unquote(pin))
    elif platform == PLATFORM_PDD:
        uid = cookies.get("pdd_user_id") or cookies.get("pdduid")
        if uid:
            return _opaque_account_id(platform, "uid=" + uid)
        token = credentials.get(CONF_ACCESS_TOKEN) or cookies.get("PDDAccessToken")
        if token:
            return _opaque_account_id(platform, str(token))
    return ""


def _cookie_account(platform: str, cookie: str) -> tuple[str, str]:
    original_id, hint = cookie_identity(cookie)
    return _opaque_account_id(platform, original_id), hint.replace("菜鸟账号", provider_name(platform) + "账号")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _valid_tracking(value: str) -> bool:
    return bool(_MAIL_RE.fullmatch(value) and any(character.isdigit() for character in value))


def _snapshot(
    platform: str,
    account_id: str,
    account_name: str,
    parcels: list[Parcel],
    *,
    partial: bool = False,
    warning: str = "",
) -> ParcelSnapshot:
    return ParcelSnapshot(
        account_id=account_id,
        account_name=account_name,
        parcels=parcels,
        updated_at=_now(),
        platform=platform,
        partial=partial,
        warning=warning,
    )


def _embedded_timeline(row: dict[str, Any], *, accept=None) -> list[TrackingEvent]:
    """Read explicit logistics arrays on this shipment, never unrelated order text."""
    for part in (row, _mapping(row.get("shipping")), _mapping(row.get("logistics"))):
        for key in ("traces", "traceList", "trackList", "logisticsTraceList", "trackingEvents",
                    "trace_list", "track_list", "logistics_trace_list", "tracking_events"):
            events = []
            for event in _list(part.get(key))[:100]:
                if accept and not accept(part, event):
                    continue
                text = _first(event, ("info", "desc", "content", "context", "text", "trackInfo", "track_info"))
                if text:
                    events.append(TrackingEvent(
                        time=_first(event, ("time", "ftime", "timestamp", "operateTime", "msgTime",
                                            "operate_time", "msg_time")),
                        text=text,
                        location=_first(event, ("cityName", "city_name", "city", "location", "address")),
                    ))
            if events:
                return events
    return []


class StationServiceUnavailable(CainiaoConnectionError):
    """The PDD station feed failed independently of the normal shopping order page."""


def _check_pdd_login(payload: dict[str, Any]) -> None:
    """The station API can carry the same business error on HTTP 424 and 200."""
    code = str(payload.get("error_code", ""))
    if code == "54001":
        raise CainiaoVerificationRequired("请在拼多多完成官方验证")
    if code == "40001":
        raise CainiaoSessionExpired("拼多多登录已失效，请在原账号重新认证")


class BaseProvider:
    """Small shared base for account-scoped provider clients."""

    platform = ""

    def __init__(self, session: ClientSession) -> None:
        self._session = session
        self.rotation = DetailRotation()

    @property
    def credential_updates(self) -> dict[str, Any]:
        return {}

    async def async_timeline(self, tracking: str) -> list[TrackingEvent] | None:
        """None means the platform has no separate lookup for this shipment."""
        return None

    async def async_refresh_parcel(self, parcel: Parcel) -> bool:
        """Update from this account's waybill endpoint when the provider has one."""
        parcel.timeline = await self.async_timeline(parcel.tracking_number) or []
        if not parcel.timeline:
            return False
        parcel.refresh_status()
        return True

    async def _request_json(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
        json_body: Any = None,
        data: Any = None,
        allow_redirects: bool = False,
    ) -> tuple[dict[str, Any], Any]:
        try:
            async with self._session.request(
                method,
                url,
                headers=headers,
                params=params,
                json=json_body,
                data=data,
                allow_redirects=allow_redirects,
            ) as response:
                raw = await response.read()
                if len(raw) > 8 * 1024 * 1024:
                    raise CainiaoResponseError("响应超过大小限制")
                if response.status == 403:
                    raise CainiaoVerificationRequired(f"请在{provider_name(self.platform)}官网确认访问")
                if response.status == 401:
                    raise CainiaoAuthError(f"{provider_name(self.platform)}会话失效或需要官方验证")
                if (response.status == 424 and self.platform == PLATFORM_PDD
                        and urlparse(url).path == "/api/express_trackbox/station/package"):
                    try:
                        failure = json.loads(raw.decode("utf-8"))
                    except (ValueError, RecursionError):
                        failure = None
                    if isinstance(failure, dict) and failure.get("success") is not True:
                        _check_pdd_login(failure)
                    raise StationServiceUnavailable("拼多多驿站接口暂不可用（HTTP 424）")
                if response.status == 429:
                    raise CainiaoRateLimitError(f"{provider_name(self.platform)}访问频繁，请稍后再试")
                if response.status < 200 or response.status >= 300:
                    raise CainiaoConnectionError(f"{provider_name(self.platform)}接口 HTTP {response.status}")
                try:
                    payload = json.loads(raw.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError) as err:
                    raise CainiaoResponseError(f"{provider_name(self.platform)}接口未返回 JSON") from err
                if not isinstance(payload, dict):
                    raise CainiaoResponseError(f"{provider_name(self.platform)}接口响应结构无效")
                return payload, response.headers
        except CainiaoError:
            raise
        except (ClientError, TimeoutError) as err:
            raise CainiaoConnectionError(f"连接{provider_name(self.platform)}失败") from err


@dataclass(frozen=True, slots=True, repr=False)
class _OrderLookup:
    """Private PDD query parameters, never part of a parcel or HA storage."""

    tracking: str
    order_sn: str
    source_type: int | None

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> _OrderLookup | None:
        tracking = _first(row, ("trackingNumber", "tracking_number", "mailNo", "mail_no"))
        if not _valid_tracking(tracking):
            return None
        # Only extract parameters. Never follow a link from the response.
        jump = _first(row, ("jump_url", "jumpUrl"))
        try:
            params = parse_qs(urlparse(jump).query, max_num_fields=64) if jump else {}
        except ValueError:
            params = {}
        sn = _first(row, ("orderSn", "order_sn")) or params.get("order_sn", [""])[0]
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", sn) or sn.lower() in {
            "0", "-1", "null", "none", "undefined", tracking.lower(),
        }:
            return None
        kind = _first(row, ("sourceType", "source_type")) or params.get("source_type", [""])[0]
        source = int(kind) if re.fullmatch(r"[0-9]{1,9}", kind) else None
        return cls(tracking.upper(), sn, source or None)


class AccountMismatch(CainiaoAuthError):
    """A provider reported a different identity for the configured session."""


def _session_replacement(
    headers: Any, key: str, identities: dict[str, str], domains: set[str],
    label: str, *, single_host: bool = False,
) -> str | None:
    """Validate an explicit first-party replacement for an existing account."""
    if not headers:
        return None
    if hasattr(headers, "getall"):
        lines = headers.getall("Set-Cookie", [])
    else:
        lines = [headers.get("Set-Cookie", "")]
    replacement = None
    for line in lines:
        name = line.partition("=")[0].strip()
        if ((name != key and name not in identities) or len(line) > 8192
                or re.search(r";\s*Partitioned\b|[\r\n\x00]", line, re.I)):
            continue
        parsed = SimpleCookie()
        try:
            # Chromium may add Priority, which SimpleCookie otherwise parses
            # as a second cookie. Ignore only that attribute, not scope flags.
            parsed.load(re.sub(r";[ \t]*Priority=(?:High|Medium|Low)[ \t]*(?=;|$)", "", line, flags=re.I))
        except CookieError:
            continue
        item = parsed.get(name)
        if not item or len(parsed) != 1:
            continue
        domain = item["domain"].lower().removeprefix(".")
        if domain and domain not in domains:
            continue
        value = item.value
        if name != key:
            if value and unquote(value) != unquote(identities[name]):
                raise AccountMismatch(f"{label}返回的账号不一致，请使用原账号重新认证")
            continue
        # Never replay host-only cookies on a sibling domain.
        if (not domain and not single_host) or item["path"] != "/":
            continue
        try:
            if item["max-age"]:
                expired = int(item["max-age"]) <= 0
            elif item["expires"]:
                expiry = parsedate_to_datetime(item["expires"])
                expired = expiry <= datetime.now(timezone.utc)
            else:
                expired = False
        except (TypeError, ValueError, OverflowError):
            continue
        if expired or not value or value.lower() in {"deleted", "null"}:
            raise CainiaoAuthError(f"{label}已结束登录，请重新认证")
        # RFC 6265 cookie-octet. Reject separators, controls and injection.
        if len(value) > 4096 or not re.fullmatch(r"[\x21\x23-\x2b\x2d-\x3a\x3c-\x5b\x5d-\x7e]+", value):
            continue
        if replacement is not None and replacement != value:
            raise CainiaoResponseError(f"{label}返回了冲突的登录更新")
        replacement = value
    return replacement


def _pdd_ticket(value: str, tracking: str, order: str = "") -> str:
    """Keep only a single explicit ticket. Some feeds prepend the localized label."""
    text = re.sub("^" + PICKUP_LABEL, "", value.strip())
    code = _pickup_code(text.replace("－", "-"), tracking)
    clean = code.replace("-", "").upper()
    if (not re.fullmatch(r"[A-Za-z0-9]{1,8}(?:-[A-Za-z0-9]{1,8}){0,3}", code)
            or not 3 <= len(clean) <= 12 or not any(ch.isdigit() for ch in clean)
            or (clean.isdigit() and len(clean) > 8)
            or clean in {tracking.upper().replace("-", ""), order.upper().replace("-", "")}):
        return ""
    return code


_PDD_NUMBERS = _TRACKING_KEYS + ("waybill_no", "waybill_code", "express_no", "logistics_no", "shipping_no")


def _matches_order(row: dict, ref: _OrderLookup) -> bool:
    return (all(num.upper() == ref.tracking for k in _PDD_NUMBERS if (num := _first(row, (k,))))
            and (not ref.order_sn or all(sn == ref.order_sn for k in ("orderSn", "order_sn")
                                         if (sn := _first(row, (k,))))))


def _pdd_hints(row: dict, tracking: str) -> dict:
    ref = _OrderLookup(tracking.upper(), _first(row, ("orderSn", "order_sn")), None)
    if not _matches_order(row, ref):
        return {}
    parts = (row, _mapping(row.get("shipping")), _mapping(row.get("logistics")))
    return _shipment_hints(*(part for part in parts if _matches_order(part, ref)))


def _pdd_timeline(row: dict, tracking: str, order: str = "", *, require_number=False) -> list[TrackingEvent]:
    """An outbound parcel and its return share an order, not a waybill."""
    ref = _OrderLookup(tracking.upper(), order or _first(row, ("orderSn", "order_sn")), None)
    if not _matches_order(row, ref):
        return []

    def accept(part, event):
        # A number on a sibling object cannot vouch for the current trace array.
        if not _matches_order(part, ref) or not _matches_order(event, ref):
            return False
        return not require_number or any(_first(obj, _PDD_NUMBERS) for obj in (row, part, event))

    return _embedded_timeline(row, accept=accept)


class PinduoduoClient(BaseProvider):
    """Merge the PDD pickup feed with the buyer's own rendered orders."""

    platform = PLATFORM_PDD
    _base = "https://api.pinduoduo.com"
    _referer = "https://m.pinduoduo.net/mdkd/package?tab=ID_CODE"

    def __init__(self, session: ClientSession, data: dict[str, Any]) -> None:
        super().__init__(session)
        self._cookie = str(data.get(CONF_COOKIE, "")).strip()
        cookies = parse_cookie_header(self._cookie)
        self._token = str(data.get(CONF_ACCESS_TOKEN, "")).strip() or cookies.get("PDDAccessToken", "")
        # The order page and the pickup API live on different registrable domains.
        self._order_token = cookies.get("PDDAccessToken") or self._token
        self._station_expired = False
        if not self._token:
            raise CainiaoAuthError("未找到拼多多 PDDAccessToken")
        self.account_id = web_account_id(self.platform, data)
        self.account_hint = "拼多多账号"
        self._uid = cookies.get("pdd_user_id") or cookies.get("pdduid")
        self._recent: dict[str, Parcel | dict[str, str]] = {}
        self._recent_ok = self.needs_history = False
        self._history: dict[str, Parcel | dict[str, str]] = {}
        self._lookups: dict[str, _OrderLookup] = {}
        self._history_lookups: dict[str, _OrderLookup] = {}
        self._awaiting: dict[str, _OrderLookup] = {}
        self.history_pages = 0
        self.history_state = "idle"

    @property
    def credential_updates(self) -> dict[str, Any]:
        return {CONF_ACCESS_TOKEN: self._token, CONF_COOKIE: self._cookie}

    async def _call(self, path: str, body: dict[str, Any] | None) -> dict[str, Any]:
        if self._station_expired:
            raise CainiaoSessionExpired("拼多多驿站登录已失效，请在原账号重新配置")
        headers = {
            "AccessToken": self._token,
            "Referer": self._referer,
            "User-Agent": DEFAULT_USER_AGENT,
            "Accept": "application/json",
            "Content-Type": "application/json;charset=UTF-8",
        }
        if self._cookie:
            cookies = parse_cookie_header(self._cookie)
            if "PDDAccessToken" in cookies:
                cookies["PDDAccessToken"] = self._token
            headers["Cookie"] = format_cookie_header(cookies)
        sent_token = self._token
        payload, _headers = await self._request_json(
            "POST" if body is not None else "GET",
            self._base + path,
            headers=headers,
            json_body=body,
        )
        _check_pdd_login(payload)
        code = str(payload.get("error_code", ""))
        if code not in {"", "0", "1000000"}:
            raise CainiaoResponseError(f"拼多多接口业务错误：{code[:30]}")
        if self._uid and self._token == sent_token and payload.get("success") is True:
            self._token = _session_replacement(
                _headers, "PDDAccessToken", dict.fromkeys(("pdd_user_id", "pdduid"), self._uid),
                {"api.pinduoduo.com", "pinduoduo.com"}, "拼多多", single_host=True,
            ) or self._token
        return payload

    async def async_validate(self) -> ProviderValidation:
        await self.async_fetch_snapshot("拼多多账号", detail_limit=0)
        return ProviderValidation(
            self.account_id,
            self.account_hint,
            {CONF_ACCESS_TOKEN: self._token, CONF_COOKIE: self._cookie},
        )

    async def async_timeline(self, tracking: str) -> list[TrackingEvent]:
        return await self._detail(tracking, self._lookups.get(tracking.upper()))

    @staticmethod
    def _trace_events(payload: dict, tracking: str, ref: _OrderLookup | None) -> list[TrackingEvent]:
        data, result = _mapping(payload.get("data")), _mapping(payload.get("result"))
        # A verified outer waybill covers its nested data, never a sibling branch.
        root_number = bool(_first(payload, _PDD_NUMBERS))
        sections = ((payload, False), (data, root_number), (result, root_number),
                    (_mapping(data.get("result")), root_number or bool(_first(data, _PDD_NUMBERS))),
                    (_mapping(result.get("data")), root_number or bool(_first(result, _PDD_NUMBERS))))
        expected = ref or _OrderLookup(tracking.upper(), "", None)
        if expected.tracking != tracking.upper():
            return []
        for section, _ in sections:
            for part in (section, _mapping(section.get("shipping")), _mapping(section.get("logistics"))):
                if not _matches_order(part, expected):
                    raise CainiaoResponseError("拼多多返回的订单或运单与请求不一致")
        for section, parent_number in sections:
            events = _pdd_timeline(section, tracking, expected.order_sn,
                                   require_number=ref is not None and not parent_number)
            if events:
                return events
        return []

    async def _detail(self, tracking: str, ref: _OrderLookup | None = None,
                      parcel: Parcel | None = None) -> list[TrackingEvent]:
        """Keep the working waybill path and retry missing data by owner order."""
        if not _valid_tracking(tracking):
            return []
        try:
            payload = await self._call(
                f"/api/express/shipping/track?tracking_number={tracking}&entry_source=9", None
            )
        except CainiaoResponseError:
            if not ref:
                raise
        else:
            events = self._trace_events(payload, tracking, None)
            if events:
                self._apply_forecast(parcel, payload)
            if events or not ref:
                return events
        if ref.tracking != tracking.upper():
            return []
        payload = await self._call("/api/express/dsd/trackbox/shipping/track", {
            "order_sn": ref.order_sn, "source_type": ref.source_type,
            "query_type": 1, "entry_source": None,
        })
        events = self._trace_events(payload, tracking, ref)
        if events:
            self._apply_forecast(parcel, payload)
        return events

    @staticmethod
    def _apply_forecast(parcel: Parcel | None, payload: dict) -> None:
        if parcel is None:
            return
        for section in (payload, _mapping(payload.get("data")), _mapping(payload.get("result"))):
            hints = _pdd_hints(section, parcel.tracking_number)
            for key, value in hints.items():
                if value:
                    setattr(parcel, key, value)

    def _index_orders(
        self, rows: list[dict[str, Any]], account_name: str,
    ) -> dict[str, Parcel | dict[str, str]]:
        """Reduce one account's records to display data and opaque order keys."""
        result: dict[str, Parcel | dict[str, str]] = {}
        for row in rows:
            key = self._order_key(row)
            if not key:
                continue
            shipped: list[Parcel] = []
            self._merge_orders(shipped, [row], account_name)
            if shipped:
                result[key] = shipped[0]
            elif not isinstance(result.get(key), Parcel):
                pending = self._pending_order(row)
                if pending:
                    result[key] = pending
                    continue
                goods = _list(row.get("orderGoods")) or _list(row.get("order_goods"))
                product = goods[0] if goods else {}
                prompt = _first(row, ("orderStatusPrompt", "order_status_prompt", "statusDesc"))
                status = next((s for s in (
                    "已取消", "交易关闭", "已关闭", "换货/补寄成功", "换货／补寄成功", "换货成功", "补寄成功",
                    "退款成功", "已退款", "退款中", "退款", "待付款",
                    "待支付", "拼单中", "交易成功", "已完成", "已评价", "待评价", "已收货", "待收货",
                ) if s in prompt), "暂无运单号")
                result[key] = {
                    "order_key": key, "source": self.platform, "kind": "order",
                    "title": _first(product, ("goodsName", "goods_name")) or "拼多多订单",
                    "image_url": _find_image(product), "status": status,
                    "date": _cainiao_time(row, ("orderTime", "order_time", "createTime", "create_time")),
                }
        return result

    def read_history(self, account_name: str, stop) -> tuple[str, int, dict, dict]:
        """Blocking reader for a background task. Never pass a caller-supplied URL."""
        result = _render_orders("pdd", {"uid": self._uid, "token": self._order_token}, stop=stop)
        state = result.get("state", "interrupted")
        if state not in ("complete", "repeated", "interrupted"):
            return state, 0, {}, {}
        rows = _list(result.get("rows"))
        index = self._index_orders(rows, account_name)
        if len(index) != len(rows) or not index:
            state = "interrupted"
        refs = {self._order_key(row): ref for row in rows if (ref := _OrderLookup.from_row(row))}
        return state, int(result.get("pages", 0)), index, refs

    def accept_history(self, state: str, pages: int, records: dict, refs: dict | None = None) -> None:
        """Replace complete history, but do not lose previous pages after a stall."""
        self.history_state = state
        self.history_pages = pages
        if state in ("complete", "mismatch", "login", "check", "redirect"):
            self._history.clear()
            self._history_lookups.clear()
        for key in records:
            self._history_lookups.pop(key, None)
        self._history_lookups.update(refs or {})
        self._history.update(records)

    def with_history(self, fresh: ParcelSnapshot) -> ParcelSnapshot:
        """Keep recent statuses, station pickup codes and per-account order ownership."""
        if not self._uid or not self._recent_ok:
            return fresh
        state = self.history_state
        if state == "idle" and not self.needs_history:
            return fresh
        if state == "idle" or state == "running":
            state = "running"
        records = {**self._history, **self._recent}
        parcels = list(fresh.parcels)
        seen = {item.tracking_number.upper() for item in parcels}
        self._lookups = {k: ref for k, ref in self._lookups.items() if k in seen}
        untracked = []
        for order in records.values():
            if isinstance(order, Parcel):
                key = order.tracking_number.upper()
                ref = self._history_lookups.get(order.order_key)
                if ref and ref.tracking == key:
                    self._lookups.setdefault(key, ref)
                if key not in seen:
                    seen.add(key)
                    parcels.append(replace(order))
            else:
                untracked.append(order)
        untracked.sort(key=lambda row: row["date"], reverse=True)
        pending = sum(order["kind"] == "pending_shipment" for order in untracked)
        summary = {
            "visible": len(records), "without_tracking": len(untracked), "pending": pending,
            "history_pages": self.history_pages, "history_complete": int(state == "complete"),
            "history_loading": int(state == "running"),
        }
        warning = ""
        if state == "unsupported":
            warning = "当前 HA 环境无法使用 Chromium 翻页，拼多多仍可读取近期订单。"
        elif state in ("login", "check", "mismatch", "redirect"):
            state = "verify"
            warning = "拼多多未能确认历史订单页账号，请在官网核对登录和验证状态。"
        elif state not in ("running", "complete"):
            state = "retry"
            warning = "拼多多历史订单加载中断，保留已读取的记录，稍后重试。"
        return replace(
            fresh, parcels=parcels, untracked_orders=untracked, order_summary=summary,
            pdd_history_state=state,
            partial=fresh.partial or bool(warning),
            warning=" ".join(filter(None, (fresh.warning, warning))),
        )

    async def _orders(self, tab: int) -> list[dict[str, Any]]:
        """Read embedded JSON, without evaluating scripts or using pasted URLs."""
        cookies = parse_cookie_header(self._cookie)
        uid = cookies.get("pdd_user_id") or cookies.get("pdduid")
        if not uid:
            return []
        sent_token = self._order_token
        header = f"PDDAccessToken={sent_token}; pdd_user_id={uid}"
        url = LOGIN_PAGES[PLATFORM_PDD] + (f"?type={tab}" if tab in (2, 3) else "")
        try:
            async with self._session.get(
                url, headers={"Cookie": header, "User-Agent": DEFAULT_USER_AGENT},
                allow_redirects=False, timeout=ClientTimeout(total=12),
            ) as response:
                if response.status != 200:
                    raise CainiaoResponseError("拼多多订单页暂时无法读取")
                raw = bytearray()
                async for chunk in response.content.iter_chunked(65536):
                    raw.extend(chunk)
                    if len(raw) > 8 * 1024 * 1024:
                        raise CainiaoResponseError("拼多多订单页超出大小限制")
        except (ClientError, TimeoutError) as err:
            raise CainiaoConnectionError("拼多多订单页连接失败") from err
        rows = self._order_rows(raw.decode("utf-8", errors="replace"), uid, tab)
        if self._order_token == sent_token:
            replacement = _session_replacement(
                getattr(response, "headers", None), "PDDAccessToken",
                dict.fromkeys(("pdd_user_id", "pdduid"), uid),
                {"mobile.yangkeduo.com", "yangkeduo.com"}, "拼多多", single_host=True,
            )
            if replacement:
                self._order_token = cookies["PDDAccessToken"] = replacement
                self._cookie = format_cookie_header(cookies)
        return rows

    @staticmethod
    def _order_rows(html: str, uid: str, tab: int) -> list[dict[str, Any]]:
        marker = re.search(r"\b(?:window\.)?rawData\s*=\s*(?=\{)", html)
        if marker:
            try:
                model, _ = json.JSONDecoder().raw_decode(html, marker.end())
            except (ValueError, RecursionError) as err:
                raise CainiaoResponseError("拼多多订单数据无法解析") from err
            store = _mapping(_mapping(model).get("ordersStore"))
            if store.get("uid") and str(store["uid"]) != uid:
                raise CainiaoAuthError("拼多多订单页与导入的账号不匹配")
            rows = store.get("orders")
            if (str(store.get("uid")) == uid and str(store.get("currentType")) == str(tab)
                    and isinstance(rows, list) and all(isinstance(row, dict) for row in rows)):
                return rows
        raise CainiaoResponseError("拼多多订单页没有有效列表")

    def _order_key(self, row: dict[str, Any]) -> str:
        """Link order and shipment without exporting an order number."""
        sn = _first(row, ("orderSn", "order_sn"))
        if sn.lower() in {"", "0", "-1", "null", "none", "undefined"}:
            return ""
        return sha256(f"pdd-order:{self.account_id}:{sn}".encode()).hexdigest()

    def _pending_order(self, row: dict[str, Any]) -> dict[str, str] | None:
        key = self._order_key(row)
        prompt = _first(row, ("orderStatusPrompt", "order_status_prompt", "statusDesc"))
        tracking = _first(row, ("trackingNumber", "tracking_number", "mailNo"))
        if (
            not key
            or not any(s in prompt for s in ("待发货", "等待发货", "等待商家发货", "等待卖家发货"))
            or any(s in prompt for s in ("退款", "取消", "关闭", "待付", "待支付", "已发货", "售后", "拼单中"))
            or _first(row, ("payStatus", "pay_status")) not in {"", "2"}
            or _first(row, ("shippingStatus", "shipping_status")) not in {"", "0"}
            or _first(row, ("shippingTime", "shipping_time")) not in {"", "0", "-1"}
            or (_valid_tracking(tracking) and tracking != _first(row, ("orderSn", "order_sn")))
        ):
            return None
        goods = _list(row.get("orderGoods")) or _list(row.get("order_goods"))
        product = goods[0] if goods else {}
        title = _first(product, ("goodsName", "goods_name")) or "待发货订单"
        return {
            "order_key": key,
            "kind": "pending_shipment",
            "title": f"{title} 等 {len(goods)} 种商品" if len(goods) > 1 else title,
            "image_url": _find_image(product),
            "date": _cainiao_time(row, ("orderTime", "order_time", "createTime", "create_time")),
            "source": self.platform,
            "status": "拼单成功，待发货" if "拼单成功" in prompt else "待发货",
        }

    def _merge_orders(self, parcels: list[Parcel], rows: list[dict[str, Any]], account_name: str) -> None:
        index = {parcel.tracking_number.upper(): parcel for parcel in parcels}
        for row in rows:
            tracking = _first(row, ("trackingNumber", "tracking_number", "mailNo"))
            if not _valid_tracking(tracking) or tracking == _first(row, ("orderSn", "order_sn")):
                continue
            key = tracking.upper()
            item = index.get(key)
            if not item:
                item = Parcel(account_id=self.account_id, account_name=account_name,
                              tracking_number=tracking, source=self.platform, last_seen_at=_now())
                index[key] = item
                parcels.append(item)
            goods = _list(row.get("orderGoods")) or _list(row.get("order_goods"))
            product = goods[0] if goods else {}
            item.order_key = item.order_key or self._order_key(row)
            item.order_time = item.order_time or _cainiao_time(
                row, ("orderTime", "order_time", "createTime", "create_time")
            )
            item.title = item.title or _first(product, ("goodsName", "goods_name"))
            item.image_url = item.image_url or _find_image(product)
            item.carrier = item.carrier or _first(row, ("shippingName", "shipping_name"))
            code, station = _station_fields(row, tracking)
            code = _pdd_ticket(code, tracking, _first(row, ("orderSn", "order_sn")))
            item.pickup_withheld = item.pickup_withheld or _pickup_withheld(row)
            item.pickup_station = item.pickup_station or station
            prompt = _first(row, ("orderStatusPrompt", "order_status_prompt", "statusDesc"))
            received = _first(row, ("receiveTime", "receive_time"))
            sent = _first(row, ("shippingTime", "shipping_time"))
            # Pickup codes and explicit station events take priority over a
            # marketplace transaction state (which can be auto-confirmed).
            if not item.raw_status and not item.pickup_code:
                item.latest_event = item.latest_event or prompt
                if received not in {"", "0", "-1"} and any(
                    term in prompt for term in ("交易成功", "已评价", "待评价", "已收货", "已签收")
                ):
                    item.raw_status = "已签收"
                    item.signed_time = item.latest_time = received
                elif sent not in {"", "0", "-1"} and any(
                    term in prompt for term in ("待收货", "已发货", "运输中")
                ):
                    item.raw_status = "运输中"
                    item.latest_time = sent
                else:
                    item.raw_status = prompt
            item.timeline = item.timeline or _pdd_timeline(row, tracking)
            self._apply_forecast(item, row)
            if item.pickup_withheld:
                item.pickup_code = ""
            elif code and not item.pickup_code and item.raw_status != "已签收":
                item.pickup_code = code
                item.pickup_source = "pdd_order"
            item.refresh_status()

    def _can_read_order(self, parcel: Parcel, ref: _OrderLookup | None) -> bool:
        """An order reference is usable only for this account and this active parcel."""
        return bool(
            ref and self._uid and parcel.account_id == self.account_id and parcel.source == self.platform
            and ref.tracking == parcel.tracking_number.upper()
            and re.fullmatch(r"[0-9]{6,}-?[0-9]{6,}", ref.order_sn)
            and self._order_key({"orderSn": ref.order_sn}) == parcel.order_key
            and parcel.canonical_status in (
                ParcelStatus.IN_TRANSIT, ParcelStatus.OUT_FOR_DELIVERY,
                ParcelStatus.READY_FOR_PICKUP, ParcelStatus.UNKNOWN,
            )
        )

    def can_refresh_order(self, parcel: Parcel) -> bool:
        return self._can_read_order(parcel, self._awaiting.get(parcel.tracking_number.upper()))

    async def async_order_shipment(self, parcel: Parcel, ref: _OrderLookup | None = None) -> Parcel | None:
        """Use the buyer's fixed logistics page. Never follow a URL in an order."""
        manual = ref is None
        ref = ref or self._awaiting.get(parcel.tracking_number.upper())
        if not ref or not self._can_read_order(parcel, ref):
            return None
        url = "https://mobile.yangkeduo.com/goods_express.html"
        headers = {
            "Cookie": f"PDDAccessToken={self._order_token}; pdd_user_id={self._uid}",
            "User-Agent": DEFAULT_USER_AGENT,
            "Referer": LOGIN_PAGES[PLATFORM_PDD],
        }
        try:
            async with self._session.get(
                url, params={"order_sn": ref.order_sn, "tracking_number": ref.tracking},
                headers=headers, allow_redirects=False, timeout=ClientTimeout(total=8),
            ) as response:
                if response.status == 429:
                    raise CainiaoRateLimitError("拼多多访问频繁，请稍后再试")
                if response.status in (401, 403):
                    raise CainiaoVerificationRequired("请在拼多多订单页完成验证")
                if response.status != 200:
                    return None
                raw = bytearray()
                async for chunk in response.content.iter_chunked(65536):
                    raw.extend(chunk)
                    if len(raw) > 4 * 1024 * 1024:
                        return None
        except (ClientError, TimeoutError):
            return None
        updated = self._parse_order_shipment(raw.decode("utf-8", errors="replace"), parcel, ref)
        if updated and self._needs_ticket(updated):
            # Only a current, dated arrival can trigger an order-level cabinet lookup.
            latest = newest_event(updated.timeline)
            if latest and normalize_status("", latest.text) == ParcelStatus.READY_FOR_PICKUP:
                try:
                    await self._complete_cabinet(updated, ref, headers)
                except (ClientError, TimeoutError, ValueError, RecursionError):
                    pass  # Keep already verified shipping data when the optional source is unavailable.
                if manual and self._needs_ticket(updated):
                    try:
                        await self._assistant_tickets([updated], self._awaiting)
                    except CainiaoError:
                        pass
        return updated

    def _parse_order_shipment(self, html: str, parcel: Parcel, ref: _OrderLookup) -> Parcel | None:
        """Only a matching order, waybill and current station scan can supply a ticket."""
        marker = re.search(r"\b(?:window\.)?(?:rawData|__INITIAL_STATE__)\s*=\s*(?=\{)", html)
        if not marker:
            if any(term in html[:6000] for term in ("安全验证", "滑块验证", "人机验证", "访问过于频繁")):
                raise CainiaoVerificationRequired("请在拼多多订单页完成验证")
            return None
        try:
            model, _ = json.JSONDecoder().raw_decode(html, marker.end())
        except (ValueError, RecursionError):
            return None
        store = _mapping(_mapping(model).get("store"))
        trace = _mapping(store.get("traceData"))
        shipping = _mapping(trace.get("shipping"))
        cabinet = _mapping(store.get("cabinetData"))
        if (_first(store, ("orderSn", "order_sn")) != ref.order_sn
                or _first(shipping, _TRACKING_KEYS).upper() != ref.tracking):
            return None
        for part in (store, trace, shipping, cabinet):
            if not _matches_order(part, ref):
                return None
        if _first(store, ("uid",)) not in ("", str(self._uid)):
            return None
        events = _pdd_timeline(shipping, ref.tracking, ref.order_sn)
        latest = newest_event(events)
        if not latest:
            return None
        stamp = _parse_event_time(latest.time)
        known = _parse_event_time(parcel.latest_time)
        if not stamp or (known and stamp < known):
            return None

        withheld = parcel.pickup_withheld or any(_pickup_withheld(part) for part in (store, trace, shipping, cabinet))
        updated = replace(parcel, timeline=events, timeline_source="", pickup_withheld=withheld)
        self._apply_forecast(updated, trace)
        updated.refresh_status()
        if updated.canonical_status != ParcelStatus.READY_FOR_PICKUP or withheld:
            updated.pickup_code = ""
            return updated
        if normalize_status("", latest.text) == ParcelStatus.READY_FOR_PICKUP:
            self._apply_cabinet(updated, cabinet, ref, "pdd_detail")
        return updated

    @staticmethod
    def _needs_ticket(parcel: Parcel) -> bool:
        return (parcel.canonical_status == ParcelStatus.READY_FOR_PICKUP
                and not parcel.pickup_code and not parcel.pickup_withheld)

    @staticmethod
    def _apply_cabinet(parcel: Parcel, cabinet: dict, ref: _OrderLookup, source: str) -> None:
        if not cabinet or not _matches_order(cabinet, ref):
            return
        raw = _first(cabinet, ("code",))
        ticket = _pdd_ticket(raw, ref.tracking, ref.order_sn)
        if (_pickup_withheld(cabinet) or (raw and not ticket)
                or _first(cabinet, ("status",)) not in ("", "3")):
            parcel.pickup_withheld = True
            parcel.pickup_code = ""
            return
        if _first(cabinet, ("status",)) != "3":
            return
        if ticket and not parcel.pickup_withheld:
            parcel.pickup_code = ticket
            parcel.pickup_source = source
        parcel.pickup_station = parcel.pickup_station or _first(cabinet, ("companyName", "stationName"))

    async def _complete_cabinet(self, parcel: Parcel, ref: _OrderLookup, headers: dict) -> None:
        if not self._can_read_order(parcel, ref) or not self._needs_ticket(parcel):
            return
        url = "https://mobile.yangkeduo.com/proxy/api/api/express/cabinet/" + ref.order_sn
        async with self._session.get(
            url, headers=headers, allow_redirects=False, timeout=ClientTimeout(total=5),
        ) as response:
            if response.status == 429:
                raise CainiaoRateLimitError("拼多多访问频繁")
            if response.status in (401, 403):
                raise CainiaoVerificationRequired("请在拼多多完成验证")
            if response.status != 200:
                return
            buf = bytearray()
            async for chunk in response.content.iter_chunked(16384):
                buf.extend(chunk)
                if len(buf) > 256 * 1024:
                    return
        obj = _mapping(json.loads(buf))
        if str(obj.get("error_code")) in ("54001", "40001"):
            raise CainiaoVerificationRequired("请在拼多多完成验证")
        if obj.get("success") is not True or str(obj.get("error_code") or "") not in ("", "0", "1000000"):
            return
        cabinet = _mapping(obj.get("result"))
        if _first(cabinet, ("uid", "user_id")) not in ("", str(self._uid)):
            return
        self._apply_cabinet(parcel, cabinet, ref, "pdd_cabinet")

    async def _assistant_tickets(self, parcels: list[Parcel], awaiting: dict[str, _OrderLookup]) -> None:
        """One bounded lookup for this account. Never import unmatched phone-linked shipments."""
        wanted = {}
        for p in parcels:
            ref = awaiting.get(p.tracking_number.upper())
            if (ref and self._can_read_order(p, ref) and not p.pickup_withheld and not p.pickup_code
                    and (not p.timeline or self._needs_ticket(p))):
                wanted[ref.tracking] = (p, ref)
        if not wanted:
            return
        payload = await self._call("/api/express_trackbox/list", {
            "channel": "express", "entry_source": "assistant_search", "offset": 0,
            "count": 20, "status_type": 0, "query_type": 0,
        })
        if payload.get("success") is not True:
            return
        items = _list(_mapping(payload.get("result")).get("track_info_list"))
        matches: dict[str, list[dict]] = {}
        for row in items[:20]:
            if not isinstance(row, dict):
                continue
            key = _first(row, _TRACKING_KEYS).upper()
            if key in wanted:
                matches.setdefault(key, []).append(row)
        for key, rows in matches.items():
            p, ref = wanted[key]
            if any(_first(row, ("order_sn", "orderSn")) != ref.order_sn or not _matches_order(row, ref)
                   or _first(row, ("uid", "user_id")) not in ("", str(self._uid))
                   or _first(row, ("status_type",)) != "400" or _pickup_withheld(row)
                   for row in rows):
                continue
            codes = {_pdd_ticket(_first(row, ("pick_code",)), key, ref.order_sn) for row in rows}
            if len(codes) != 1 or "" in codes:
                continue
            p.pickup_code = codes.pop()
            p.pickup_source = "pdd_assistant"
            p.canonical_status = ParcelStatus.READY_FOR_PICKUP
            if not p.timeline:
                p.raw_status = p.latest_event = "待取件"

    async def _station_groups(self) -> list[dict[str, Any]]:
        payload = await self._call(
            "/api/express_trackbox/station/package",
            {
                "entry_source": "9",
                "dynamic_qrcode": False,
                "install_token": "",
                "dp_source": "",
                "redirect_app": False,
            },
        )
        result = _mapping(payload.get("result"))
        combined = result.get("combine_list", result.get("combineList"))
        # An authenticated, empty station response omits combine_list entirely.
        if (combined is None and payload.get("success") is True
                and str(result.get("count")) == "0"):
            combined = []
        if not isinstance(combined, list) or payload.get("success") is False:
            raise CainiaoResponseError("未识别拼多多包裹结构")
        groups = _list(combined)
        if len(groups) != len(combined):
            raise CainiaoResponseError("拼多多包裹分组无效")
        return groups

    async def async_fetch_snapshot(
        self,
        account_name: str,
        *,
        detail_limit: int,
    ) -> ParcelSnapshot:
        station_failure = None
        self.sync_stage = "list"
        try:
            groups = await self._station_groups()
        except CainiaoSessionExpired as err:
            # Only a separately rotated order session can still be used.
            if not self._uid or self._order_token == self._token:
                raise
            self._station_expired = True
            station_failure = err
            groups = []
        except StationServiceUnavailable as err:
            if not self._uid:
                raise
            station_failure = err
            groups = []
        parcels: list[Parcel] = []
        lookups: dict[str, _OrderLookup] = {}
        for group in groups:
            keys = ("combine_track_list", "combineTrackList", "list")
            if not any(isinstance(group.get(key), list) for key in keys):
                raise CainiaoResponseError("拼多多包裹列表无效")
            rows = next((_list(group[k]) for k in keys if group.get(k)), [])
            number_keys = ("tracking_number", "mail_no", "trackingNumber", "mailNo", "waybillNo")
            if any(group.get(k) for k in keys) and not any(
                _valid_tracking(_first(item, number_keys)) for item in rows
            ):
                raise CainiaoResponseError("无法识别拼多多运单字段")
            for raw in rows:
                tracking = _first(raw, number_keys)
                if not _valid_tracking(tracking) or tracking == _first(raw, ("order_sn", "orderSn")):
                    continue
                code, station_name = _station_fields(raw, tracking)
                code = _pdd_ticket(code, tracking, _first(raw, ("order_sn", "orderSn")))
                if ref := _OrderLookup.from_row(raw):
                    lookups[ref.tracking] = ref
                parcel = Parcel(
                    account_id=self.account_id,
                    account_name=account_name,
                    tracking_number=tracking,
                    source=self.platform,
                    carrier=_first(raw, ("shipping_name", "shipping_company", "shipping_company_name", "express_company_name"))
                    or _first(_mapping(raw.get("shipping")), ("shipping_name", "name")),
                    title=_first(raw, ("goods_name", "goodsName", "product_name")),
                    image_url=_find_image(raw),
                    raw_status=_first(raw, ("status_desc", "statusDesc", "status", "shipping_status")) or ("待取件" if code else ""),
                    timeline=_pdd_timeline(raw, tracking),
                    **_pdd_hints(raw, tracking),
                    latest_event=_first(raw, ("latest", "track_info", "trackInfo", "status_desc", "statusDesc")),
                    latest_time=_first(raw, ("update_time", "updateTime", "time")),
                    pickup_code=code,
                    pickup_source="pdd_station" if code else "",
                    pickup_withheld=_pickup_withheld(raw) or _pickup_withheld(group),
                    pickup_station=station_name or _first(raw, ("station_name", "stationName", "pickup_station", "pickupStation"))
                    or _first(group, ("station_name", "stationName", "company_name", "address")),
                    last_seen_at=_now(),
                )
                parcel.refresh_status()
                parcels.append(parcel)
        # A station feed can repeat the same waybill under several groups.
        by_number = {}
        for parcel in parcels:
            key = parcel.tracking_number.upper()
            before = by_number.get(key)
            if not before:
                by_number[key] = parcel
                continue
            codes = {v for v in (before.pickup_code, parcel.pickup_code) if v}
            if before.pickup_withheld or parcel.pickup_withheld or len(codes) > 1:
                before.pickup_code = ""
                before.pickup_withheld = True
            elif not before.pickup_code and parcel.pickup_code:
                by_number[key] = parcel
        parcels = list(by_number.values())
        missing = []
        if self._station_expired:
            missing.append("驿站取件信息（驿站登录已失效，请在原账号重新配置）")
        elif station_failure:
            missing.append("驿站取件信息（HTTP 424）")
        pending: dict[str, dict[str, str]] = {}
        recent = []
        awaiting: dict[str, _OrderLookup] = {}
        priority: set[str] = set()
        complete_front = False
        more = False
        if self._uid:
            self.sync_stage = "page"
            # The recent tab can show a cancellation after the saved pending page.
            # Any real waybill wins even if the tabs disagree.
            for tab, label in ((3, "待收货"), (2, "待发货"), (0, "最近订单")):
                try:
                    rows = await self._orders(tab)
                    recent.extend(rows)
                    if tab == 3:
                        for row in rows:
                            ref = _OrderLookup.from_row(row)
                            if ref:
                                awaiting[ref.tracking] = ref
                                hint = str(row.get("extraInfo") or "")
                                if any(word in hint for word in ("取件码", "取货码", "待取件", "请取件")):
                                    priority.add(ref.tracking)
                    if tab == 0:
                        complete_front = True
                        more = len(rows) >= 10
                    self._merge_orders(parcels, rows, account_name)
                    if tab != 3:
                        for row in rows:
                            if order := self._pending_order(row):
                                pending[order["order_key"]] = order
                            elif tab == 0 and _first(row, ("orderStatusPrompt", "order_status_prompt", "statusDesc")):
                                pending.pop(self._order_key(row), None)
                except CainiaoAuthError:
                    raise
                except CainiaoError:
                    missing.append(label)
        else:
            missing.append("购物订单")
        # A failed station feed is never proof of an empty account.
        if station_failure and not (parcels or pending or (complete_front and recent)):
            if self._station_expired:
                self.sync_stage = "list"
                raise station_failure
            raise StationServiceUnavailable(
                "拼多多驿站暂不可用（HTTP 424），订单页也未返回可核对的列表。"
                "请先在官方订单页检查登录，必要时在原账号菜单选择重新配置。"
            ) from station_failure
        orders: dict[str, set[str]] = {}
        for row in recent:
            if ref := _OrderLookup.from_row(row):
                lookups.setdefault(ref.tracking, ref)
                orders.setdefault(ref.order_sn, set()).add(ref.tracking)
                if ref.tracking in awaiting and awaiting[ref.tracking].order_sn != ref.order_sn:
                    del awaiting[ref.tracking]
        # One order can have multiple shipments. Do not assign an order-level code to one at random.
        awaiting = {k: ref for k, ref in awaiting.items() if len(orders[ref.order_sn]) == 1}
        candidates = [i for i, p in enumerate(parcels) if p.canonical_status not in COMPLETED_STATUSES]
        candidates.sort(key=lambda i: parcels[i].tracking_number.upper() not in priority)
        selected = []
        self.sync_stage = "detail"
        for index in self.rotation.select(candidates, detail_limit, parcels):
            selected.append(index)
            parcel = parcels[index]
            try:
                ref = awaiting.get(parcel.tracking_number.upper())
                if ref and (direct := await self.async_order_shipment(parcel, ref)):
                    parcels[index] = direct
                    continue
                if self._station_expired:
                    continue
                events = await self._detail(
                    parcel.tracking_number, lookups.get(parcel.tracking_number.upper()), parcel
                )
                parcel.timeline = events or parcel.timeline
                parcel.refresh_status()
            except CainiaoVerificationRequired:
                missing.append("部分物流详情（请在拼多多完成验证）")
                break
            except CainiaoAuthError:
                raise
            except CainiaoRateLimitError:
                missing.append("部分物流轨迹（访问频繁）")
                break
            except CainiaoError as err:
                _LOGGER.debug("Pinduoduo detail unavailable (%s)", type(err).__name__)
        else:
            if selected and awaiting and not self._station_expired:
                try:
                    await self._assistant_tickets([parcels[i] for i in selected], awaiting)
                except CainiaoError as err:
                    _LOGGER.debug("Optional PDD assistant unavailable (%s)", type(err).__name__)
        snapshot = _snapshot(
            self.platform,
            self.account_id,
            account_name,
            parcels,
            partial=bool(missing),
            warning=("拼多多未读取到" + "、".join(missing) + "，仅显示已同步的记录。") if missing else "",
        )
        self._lookups = lookups
        self._awaiting = awaiting
        self._recent = self._index_orders(recent, account_name)
        # Capture the foreground result before a later history warning changes partial.
        snapshot.pdd_recent_state = (
            "station_only" if not self._uid else "partial" if snapshot.partial else "success"
        )
        snapshot.pdd_history_state = "skipped" if not complete_front else ""
        self._recent_ok = complete_front
        self.needs_history = complete_front and more
        if complete_front and not more:
            self._history.clear()
            self._history_lookups.clear()
            self.history_pages = 1
            self.history_state = "complete"
        if self.history_state == "complete" and more:
            self._history.update(self._recent)
        for parcel in parcels:
            pending.pop(parcel.order_key, None)
        if pending:
            snapshot.untracked_orders = sorted(pending.values(), key=lambda o: o["date"], reverse=True)
            snapshot.order_summary = {"without_tracking": len(pending)}
        return snapshot


class FengchaoClient(BaseProvider):
    """Fengchao SMS-authenticated cabinet client."""

    platform = PLATFORM_FENGCHAO
    _base = "https://consumer.fcbox.com"
    _op_code = "30b2718363204beeae98b7d03a75c3a4"

    def __init__(self, session: ClientSession, data: dict[str, Any]) -> None:
        super().__init__(session)
        self._token = str(data.get(CONF_ACCESS_TOKEN, "")).strip()
        self._phone = str(data.get(CONF_PHONE, "")).strip()
        if not self._token:
            raise CainiaoAuthError("丰巢尚未完成短信授权")
        material = self._phone or self._token
        self.account_id = _opaque_account_id(self.platform, material)
        self.account_hint = f"{self._phone[:3]}****{self._phone[-4:]}" if _PHONE_RE.fullmatch(self._phone) else "丰巢账号"

    @staticmethod
    def _user_agent() -> str:
        return (
            "channel=xiaomi,ip=,os=15,deviceType=2211133C,platform=Android,"
            "resolution=1080*2296,versionCode=6007000,versionName=6.7.0,"
            f"timestamp={int(datetime.now(timezone.utc).timestamp() * 1000)}"
        )

    @staticmethod
    def _ok(payload: dict[str, Any]) -> bool:
        try:
            code = int(payload.get("code", -1))
        except (TypeError, ValueError):
            code = -1
        return code in {0, 150100000} or payload.get("success") is True

    @staticmethod
    def _rsa(message: str, public_key: str) -> str:
        try:
            key = load_der_public_key(base64.b64decode(public_key))
            encrypted = key.encrypt(message.encode(), asymmetric_padding.PKCS1v15())
        except Exception as err:
            raise CainiaoResponseError("丰巢短信签名参数无效") from err
        return base64.b64encode(encrypted).decode()

    @classmethod
    async def async_send_code(
        cls, session: ClientSession, phone: str
    ) -> FengchaoChallenge:
        if not _PHONE_RE.fullmatch(phone):
            raise CainiaoAuthError("请输入本人 11 位手机号")
        temp = object.__new__(cls)
        BaseProvider.__init__(temp, session)
        args = {"mobile": phone, "type": "11", "opCode": cls._op_code, "nationCode": "86"}
        payload, _headers = await temp._request_json(
            "GET",
            cls._base + "/v1/account/secureCheckMobile",
            headers={"User-Agent": cls._user_agent(), "Authorization": ""},
            params=args,
        )
        data = _mapping(payload.get("data"))
        if data.get("needSliderCode") is True:
            raise CainiaoVerificationRequired("请先在丰巢官方应用完成滑块验证")
        order = str(data.get("keyOrder", "")).split(",")
        public_key = "".join(str(data.get(f"key{item}", "")) for item in order[:5])
        challenge = FengchaoChallenge(
            phone=phone,
            public_key=public_key,
            timestamp=_first(data, ("timestamp",)),
            client_ip=_first(data, ("clientIp",)),
            request_code=_first(data, ("requestCode",)),
            created_at=datetime.now(timezone.utc),
        )
        if len(public_key) < 100 or not challenge.timestamp or not challenge.request_code:
            raise CainiaoResponseError("丰巢短信签名参数不完整")
        digest = md5(
            f"86{phone}11{challenge.timestamp}{challenge.client_ip}{challenge.request_code}{cls._op_code}".encode(),
            usedforsecurity=False,
        ).hexdigest()
        args.update(
            {
                "sliderTicket": "",
                "sliderRandstr": "",
                "sign": cls._rsa("86" + phone + digest, public_key),
            }
        )
        payload, _headers = await temp._request_json(
            "POST",
            cls._base + "/v1/account/secureSendCode",
            headers={"User-Agent": cls._user_agent(), "Authorization": ""},
            params=args,
        )
        if not cls._ok(payload):
            raise CainiaoResponseError("丰巢发送验证码失败")
        return challenge

    @classmethod
    async def async_complete_login(
        cls,
        session: ClientSession,
        challenge: FengchaoChallenge,
        sms_code: str,
    ) -> dict[str, str]:
        if datetime.now(timezone.utc) - challenge.created_at > timedelta(minutes=5) or not _SMS_RE.fullmatch(sms_code):
            raise CainiaoAuthError("验证码已过期，请重新获取")
        digest = md5(
            (
                f"86{challenge.phone}{sms_code}01{challenge.timestamp}"
                f"{challenge.client_ip}{challenge.request_code}{cls._op_code}"
            ).encode(),
            usedforsecurity=False,
        ).hexdigest()
        args = {
            "mobile": challenge.phone,
            "verifyCode": sms_code,
            "channel": "0",
            "type": "1",
            "weiXinUser": "",
            "nationCode": "86",
            "opCode": cls._op_code,
            "sign": cls._rsa("86" + challenge.phone + digest, challenge.public_key),
        }
        temp = object.__new__(cls)
        BaseProvider.__init__(temp, session)
        payload, headers = await temp._request_json(
            "POST",
            cls._base + "/v1/account/secureLoginByPhone",
            headers={"User-Agent": cls._user_agent(), "Authorization": ""},
            params=args,
        )
        token = str(headers.get("Authorization", "")).strip()
        if not token or not cls._ok(payload):
            raise CainiaoAuthError("丰巢短信授权失败")
        return {CONF_ACCESS_TOKEN: token, CONF_PHONE: challenge.phone}

    @property
    def credential_updates(self) -> dict[str, Any]:
        return {CONF_ACCESS_TOKEN: self._token, CONF_PHONE: self._phone}

    async def _query(self) -> dict[str, Any]:
        payload, _headers = await self._request_json(
            "GET",
            self._base + "/post/mobilePick/queryWaitPick",
            headers={"User-Agent": self._user_agent(), "Authorization": self._token},
            params={"channelCode": "ANDROID_FC_APP"},
        )
        if not self._ok(payload):
            raise CainiaoAuthError("丰巢查询失败，请重新授权")
        return payload

    async def async_validate(self) -> ProviderValidation:
        await self._query()
        return ProviderValidation(self.account_id, self.account_hint, self.credential_updates)

    async def async_fetch_snapshot(
        self,
        account_name: str,
        *,
        detail_limit: int,
    ) -> ParcelSnapshot:
        payload = await self._query()
        cabinets = _list(_mapping(payload.get("data")).get("cabinets"))
        parcels: list[Parcel] = []
        for cabinet in cabinets:
            station = _first(cabinet, ("address", "cabinetName")) or "丰巢快递柜"
            for box in _list(cabinet.get("boxes")):
                for raw in _list(box.get("packages")):
                    tracking = _first(raw, ("expressId", "mailNo", "trackingNumber"))
                    if not _valid_tracking(tracking):
                        continue
                    parcel = Parcel(
                        account_id=self.account_id,
                        account_name=account_name,
                        tracking_number=tracking,
                        source=self.platform,
                        carrier=_first(raw, ("companyName", "expressCompany")),
                        raw_status="已到柜，待取件",
                        latest_event="已到丰巢快递柜，待取件",
                        latest_time=_first(raw, ("createTime", "deliveryTime", "updateTime")),
                        pickup_code=_pickup_code(_first(raw, ("code", "pickupCode")), tracking),
                        pickup_station=station,
                        last_seen_at=_now(),
                    )
                    parcel.refresh_status()
                    parcel.timeline = _embedded_timeline(raw)
                    parcels.append(parcel)
        return _snapshot(
            self.platform,
            self.account_id,
            account_name,
            parcels,
        )


class XiaomiSessionRejected(CainiaoAuthError):
    """The parcel service rejected an otherwise complete Xiaomi session."""

    def __init__(self, *, service_code: str = "") -> None:
        self.service_code = "4001" if service_code == "4001" else ""
        super().__init__("小米快递未接受当前会话" + ("（4001）" if self.service_code else ""))


class XiaomiClient(BaseProvider):
    """Xiaomi assistant parcel client."""

    platform = PLATFORM_XIAOMI
    _host = "https://verca.xpa.assistant.miui.com"
    _aes_key = b"d101b17c77ff93cs"
    _salt = "77eb2e8a5755abd016c0d69ba74b219c"

    def __init__(self, session: ClientSession, data: dict[str, Any]) -> None:
        super().__init__(session)
        cookies = parse_cookie_header(str(data.get(CONF_COOKIE, "")))
        self._token = (
            str(data.get(CONF_SERVICE_TOKEN) or "").strip()
            or cookies.get("assistant_serviceToken")
            or cookies.get("serviceToken", "")
        )
        self._user_id = str(data.get(CONF_USER_ID) or "").strip() or cookies.get("cUserId", "")
        raw_phones = data.get(CONF_PHONE_NUMBERS, [])
        if isinstance(raw_phones, str):
            raw_phones = re.split(r"[,，\s]+", raw_phones)
        self._phones = [str(phone).strip() for phone in raw_phones if _PHONE_RE.fullmatch(str(phone).strip())]
        if not self._token and not self._user_id:
            raise SessionImportError("xiaomi_missing_both")
        if not self._token:
            raise SessionImportError("xiaomi_missing_token")
        if not self._user_id:
            raise SessionImportError("xiaomi_missing_user")
        self.account_id = _opaque_account_id(self.platform, self._user_id)
        self.account_hint = f"小米 {self._user_id[:3]}***{self._user_id[-2:]}"

    @classmethod
    def _encrypt(cls, value: str) -> str:
        padder = padding.PKCS7(128).padder()
        padded = padder.update(value.encode()) + padder.finalize()
        encryptor = Cipher(algorithms.AES(cls._aes_key), modes.ECB()).encryptor()
        return base64.b64encode(encryptor.update(padded) + encryptor.finalize()).decode()

    @classmethod
    def _decrypt(cls, value: str) -> str:
        decryptor = Cipher(algorithms.AES(cls._aes_key), modes.ECB()).decryptor()
        padded = decryptor.update(base64.b64decode(value)) + decryptor.finalize()
        unpadder = padding.PKCS7(128).unpadder()
        return (unpadder.update(padded) + unpadder.finalize()).decode()

    @property
    def credential_updates(self) -> dict[str, Any]:
        return {
            CONF_SERVICE_TOKEN: self._token,
            CONF_USER_ID: self._user_id,
            CONF_PHONE_NUMBERS: self._phones,
        }

    async def _post(self, path: str, event: dict[str, Any]) -> dict[str, Any]:
        sent_token = self._token
        encrypted_path = self._encrypt(path)
        signature = sha1(
            f"yellowpage_encparam{encrypted_path}{self._salt}".encode(),
            usedforsecurity=False,
        ).hexdigest().upper()
        environment = {
            "terminal": "phone",
            "assistantVersion": 25000031,
            "launchVersion": 0,
            "androidVersion": "15",
            "androidSdkVersion": 35,
            "phoneModel": "Home Assistant",
            "phoneDevice": "guotrace",
            "miuiType": "stable",
            "connectionType": "WIFI",
            "miuiVersionName": "",
            "miuiVersion": "",
            "osVersionName": "",
            "osVersion": "",
            "miSettingsVersionName": "",
            "miSettingsVersionCode": 0,
            "timeZone": "Asia/Shanghai",
            "language": "zh",
            "country": "CN",
            "screen": 1,
            "coordinate": "",
            "reqId": uuid.uuid4().hex,
            "ip": "",
            "cpuArchitecture": "x86_64",
            "marketVersion": 0,
            "os": "",
            "clientFlag": 0,
            "hwVersion": "",
        }
        wrapper = {
            "userSignal": {"oaid": "", "vaid": "", "userId": self._user_id},
            "environmentSignal": environment,
            "timeSignal": {
                "clientTs": str(int(datetime.now(timezone.utc).timestamp() * 1000)),
                "timeZone": "中国标准时间",
            },
            "eventSignal": event,
        }
        payload, _headers = await self._request_json(
            "POST",
            self._host + path,
            params={
                "version": "25000031",
                "appkey": "yellowpage",
                "yellowpage_encparam": encrypted_path,
                "sign": signature,
                "_encparam": encrypted_path,
            },
            headers={
                "Content-Type": "application/json",
                "Cookie": f"serviceToken={self._token}; cUserId={self._user_id}",
                "User-Agent": DEFAULT_USER_AGENT,
            },
            data=self._encrypt(json.dumps(wrapper, ensure_ascii=False, separators=(",", ":"))),
        )
        # 0 is the numeric success code. An explicit top-level error wins.
        code = _first(payload, ("code", "error_code")) or _first(_mapping(payload.get("status")), ("code",))
        if code != "0":
            if code in {"4001", "401", "403"}:
                raise XiaomiSessionRejected(service_code=code)
            raise CainiaoResponseError(f"小米业务接口失败：{code[:30] or '未知'}")
        if isinstance(payload.get("data"), str) and payload["data"]:
            try:
                value = payload["data"].strip()
                payload["data"] = json.loads(value if value.startswith("{") else self._decrypt(value))
            except Exception as err:
                raise CainiaoResponseError("小米返回数据解密失败") from err
        if self._token == sent_token and isinstance(payload.get("data"), dict):
            self._token = _session_replacement(
                _headers, "serviceToken", {"cUserId": self._user_id},
                {"verca.xpa.assistant.miui.com", "xpa.assistant.miui.com", "assistant.miui.com", "miui.com"},
                "小米", single_host=True,
            ) or self._token
        return payload

    async def _list(self) -> list[dict[str, Any]]:
        payload = await self._post(
            "/cpa/express/v2/getList",
            {
                "info": {
                    "limit": 100,
                    "phones": self._phones,
                    "deletedMailNos": [],
                    "modifiedMailNos": [],
                }
            },
        )
        data = _mapping(payload.get("data"))
        for rows in (data.get("expressList"), _mapping(data.get("info")).get("list"), data.get("list")):
            if isinstance(rows, list):
                records = _list(rows)
                if len(records) != len(rows) or (records and not any(
                    _valid_tracking(_first(row, ("mailNo", "trackingNumber"))) for row in records
                )):
                    raise CainiaoResponseError("无法识别小米快递运单字段")
                return records
        raise CainiaoResponseError("未识别小米快递包裹列表")

    async def async_validate(self) -> ProviderValidation:
        try:
            await self._list()
        except (CainiaoVerificationRequired, XiaomiSessionRejected):
            raise
        except CainiaoAuthError as err:
            raise XiaomiSessionRejected() from err
        return ProviderValidation(self.account_id, self.account_hint, self.credential_updates)

    async def async_timeline(self, tracking: str) -> list[TrackingEvent]:
        raw = getattr(self, "_lookup_fields", {}).get(tracking)
        return await self._detail(raw) if raw else []

    async def _detail(self, raw: dict[str, Any]) -> list[TrackingEvent]:
        payload = await self._post(
            "/cpa/express/v2/query",
            {
                "info": {
                    "phones": self._phones,
                    "cpCode": _first(raw, ("cpCode",)),
                    "mailNo": _first(raw, ("mailNo", "trackingNumber")),
                    "name": _first(raw, ("cpName", "shippingName", "name")),
                    "provider": _first(raw, ("provider",)),
                    "stateNum": raw.get("stateNum", 0),
                    "logisticsUpdateTime": None,
                    "phone": None,
                    "queryChannel": None,
                    "channel": "1",
                }
            },
        )
        data = _mapping(payload.get("data"))
        rows = (
            _list(data.get("details"))
            or _list(data.get("traceList"))
            or _list(data.get("traces"))
            or _list(data.get("list"))
            or _list(_mapping(data.get("info")).get("traceList"))
        )
        return [
            TrackingEvent(
                time=_first(item, ("time", "ftime", "timestamp")),
                text=_first(item, ("desc", "text", "context", "content", "statusDesc", "info")),
                location=_first(item, ("location", "address")),
            )
            for item in rows[:100]
            if _first(item, ("desc", "text", "context", "content", "statusDesc", "info"))
        ]

    async def async_fetch_snapshot(
        self,
        account_name: str,
        *,
        detail_limit: int,
    ) -> ParcelSnapshot:
        rows = await self._list()
        parcels: list[Parcel] = []
        raw_by_tracking: dict[str, dict[str, Any]] = {}
        for raw in rows:
            tracking = _first(raw, ("mailNo", "trackingNumber"))
            if not _valid_tracking(tracking):
                continue
            parcel = Parcel(
                account_id=self.account_id,
                account_name=account_name,
                tracking_number=tracking,
                source=self.platform,
                carrier=_first(raw, ("cpName", "shippingName", "name")),
                carrier_code=_first(raw, ("cpCode",)),
                title=_first(raw, ("productName", "itemTitle")),
                image_url=_find_image(raw),
                raw_status=_first(raw, ("stateDesc", "statusDesc", "state")),
                latest_event=_first(raw, ("latest", "lastTrace", "statusDesc")),
                latest_time=_first(raw, ("logisticsUpdateTime", "updateTime", "time")),
                pickup_code=_pickup_code(_first(raw, ("pickupCode", "code")), tracking),
                pickup_station=_first(raw, ("stationName", "address")),
                timeline=[
                    TrackingEvent(time=_first(item, ("time", "ftime")), text=_first(item, ("desc", "text")))
                    for item in _list(raw.get("details"))[:100] if _first(item, ("desc", "text"))
                ],
                last_seen_at=_now(),
            )
            parcel.refresh_status()
            parcels.append(parcel)
            raw_by_tracking[tracking] = raw
        candidates = [item for item in parcels if item.canonical_status not in COMPLETED_STATUSES]
        for parcel in self.rotation.select(candidates, detail_limit):
            try:
                parcel.timeline = await self._detail(raw_by_tracking[parcel.tracking_number]) or parcel.timeline
                parcel.refresh_status()
            except CainiaoAuthError:
                raise
            except CainiaoError as err:
                _LOGGER.debug("Unable to enrich Xiaomi parcel %s: %s", parcel.parcel_id, err)
        fields = ("mailNo", "trackingNumber", "cpCode", "cpName", "shippingName", "name", "provider", "stateNum")
        self._lookup_fields = {
            key: {field: raw[field] for field in fields if field in raw}
            for key, raw in raw_by_tracking.items()
        }
        return _snapshot(
            self.platform,
            self.account_id,
            account_name,
            parcels,
        )


class _ScriptCollector(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.in_script = False
        self.current: list[str] = []
        self.scripts: list[str] = []
        self.text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.casefold() == "script":
            self.in_script = True
            self.current = []

    def handle_endtag(self, tag: str) -> None:
        if tag.casefold() == "script" and self.in_script:
            self.in_script = False
            value = "".join(self.current).strip()
            if value:
                self.scripts.append(value)

    def handle_data(self, data: str) -> None:
        if self.in_script:
            self.current.append(data)
        elif data.strip():
            self.text.append(data)


class TaobaoClient(BaseProvider):
    """Use the authenticated Cainiao MTOP parcel feed for a Taobao account."""

    platform = PLATFORM_TAOBAO

    def __init__(self, session: ClientSession, data: dict[str, Any]) -> None:
        super().__init__(session)
        self._cookie = str(data.get(CONF_COOKIE, "")).strip()
        self._cainiao = CainiaoClient(session, self._cookie)
        self.rotation = self._cainiao.rotation
        self.account_id, self.account_hint = _cookie_account(self.platform, self._cookie)

    @property
    def credential_updates(self) -> dict[str, str]:
        return {CONF_COOKIE: self._cainiao.cookie_header}

    @property
    def sync_stage(self) -> str:
        return self._cainiao.sync_stage

    @property
    def sync_issue(self) -> str:
        return self._cainiao.sync_issue

    async def async_timeline(self, tracking: str) -> list[TrackingEvent]:
        return await self._cainiao.async_timeline(tracking)

    async def async_refresh_parcel(self, parcel: Parcel) -> bool:
        return await self._cainiao.async_refresh_parcel(parcel)

    async def async_shipping_detail(self, tracking: str) -> dict[str, Any]:
        return await self._cainiao.async_shipping_detail(tracking)

    async def async_pickup_detail(self, parcel: Parcel) -> tuple[list[TrackingEvent], str]:
        return await self._cainiao.async_pickup_detail(parcel)

    def confirmed_pickup(self, parcel: Parcel, events: list[TrackingEvent]) -> Parcel | None:
        return self._cainiao.confirmed_pickup(parcel, events)

    async def async_validate(self) -> ProviderValidation:
        """Require a real signed MTOP list call instead of accepting an empty HTML shell."""

        await self._cainiao.async_validate()
        return ProviderValidation(self.account_id, self.account_hint, self.credential_updates)

    async def async_fetch_snapshot(
        self,
        account_name: str,
        *,
        detail_limit: int,
    ) -> ParcelSnapshot:
        snapshot = await self._cainiao.async_fetch_snapshot(
            account_name,
            detail_limit=detail_limit,
        )
        snapshot.account_id = self.account_id
        snapshot.platform = self.platform
        for parcel in snapshot.parcels:
            parcel.account_id = self.account_id
            parcel.source = self.platform
        return snapshot


def _profile_parent(uid: int, gid: int) -> str:
    """The reader and the login workspace must open the same container volume."""
    if os.geteuid() != 0:
        parent = os.getenv("GT_DATA", "/data")
        if parent not in ("/data", "/data/guotrace"):
            raise ValueError("profile directory")
        return parent
    import stat
    parent = Path("/var/lib/guotrace-browser")
    try:
        parent.mkdir(mode=0o700)
        os.chown(parent, uid, gid)
    except FileExistsError:
        pass
    info = parent.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != uid or stat.S_IMODE(info.st_mode) != 0o700:
        raise PermissionError("profile")
    return str(parent)


def _render_orders(site: str, options: dict[str, Any], *, stop=None) -> dict[str, Any]:
    """Run a bundled reader as an unprivileged, isolated process on Linux."""
    if site not in {"jd", "pdd"} or not sys.platform.startswith("linux"):
        return {"state": "unsupported"}
    try:
        if not Path("/usr/bin/python3").is_file() or (
            not options.get("remove_profile") and not Path("/usr/bin/chromium").is_file()
        ):
            return {"state": "unsupported"}
        privileges = {}
        if os.geteuid() == 0:
            import pwd
            account = pwd.getpwnam("nobody")
            privileges = {"user": account.pw_uid, "group": account.pw_gid, "extra_groups": []}
        if options.get("profile"):
            options = {**options, "profile_parent": _profile_parent(
                privileges.get("user", os.geteuid()), privileges.get("group", os.getegid())
            )}
        # The integration may live under /root. Only static code goes in argv.
        worker = "\n".join(
            Path(__file__).with_name(name).read_text(encoding="utf-8")
            for name in ("browser.py", f"{site}_render.py")
        ) + "\nrun_worker(read_site)\n"
        if stop is not None and stop.is_set():
            return {"state": "cancelled"}
        with subprocess.Popen(
            ["/usr/bin/python3", "-I", "-c", worker], cwd="/tmp",
            env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}, **privileges,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        ) as proc:
            payload = json.dumps(options).encode()
            try:
                for _ in range(620 if site == "pdd" else 55):
                    try:
                        output, _ = proc.communicate(input=payload, timeout=1)
                    except subprocess.TimeoutExpired:
                        payload = None
                        if stop is not None and stop.is_set():
                            return {"state": "cancelled"}
                        continue
                    if proc.returncode == 0 and len(output) <= 32 * 1024 * 1024:
                        return _mapping(json.loads(output))
                    break
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=4)
                    except subprocess.TimeoutExpired:
                        proc.kill()
    except (OSError, subprocess.SubprocessError, KeyError, ValueError):
        pass
    return {"state": "unavailable"}


def jd_profile_key(entry_id: str) -> str:
    return sha256(("guotrace-jd-desktop:" + entry_id).encode()).hexdigest()


def _render_jd(cookies: dict[str, str], detail_limit: int, site: str = "desktop",
               *, profile: str | None = None) -> dict[str, Any]:
    options = {"cookies": cookies, "limit": max(0, detail_limit), "site": site}
    if site == "desktop" and profile:
        options["profile"] = profile
    return _render_orders("jd", options)


async def clear_jd_profile(entry_id: str) -> bool:
    result = await asyncio.to_thread(_render_orders, "jd", {
        "profile": jd_profile_key(entry_id), "remove_profile": True,
    })
    return result.get("state") in {"removed", "unsupported"}


class JdInternationalRedirect(CainiaoError):
    """The domestic order page redirected to the separate JD international site."""

    domestic_fallback = False
    hk_list_redirect = False


class JdPageLoginRequired(CainiaoAuthError):
    """A stable login page during the optional two-site desktop read."""

    def __init__(self, stage: str) -> None:
        self.reason = "hk_list_login" if stage == "list" else "hk_detail_login"
        super().__init__(
            "京东香港站订单列表仍停留在登录页，尚未读取国内详情。请先在官网核对列表。"
            if stage == "list" else
            "京东香港站已读到订单链接，国内详情页仍要求登录。请先在官网核对订单详情。"
        )


class JdLoginRequired(CainiaoAuthError):
    """JD requires login. The response does not establish a natural expiry time."""


class WebOrderClient(BaseProvider):
    """Read only the tracking fields exposed by the authenticated JD page."""

    _urls = {
        PLATFORM_JD: "https://trade.m.jd.com/order/orderlist_jdm.shtml",
    }

    def __init__(self, session: ClientSession, platform: str, data: dict[str, Any]) -> None:
        super().__init__(session)
        self.platform = platform
        self._cookie = str(data.get(CONF_COOKIE, "")).strip()
        cookies = parse_cookie_header(self._cookie)
        self._mobile = bool(cookies.get("pt_key") and cookies.get("pt_pin"))
        self.account_id = web_account_id(platform, data)
        if not self.account_id or not (self._mobile or cookies.get("thor")):
            raise CainiaoAuthError("京东登录信息不完整")
        self.account_hint = "京东账号"
        self._backup = data.get("jd_backup_cookie") or ""
        self._hk_list = data.get("jd_hk_cookie") or ""
        self._details_only = data.get("jd_details_only") is True
        self.browser_profile: str | None = None
        self.profile_state = "off"
        if self._details_only and not self._hk_list:
            raise SessionImportError("jd_hk_pair")
        if self._hk_list:
            if self._backup:
                raise SessionImportError("jd_hk_pair")
            validate_jd_hk_pair(self._cookie, self._hk_list, details_only=self._details_only)
        self._backup_changed = False
        self._read_backup = False
        self.switched = False
        if self._backup:
            alternate = {CONF_COOKIE: self._backup}
            other = parse_cookie_header(self._backup)
            mobile = bool(other.get("pt_pin") and other.get("pt_key"))
            desktop = bool(other.get("pin") and other.get("thor"))
            if (mobile == desktop or mobile == self._mobile
                    or web_account_id(platform, alternate) != self.account_id):
                raise CainiaoAuthError("请使用同一京东账号另一端的登录")

    @property
    def credential_updates(self) -> dict[str, Any]:
        result = {CONF_COOKIE: self._cookie}
        if self.switched:
            result["jd_backup_cookie"] = ""
        elif self._backup_changed:
            result["jd_backup_cookie"] = self._backup
        return result

    def _renewal(self, current: str, headers: Any) -> str:
        """Stage only JD's own replacement for the existing session cookie.

        The desktop reader uses a .jd.com profile. Mobile requests use both
        plogin.m.jd.com and trade.m.jd.com. Never widen a cookie's scope or
        collect unrelated browser state. The caller commits after validation.
        """
        if not headers:
            return current
        values = parse_cookie_header(current)
        key, identity = ("pt_key", "pt_pin") if self._mobile else ("thor", "pin")
        domains = {"jd.com", "m.jd.com"} if self._mobile else {"jd.com"}
        replacement = _session_replacement(
            headers, key, dict.fromkeys(("pin", "pt_pin"), values[identity]), domains, "京东"
        )
        if not replacement or replacement == values[key]:
            return current
        values[key] = replacement
        updated = format_cookie_header(values)
        if web_account_id(self.platform, {CONF_COOKIE: updated}) != self.account_id:
            raise AccountMismatch("京东账号已变更，请使用原账号重新认证")
        return updated

    @staticmethod
    def _json_values(scripts: list[str]) -> list[Any]:
        values: list[Any] = []
        decoder = json.JSONDecoder()
        markers = ("__INITIAL_STATE__", "__NEXT_DATA__", "__PRELOADED_STATE__", "__DATA__", "rawData", "pageData")
        for script in scripts[:100]:
            if len(script) > 4_000_000:
                continue
            candidate = unescape(script).strip()
            try:
                values.append(json.loads(candidate))
                continue
            except json.JSONDecodeError:
                pass
            for marker in markers:
                position = candidate.find(marker)
                while position >= 0:
                    start_positions = [
                        index for index in (candidate.find("{", position), candidate.find("[", position)) if index >= 0
                    ]
                    if start_positions:
                        try:
                            value, _end = decoder.raw_decode(candidate[min(start_positions):])
                            values.append(value)
                        except json.JSONDecodeError:
                            pass
                    position = candidate.find(marker, position + len(marker))
        return values

    @staticmethod
    def _jd_events(row: dict[str, Any], tracking: str) -> list[TrackingEvent]:
        """Keep dated events from the same shipment, including JD's point list."""
        result = _embedded_timeline(row)
        if result:
            return result
        for point in _list(row.get("tracePointVOList"))[:100]:
            if not isinstance(point, dict):
                continue
            ref = _first(point, _TRACKING_KEYS)
            if ref and ref.upper() != tracking.upper():
                continue
            stamp = _first(point, ("msgTime", "operateTime", "time", "traceTime"))
            text = _first(point, ("message", "msg", "content", "description", "traceInfo", "trackInfo", "info"))
            if stamp and text:
                result.append(TrackingEvent(time=stamp[:40], text=text[:1000],
                                            location=_first(point, ("cityName", "city"))[:60]))
        return result

    def _walk_rows(self, roots: list[Any], account_name: str) -> list[Parcel]:
        parcels: dict[str, Parcel] = {}
        stack: list[Any] = roots[:]
        visited = 0
        while stack and visited < 20_000:
            value = stack.pop()
            visited += 1
            if isinstance(value, list):
                stack.extend(value[:200])
                continue
            if not isinstance(value, dict):
                continue
            tracking = _first(value, _TRACKING_KEYS)
            if _valid_tracking(tracking):
                parcel = Parcel(
                    account_id=self.account_id,
                    account_name=account_name,
                    tracking_number=tracking,
                    source=self.platform,
                    carrier=_first(value, ("companyName", "shippingName", "shipping_name", "expressCompanyName", "logisticsCompanyName", "cpName")),
                    title=_first(value, ("itemTitle", "goodsName", "goods_name", "title", "productName")),
                    image_url=_find_image(value),
                    raw_status=_first(value, ("statusDesc", "stateDesc", "logisticsStatus", "latest", "trackInfo")),
                    latest_event=_first(value, ("latestTrace", "trackInfo", "statusDesc")),
                    latest_time=_first(value, ("updateTime", "statusTime", "time")),
                    order_time=_first(value, ("orderTime", "orderCreateTime")),
                    **_shipment_hints(value),
                    pickup_code=_station_fields(value, tracking)[0],
                    pickup_withheld=_pickup_withheld(value),
                    pickup_station=_station_fields(value, tracking)[1] or _first(value, ("stationName", "pickupStation")),
                    last_seen_at=_now(),
                )
                parcel.timeline = self._jd_events(value, tracking)
                parcel.refresh_status()
                existing = parcels.get(tracking.upper())
                if existing is None or sum(bool(item) for item in parcel.as_dict().values()) > sum(
                    bool(item) for item in existing.as_dict().values()
                ):
                    parcels[tracking.upper()] = parcel
            # Nested tracking events describe a parcel, never a separate order.
            stack.extend(v for k, v in list(value.items())[:150]
                         if k not in {"tracePointVOList", "traces", "traceList", "trackList", "logisticsTraceList",
                                      "trackingEvents", "trace_list", "track_list", "logistics_trace_list", "tracking_events"})
        return list(parcels.values())

    async def _fetch(self, account_name: str) -> tuple[list[Parcel], str]:
        url = LOGIN_PAGES[PLATFORM_JD]
        candidate = self._cookie
        agent = (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        )
        if self._mobile:
            url = self._urls[PLATFORM_JD]
            agent = DEFAULT_USER_AGENT
            # The H5 orders shell is served even to logged-out clients.
            result, login_headers = await self._request_json(
                "GET", "https://plogin.m.jd.com/cgi-bin/ml/islogin",
                headers={"Cookie": self._cookie, "User-Agent": agent},
            )
            returned_pin = _first(result, ("pt_pin", "pin"))
            if returned_pin and unquote(returned_pin) != unquote(parse_cookie_header(candidate)["pt_pin"]):
                raise AccountMismatch("京东返回的账号不一致，请使用原账号重新认证")
            if str(result.get("islogin")) != "1":
                if any(result.get(k) for k in ("verifyUrl", "captcha", "riskUrl", "needVerify")):
                    raise CainiaoVerificationRequired("请在京东官网完成验证")
                if str(result.get("islogin")) == "0":
                    raise JdLoginRequired("京东手机会话失效")
                raise CainiaoResponseError("无法确认京东登录状态")
            candidate = self._renewal(candidate, login_headers)
        try:
            async with self._session.get(
                url,
                headers={
                    "Cookie": candidate,
                    "User-Agent": agent,
                    "Accept": "text/html,application/xhtml+xml,application/json",
                },
                allow_redirects=False,
            ) as response:
                raw = await response.read()
                final = urlparse(str(response.url))
                if 300 <= response.status < 400:
                    try:
                        target = urlparse(response.headers.get("Location", ""))
                    except ValueError:
                        raise CainiaoVerificationRequired("请在京东订单页确认访问") from None
                    # Never replay a Location URL or a Cookie on a different origin.
                    if re.search("verify|risk|challenge|captcha|safecheck", target.path + "?" + target.query, re.I):
                        raise CainiaoVerificationRequired("请在京东订单页确认访问")
                    if target.scheme in ("", "https") and target.netloc.lower() in {
                        "order.jd.hk", "order.jd.hk:443", "o.jd.hk", "o.jd.hk:443",
                    }:
                        error = JdInternationalRedirect(
                            "京东订单页跳转到国际站，未跟随跳转。请先核对国内订单，或配置同一账号另一端的国内网页登录。"
                        )
                        error.domestic_fallback = target.path in {
                            "", "/", "/center/list.action", "/order/orderlist_jdm.shtml",
                        }
                        error.hk_list_redirect = (
                            not self._mobile and target.hostname == "order.jd.hk"
                            and target.path == "/center/list.action"
                        )
                        raise error
                    if target.hostname in {"passport.jd.com", "plogin.m.jd.com"}:
                        raise JdLoginRequired("京东会话过期")
                    raise CainiaoVerificationRequired("请在京东订单页确认访问")
                if final.scheme != "https" or final.hostname != urlparse(url).hostname:
                    raise CainiaoAuthError(f"{provider_name(self.platform)}登录已失效")
                if response.status == 429:
                    raise CainiaoRateLimitError("京东访问频繁，请稍后再试")
                if response.status == 403:
                    raise CainiaoVerificationRequired("请在京东订单页确认访问")
                if response.status == 401:
                    if re.search("安全验证|请完成验证|访问受限", raw[:50000].decode("utf-8", "ignore")):
                        raise CainiaoVerificationRequired("请在京东订单页确认访问")
                    raise JdLoginRequired("京东登录已失效")
                if response.status < 200 or response.status >= 300:
                    raise CainiaoConnectionError(f"{provider_name(self.platform)}订单页 HTTP {response.status}")
        except CainiaoError:
            raise
        except (ClientError, TimeoutError) as err:
            raise CainiaoConnectionError(f"连接{provider_name(self.platform)}订单页失败") from err
        if len(raw) > 8 * 1024 * 1024:
            raise CainiaoResponseError("订单页面超过大小限制")
        text = raw.decode(response.charset or "utf-8", errors="replace")
        prefix = text[:50_000]
        if re.search(r"操作过于频繁|访问过于频繁|请求过于频繁", prefix):
            raise CainiaoRateLimitError("京东访问频繁，请稍后再试")
        if re.search(r"安全验证|请完成验证|访问受限|账号存在风险|账号异常", prefix):
            raise CainiaoVerificationRequired(f"{provider_name(self.platform)}要求安全验证")
        if not self._mobile and not re.search(r"orderList|我的订单|订单列表|order-tb", text, re.I):
            raise CainiaoResponseError("京东未返回订单页")
        if re.search(r"passport|login|登录", final.path, re.IGNORECASE) and not re.search(r"我的订单|订单列表", prefix):
            raise CainiaoAuthError(f"{provider_name(self.platform)}登录已失效")
        collector = _ScriptCollector()
        collector.feed(text)
        parcels = self._walk_rows(self._json_values(collector.scripts), account_name)
        seen = {item.tracking_number.upper() for item in parcels}
        body_text = " ".join(collector.text)[:250_000]
        if not parcels and re.search(r"请(?:先|重新)?登录后查看订单|登录(?:状态)?已失效", body_text):
            raise JdLoginRequired("京东登录已失效，请重新登录")
        pattern = re.compile(r"(?:物流单号|运单号码?|快递单号|快递号码?|运单编号|配送单号)\s*[:：]?\s*([A-Za-z0-9-]{8,48})(?![A-Za-z0-9*＊-])")
        for match in pattern.finditer(body_text):
            tracking = match.group(1)
            if tracking.upper() in seen or not _valid_tracking(tracking):
                continue
            parcel = Parcel(
                account_id=self.account_id,
                account_name=account_name,
                tracking_number=tracking,
                source=self.platform,
                last_seen_at=_now(),
            )
            parcel.refresh_status()
            parcels.append(parcel)
            seen.add(tracking.upper())
        return parcels, self._renewal(candidate, response.headers)

    def _rendered_snapshot(
        self, result: dict[str, Any], account_name: str
    ) -> ParcelSnapshot | None:
        """Keep visible orders without a waybill separate from shipment counts."""
        if result.get("state") not in {"orders", "empty"}:
            return None
        rows = _list(result.get("rows"))
        if not rows and result["state"] != "empty":
            return None
        parcels: dict[str, Parcel] = {}
        untracked = []
        completed = 0
        skipped = result.get("skipped_cards", 0)
        if type(skipped) is not int or not 0 <= skipped <= 40:
            skipped = 0
        unresolved = skipped
        for row in rows:
            status = _first(row, ("status",))
            terminal = status in {"已完成", "已签收", "已收货", "交易成功", "已评价", "待评价"}
            completed += int(terminal)
            numbers = [v for v in row.get("codes", []) if isinstance(v, str) and _valid_tracking(v)]
            title = _first(row, ("title",))
            image = _find_image({"imageUrl": row.get("image")})
            date = _first(row, ("date",))
            if not numbers:
                pending = status in {"待发货", "等待发货", "等待商家发货", "等待卖家发货", "商家备货中", "待出库", "等待出库"}
                if not pending and not terminal and status not in {"已取消", "交易关闭", "待付款", "等待付款"}:
                    unresolved += 1
                untracked.append({"title": title, "image_url": image, "status": status, "date": date,
                                  **({"kind": "pending_shipment"} if pending else {})})
                continue
            for number in numbers:
                if number.upper() in parcels:
                    continue
                event = _first(row, ("event",))
                parcel = Parcel(
                    account_id=self.account_id, account_name=account_name,
                    tracking_number=number, source=self.platform, title=title,
                    carrier=_first(row, ("carrier",)), image_url=image,
                    raw_status="已签收" if terminal else (
                        "运输中" if status in {"待收货", "等待收货", "已发货"} else status
                    ),
                    latest_event=event or status, last_seen_at=_now(),
                )
                parcel.order_time = date
                if len(numbers) == 1:
                    for key, value in _shipment_hints(row).items():
                        if value:
                            setattr(parcel, key, value)
                    parcel.timeline = self._jd_events(row, number)
                    parcel.pickup_code, parcel.pickup_station = _station_fields(row, number)
                    parcel.pickup_withheld = _pickup_withheld(row)
                parcel.refresh_status()
                parcels[number.upper()] = parcel
        snapshot = _snapshot(
            self.platform, self.account_id, account_name, list(parcels.values()),
            partial=bool(unresolved),
            warning=(f"京东有 {unresolved} 笔订单未显示运单号，暂未计入包裹。" if unresolved else ""),
        )
        snapshot.order_summary = {
            "visible": len(rows) + skipped, "completed": completed,
            "without_tracking": len(untracked), "unresolved": unresolved,
        }
        snapshot.untracked_orders = untracked
        snapshot.jd_order_state = ("no_waybill" if unresolved and not parcels else
                                   "partial" if unresolved else "orders" if rows else "empty")
        return snapshot

    async def async_validate(self) -> ProviderValidation:
        self._read_backup = False
        checked = await self._read_orders(provider_name(self.platform) + "账号", 0, validating=True)
        credentials = self.credential_updates
        if self._hk_list:
            if checked.jd_read_source != "hk_desktop" or not checked.parcels:
                raise SessionImportError("jd_hk_unconfirmed")
            credentials["jd_hk_cookie"] = self._hk_list
            if self._details_only:
                credentials["jd_details_only"] = True
        if self._backup:
            credentials["jd_backup_cookie"] = self._backup
        if self._backup and not self._read_backup:
            alternate = self._alternate()
            try:
                await alternate.async_validate()
            except (CainiaoVerificationRequired, CainiaoRateLimitError, JdInternationalRedirect):
                raise
            except (CainiaoError, TimeoutError) as err:
                raise SessionImportError("jd_backup_invalid") from err
            credentials["jd_backup_cookie"] = alternate._cookie
        return ProviderValidation(self.account_id, self.account_hint, credentials)

    async def async_fetch_snapshot(
        self,
        account_name: str,
        *,
        detail_limit: int,
    ) -> ParcelSnapshot:
        try:
            result = await self._read_orders(account_name, detail_limit)
            if not result.jd_read_source and (result.parcels or result.order_summary):
                result.jd_read_source = self.site
            return result
        except JdLoginRequired:
            if not self._backup:
                raise
        # Only explicit expiry permanently promotes the other login.
        alternate = self._alternate()
        result = await alternate._read_orders(account_name, detail_limit, activating=True)
        if result.stale or (not result.parcels and not result.order_summary):
            raise CainiaoAuthError("京东主登录已失效，备用端未能确认订单，请重新认证")
        self._cookie, self._mobile = alternate._cookie, alternate._mobile
        self._backup, self.switched = "", True
        result.jd_read_source = alternate.site
        return result

    @property
    def site(self) -> str:
        return "mobile" if self._mobile else "desktop"

    def _alternate(self):
        return WebOrderClient(self._session, self.platform, {CONF_COOKIE: self._backup})

    async def _read_hk_details(self, name: str, limit: int, validating: bool) -> ParcelSnapshot:
        """Only a separately authorized desktop pair can access the HK order list."""
        limit = 3 if validating else min(3, max(0, limit))
        opts = {"site": "hk_desktop", "limit": limit, "cookies": parse_cookie_header(self._cookie),
                "hk_list": parse_cookie_header(self._hk_list)}
        result = await asyncio.to_thread(_render_orders, "jd", opts) if limit else {}
        state = result.get("state")
        if state == "check":
            raise CainiaoVerificationRequired("请在京东官网完成验证")
        if state == "limited":
            raise CainiaoRateLimitError("京东访问频繁，请稍后再试")
        if state == "login":
            if result.get("stage") in ("list", "detail"):
                raise JdPageLoginRequired(result["stage"])
            raise CainiaoAuthError("请检查京东香港站订单列表和国内详情页的登录状态")
        snapshot = self._rendered_snapshot(result, name) if state == "orders" else None
        if not snapshot or not snapshot.parcels:
            if state == "unsupported":
                reason, error = "renderer_unavailable", "jd_hk_renderer"
                message = "香港站需要可用的 Chromium 渲染环境。"
            elif state == "detail_redirect":
                reason, error = "hk_detail_redirect", "jd_hk_detail_redirect"
                message = "有订单跳离了京东详情页，未核实到运单。请在官网从列表打开详情，查看是否显示物流。"
            elif state == "no_waybill":
                reason, error = "hk_no_waybill", "jd_hk_no_waybill"
                message = "已核对到京东订单编号，详情中未识别到完整运单号。请在官网查看发货进度。"
            else:
                reason, error = "hk_incomplete", "jd_hk_unconfirmed"
                message = "香港站未核实到运单，数量未知。请检查详情读取上限和官网订单详情。"
            if validating:
                raise SessionImportError(error)
            snapshot = _snapshot(self.platform, self.account_id, name, [], partial=True, warning=message)
            snapshot.jd_order_state = reason
            return snapshot
        # The bounded scan cannot establish full account coverage.
        snapshot.partial = True
        snapshot.jd_order_state = "partial"
        snapshot.jd_read_source = "hk_desktop"
        snapshot.warning = f"香港站实验读取，每次最多核对 {limit} 笔详情，仅显示已核实的运单。"
        return snapshot

    async def _standby_orders(self, account_name: str, detail_limit: int) -> ParcelSnapshot | None:
        """Read the same account through a separately authorized domestic session once."""
        if not self._backup:
            return None
        alternate = self._alternate()
        try:
            result = await alternate._read_orders(account_name, detail_limit, activating=True)
        except (CainiaoVerificationRequired, CainiaoRateLimitError):
            raise
        except (CainiaoError, TimeoutError):
            return None
        # Never replace readable history with an unverified page shell.
        if result.stale or (not result.parcels and (result.partial or not result.order_summary)):
            return None
        self._read_backup = True
        self._backup_changed |= alternate._cookie != self._backup
        self._backup = alternate._cookie
        result.jd_read_source = alternate.site + "_backup"
        return result

    async def _read_orders(
        self, account_name: str, detail_limit: int, *, validating: bool = False, activating: bool = False
    ) -> ParcelSnapshot:
        """An empty desktop shell may require the normal JavaScript page."""
        if self._details_only:
            # The independently supplied details request is valid for details.jd.com only.
            return await self._read_hk_details(account_name, detail_limit, validating)
        if (self.browser_profile and self.site == "desktop" and not self._hk_list
                and not validating and not activating):
            # The browser owns the profile. Never read an external browser's storage
            # or copy cookies back from it. Reuse only this entry's domestic page.
            view = await asyncio.to_thread(
                _render_jd, parse_cookie_header(self._cookie), detail_limit, profile=self.browser_profile
            )
            state = view.get("state")
            self.profile_state = "active"
            if state == "login":
                raise JdLoginRequired("京东订单页要求登录，请在原条目重新认证")
            if state == "check":
                raise CainiaoVerificationRequired("请在京东订单页完成安全验证")
            if state == "limited":
                raise CainiaoRateLimitError("京东访问频繁，请稍后再试")
            snapshot = self._rendered_snapshot(view, account_name)
            if snapshot is not None:
                if view.get("details_blocked"):
                    snapshot.partial = True
                    snapshot.jd_order_state = "verification"
                    snapshot.warning = "京东订单详情需要验证，请在京东官网确认后刷新。"
                return snapshot
            self.profile_state = "unavailable"
            if state != "unsupported":
                raise CainiaoResponseError("京东独立浏览器暂未读到订单，请检查官网或关闭独立浏览器选项。")
        failure = None
        candidate = self._cookie
        state = ""
        try:
            async with asyncio.timeout(15):
                parcels, candidate = await self._fetch(account_name)
        except JdInternationalRedirect as err:
            if self._hk_list and err.hk_list_redirect and not activating:
                return await self._read_hk_details(account_name, detail_limit, validating)
            if err.domestic_fallback and not activating:
                recovered = await self._standby_orders(account_name, detail_limit if not validating else 2)
                if recovered is not None:
                    return recovered
            if validating or activating:
                raise
            snapshot = _snapshot(self.platform, self.account_id, account_name, [], partial=True, warning=str(err))
            snapshot.jd_order_state = "international_redirect"
            return snapshot
        except (CainiaoConnectionError, CainiaoResponseError, TimeoutError) as err:
            if self._mobile or not isinstance(err, CainiaoResponseError):
                raise
            failure = err
            parcels = []
        if not parcels and (failure is not None or not validating or
                            (not self._mobile and candidate != self._cookie)):
            site_args = () if self.site == "desktop" else (self.site,)
            rendered = await asyncio.to_thread(_render_jd, parse_cookie_header(candidate), detail_limit, *site_args)
            state = rendered.get("state")
            if state == "login" and self.site == "mobile":
                # The account check succeeded. A webview login wall is not proof of expiry.
                state = "mobile_no_waybill"
            if state == "login":
                if failure:
                    raise CainiaoAuthError("请在京东确认登录状态")
                raise JdLoginRequired("京东登录已失效，请重新登录")
            if state == "limited":
                raise CainiaoRateLimitError("京东访问频繁，请稍后再试")
            if state == "check":
                raise CainiaoVerificationRequired("请在京东订单页完成安全验证")
            snapshot = self._rendered_snapshot(rendered, account_name)
            if snapshot is not None:
                snapshot.jd_read_source = self.site
                if rendered.get("details_blocked"):
                    if activating:
                        raise CainiaoVerificationRequired("请在京东官网完成备用账号验证")
                    snapshot.partial = True
                    snapshot.jd_order_state = "verification"
                    snapshot.warning = "京东订单详情需要验证，请在京东官网确认后刷新。"
                else:
                    self._cookie = candidate
                return snapshot
            if failure is not None:
                raise CainiaoResponseError("京东订单页暂未加载，请稍后重试") from failure
            # A verified mobile account can still receive an unreadable order shell.
            # Try the separately configured domestic session once, without promoting it.
            can_retry = state in {"unsupported", "incomplete"} or (
                self._mobile and state in {"mobile_no_waybill", "unavailable"}
            )
            if can_retry and self._backup and not activating and not validating:
                recovered = await self._standby_orders(account_name, detail_limit)
                if recovered is not None:
                    if self._mobile:
                        self._cookie = candidate
                    return recovered
        if parcels or self._mobile:
            self._cookie = candidate
        if parcels:
            reason, message = "partial", "仅显示京东网页中可读取的运单，可能有遗漏。"
        elif state == "incomplete":
            reason, message = "list_incomplete", "京东未显示可核实的订单或明确的空列表，数量暂时未知。请对照官网「全部订单」，无需反复登录。"
        elif state == "unsupported":
            reason, message = "renderer_unavailable", "京东订单页需动态加载，当前 HA 环境缺少可用的 Chromium 或 Python 渲染环境，数量未知。"
        elif self._mobile:
            reason, message = "mobile_no_waybill", "京东手机网页已通过账号检查，但未读到运单，数量未知。请先核对国内订单页，无需反复登录。"
        else:
            reason, message = "page_unreadable", "京东网页未提供可读取的运单，数量暂时未知。请确认官网能看到订单，稍后刷新。"
        snapshot = _snapshot(self.platform, self.account_id, account_name, parcels, partial=True, warning=message)
        snapshot.jd_order_state = reason
        return snapshot


def create_provider_client(
    session: ClientSession,
    platform: str,
    data: dict[str, Any],
) -> ParcelProvider:
    """Build the provider client for one Home Assistant config entry."""

    if platform == PLATFORM_CAINIAO:
        return CainiaoClient(session, str(data.get(CONF_COOKIE, "")))
    if platform == PLATFORM_TAOBAO:
        return TaobaoClient(session, data)
    if platform == PLATFORM_JD:
        return WebOrderClient(session, platform, data)
    if platform == PLATFORM_PDD:
        return PinduoduoClient(session, data)
    if platform == PLATFORM_FENGCHAO:
        return FengchaoClient(session, data)
    if platform == PLATFORM_XIAOMI:
        return XiaomiClient(session, data)
    raise CainiaoResponseError(f"不支持的平台：{platform}")


async def async_validate_provider(
    session: ClientSession,
    platform: str,
    data: dict[str, Any],
) -> ProviderValidation:
    """Validate provider credentials and normalize data for a config entry."""

    client = create_provider_client(session, platform, data)
    if isinstance(client, CainiaoClient):
        result = await client.async_validate()
        return ProviderValidation(
            result.account_id,
            result.account_hint,
            {CONF_COOKIE: result.cookie},
        )
    return await client.async_validate()
