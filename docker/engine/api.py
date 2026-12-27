"""Asynchronous Cainiao MTOP client used by GuoTrace.

Protocol details are adapted from O96u/ParcelHelper (GPL-3.0-only). The client
only uses the Home Assistant user's own authorized Taobao/Cainiao session.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from hashlib import md5, sha256
import json
import logging
import re
from http.cookies import SimpleCookie
from typing import Any, Iterable
from urllib.parse import unquote

from aiohttp import ClientError, ClientSession

from .const import (
    DEFAULT_USER_AGENT,
    MAX_DETAIL_LIMIT,
    MTOP_APP_KEY,
    MTOP_BASE,
    MTOP_CP_API,
    MTOP_DETAIL_API,
    MTOP_LIST_API,
    MTOP_TRACE_API,
    SOURCE_CAINIAO,
)
from .models import (
    COMPLETED_STATUSES,
    DetailRotation,
    Parcel,
    ParcelSnapshot,
    ParcelStatus,
    TrackingEvent,
    confirms_recipient_pickup,
    confirms_station_completion,
    confirms_locker_completion,
    ticket_from_scan,
    newest_event,
    scan_time,
)

_LOGGER = logging.getLogger(__name__)

_MAIL_RE = re.compile(r"^[A-Za-z0-9-]{8,48}$")
_ITEM_PATH = re.compile(
    r"(?:i[0-9]/(?:[0-9]+/)?)?[A-Za-z0-9_!-]{1,260}\.(?:jpg|jpeg|png|webp|gif|avif)",
    re.IGNORECASE,
)
_ITEM_FIELDS = {"itemPic", "item_pic", "allPicUrl", "recommendPackagePic", "recommend_package_pic"}
_IMAGE_KEYS = (
    "recommendPackagePic",
    "recommend_package_pic",
    "itemPic",
    "item_pic",
    "allPicUrl",
    "itemImage",
    "item_image",
    "imageUrl",
    "image_url",
    "picUrl",
    "pic_url",
    "thumbUrl",
    "thumb_url",
    "thumb_url",
    "goods_img",
)
_IDENTITY_KEYS = ("unb", "lgc", "tracknick", "_nk_", "uid", "user_id", "cookie2", "cna")
_TOKEN_KEYS = {
    "_m_h5_tk",
    "_m_h5_tk_enc",
    "t",
    "_tb_token_",
    "isg",
    "l",
    "tfstk",
}


class CainiaoError(Exception):
    """Base provider error."""


class CainiaoAuthError(CainiaoError):
    """The imported session is missing, expired, or belongs to no user."""


class CainiaoTokenError(CainiaoAuthError):
    """The parcel service did not issue a usable token refresh."""


class CainiaoSessionExpired(CainiaoAuthError):
    """The parcel service explicitly reported an expired session."""


class CainiaoVerificationRequired(CainiaoAuthError):
    """The official service requires interactive verification."""


class CainiaoRateLimitError(CainiaoError):
    """The provider temporarily rate-limited requests."""


class CainiaoConnectionError(CainiaoError):
    """Network or HTTP transport failed."""


class CainiaoResponseError(CainiaoError):
    """The provider returned an unsupported response."""


@dataclass(slots=True, frozen=True)
class AccountValidation:
    """Validated account identity and possibly refreshed cookie."""

    account_id: str
    account_hint: str
    cookie: str


def parse_cookie_header(cookie_header: str) -> dict[str, str]:
    """Parse a browser Cookie header without logging or exposing its values."""

    result: dict[str, str] = {}
    for section in cookie_header.replace("\r", "").replace("\n", "").split(";"):
        name, separator, value = section.strip().partition("=")
        if separator and name:
            result[name] = value.strip()
    return result


def format_cookie_header(cookies: dict[str, str]) -> str:
    """Serialize a cookie mapping for an HTTP Cookie request header."""

    return "; ".join(f"{key}={value}" for key, value in cookies.items() if key and value)


def extract_mtop_token(cookie_header: str) -> str:
    """Return the token prefix required by the MTOP signing algorithm."""

    value = parse_cookie_header(cookie_header).get("_m_h5_tk", "")
    return value.split("_", 1)[0]


def mtop_sign(token: str, timestamp: int | str, data_json: str) -> str:
    """Create the MTOP MD5 signature used by ParcelHelper."""

    source = f"{token}&{timestamp}&{MTOP_APP_KEY}&{data_json}".encode("utf-8")
    return md5(source, usedforsecurity=False).hexdigest()


def _mask_identity(value: str) -> str:
    text = unquote(value).strip()
    if not text:
        return "菜鸟账号"
    if len(text) <= 2:
        return f"{text[0]}*" if text else "菜鸟账号"
    return f"{text[0]}{'*' * min(6, len(text) - 2)}{text[-1]}"


def cookie_identity(cookie_header: str) -> tuple[str, str]:
    """Derive a stable opaque account id and a masked display hint."""

    cookies = parse_cookie_header(cookie_header)
    if not cookies:
        raise CainiaoAuthError("Cookie 为空")
    identity_name = next((name for name in _IDENTITY_KEYS if cookies.get(name)), "")
    if identity_name:
        material = f"{identity_name}={cookies[identity_name]}"
    else:
        stable = [(key, value) for key, value in cookies.items() if key not in _TOKEN_KEYS]
        if not stable:
            stable = list(cookies.items())
        material = json.dumps(sorted(stable), ensure_ascii=False, separators=(",", ":"))
    account_id = f"cainiao-{sha256(material.encode()).hexdigest()[:24]}"
    hint_value = next(
        (cookies.get(key, "") for key in ("tracknick", "_nk_", "lgc", "unb") if cookies.get(key)),
        "",
    )
    return account_id, _mask_identity(hint_value)


def _first(mapping: dict[str, Any] | None, keys: Iterable[str]) -> str:
    if not mapping:
        return ""
    for key in keys:
        value = mapping.get(key)
        if isinstance(value, (str, int, float)):
            text = str(value).strip()
            if text:
                return text
    return ""


def _mapping(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _list(value: Any) -> list[dict[str, Any]]:
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _payload(root: dict[str, Any]) -> dict[str, Any]:
    outer = _mapping(root.get("data"))
    inner = _mapping(outer.get("data"))
    return inner or outer


def _valid_https_url(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    text = value.strip().replace("\\/", "/")
    if text.startswith("//"):
        text = "https:" + text
    return text if text.lower().startswith("https://") else ""


def _cainiao_item_url(value: Any) -> str:
    """Resolve Cainiao product paths without treating arbitrary text as a URL."""
    if not isinstance(value, str):
        return ""
    text = value.strip().replace("\\/", "/")
    if _ITEM_PATH.fullmatch(text):
        return "https://img.alicdn.com/bao/uploaded/" + text
    if re.match(r"^http://(?:[a-z0-9-]+\.)*alicdn\.com/", text, re.IGNORECASE):
        return "https:" + text[5:]
    return _valid_https_url(text)


def _find_image(value: Any, depth: int = 0, *, cainiao: bool = False) -> str:
    if depth > 5:
        return ""
    if isinstance(value, dict):
        for key in _IMAGE_KEYS:
            if key not in value:
                continue
            parse = _cainiao_item_url if cainiao and key in _ITEM_FIELDS else _valid_https_url
            if image := parse(value[key]):
                return image
        for child in value.values():
            if isinstance(child, (dict, list)) and (image := _find_image(child, depth + 1, cainiao=cainiao)):
                return image
    elif isinstance(value, list):
        for child in value[:30]:
            if image := _find_image(child, depth + 1, cainiao=cainiao):
                return image
    return ""


def _pickup_code(value: str, tracking_number: str = "") -> str:
    code = value.strip()
    if code.casefold() in {"", "0", "-1", "null", "none", "needsms", "need_sms", "true", "false"}:
        return ""
    if tracking_number and code.casefold() == tracking_number.casefold():
        return ""
    if len(code) > 32 or re.search(r"[*＊•●·…\r\n]|\.{2,}|请查看|暂无|查看取件码|验证码|待生成", code):
        return ""
    return code


_MAIL_KEYS = ("mailNo", "mail_no", "waybillNo", "trackingNumber", "tracking_number")
_PICKUP_KEYS = (
    "stationOrderPickUpCode", "stationOrderPickupCode", "station_order_pick_up_code",
    "pickUpCode", "pickupCode", "pickup_code", "pick_code", "pickCode", "take_code",
)


def _pickup_withheld(row: dict[str, Any]) -> bool:
    return any(
        _first(part, ("showPickupCode", "showPickUpCode")).lower() in {"0", "false"}
        for part in (row, *(_mapping(row.get(key)) for key in (
            "packageStation", "package_station", "stationInfo", "pickupInfo", "pickUpInfo",
            "feature", "featureObj",
        )))
    )


def _station_ticket(row: dict[str, Any], tracking: str) -> str:
    """The station ticket has a distinct display flag from the generic pickup code."""
    station = _mapping(row.get("packageStation"))
    if station.get("showAuthCode") is not True:
        return ""
    if not tracking or _first(row, _MAIL_KEYS).upper() != tracking.upper():
        return ""
    if _pickup_withheld({k: v for k, v in row.items() if k not in ("showPickupCode", "showPickUpCode")}):
        return ""
    number = _first(station, _MAIL_KEYS)
    if number and number.upper() != tracking.upper():
        return ""
    code = _pickup_code(_first(station, ("authCode",)), tracking)
    plain = code.replace("-", "").replace("－", "")
    if (not re.fullmatch(r"[a-zA-Z0-9]{1,8}(?:[-－][a-zA-Z0-9]{1,8}){0,3}", code)
            or not 3 <= len(plain) <= 12 or not any(c.isdigit() for c in plain)
            or (plain.isdigit() and len(plain) > 8)
            or plain.upper() == tracking.upper().replace("-", "")):
        return ""
    return code


def _station_fields(row: dict[str, Any], tracking: str) -> tuple[str, str]:
    """Read only this shipment's advertised pickup fields, never a login authCode."""
    station_keys = ("packageStation", "package_station", "stationInfo", "pickupInfo", "pickUpInfo")
    parts = [(_mapping(row.get(k)), True) for k in station_keys]
    parts.extend((_mapping(row.get(k)), False) for k in ("feature", "featureObj"))
    parts.append((row, False))
    code = station = ""
    for part, is_station in parts:
        number = _first(part, _MAIL_KEYS)
        if not part or (number and number.upper() != tracking.upper()):
            continue
        if is_station:
            station = station or _first(part, ("pointName", "point_name", "stationName", "station_name", "name"))
        keys = _PICKUP_KEYS
        if is_station and (part.get("showAuthCode") is True or "showAuthCode" not in part):
            keys = (*keys, "authCode", "auth_code")
        if is_station:
            keys = (*keys, "showPickupCode")
        for key in keys:
            candidate = _first(part, (key,))
            if key == "showPickupCode" and candidate in {"0", "1"}:
                continue
            if key == "authCode" and part is row.get("packageStation") and "showAuthCode" in part:
                candidate = _station_ticket(row, tracking)
            if not code and (value := _pickup_code(candidate, tracking)):
                code = value
    return ("" if _pickup_withheld(row) else code), station


def _parse_datetime(value: str, *, default_tz: timezone = timezone.utc) -> datetime | None:
    text = value.strip()
    if not text:
        return None
    if text.isdigit():
        number = int(text)
        if number > 10_000_000_000:
            number //= 1000
        try:
            return datetime.fromtimestamp(number, timezone.utc)
        except (OSError, OverflowError, ValueError):
            return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=default_tz)
    except ValueError:
        pass
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y/%m/%d %H:%M:%S"):
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=default_tz)
        except ValueError:
            continue
    return None


_CAINIAO_TZ = timezone(timedelta(hours=8))
_SIGN_DATES = ("signedDate", "signedTime", "signTime", "deliveredTime")
_SIGN_CODES = {"SIGN", "SIGNED", "TMS_SIGN", "DELIVERED"}


def _recipient_signature(text: str) -> bool:
    """Only full statements, never station signatures or instructions."""
    return confirms_station_completion(text) or text.strip().rstrip("。.!！").strip() in {
        "本人签收", "本人已签收", "收件人签收", "收件人已签收",
    }


_STATUS_TEXT = {
    **dict.fromkeys(_SIGN_CODES, "已签收"),
    "CONSIGN": "已发货",
    "ACCEPT": "已揽收",
    "TRANSPORT": "运输中",
    "DELIVERING": "派送中",
    "FAILED": "物流异常",
}


def _cainiao_time(row: dict[str, Any], keys: Iterable[str], *, scan: bool = False) -> str:
    """Prefer an explicit date, then resolve yearless scans. Never infer a forecast year."""
    fallback = ""
    for key in keys:
        text = _first(row, (key,))
        if not text or (text.isdigit() and len(text) not in (10, 13)):
            continue
        dt = _parse_datetime(text, default_tz=_CAINIAO_TZ)
        if dt and dt.year >= 2000:
            return dt.astimezone(_CAINIAO_TZ).isoformat()
        if scan and not fallback and not text.isdigit():
            normalized = scan_time(text)
            if normalized != text:
                fallback = normalized
    return fallback


def _status_text(value: str) -> str:
    return _STATUS_TEXT.get(value.upper(), value)


def _cainiao_status(row: dict[str, Any]) -> str:
    status = _mapping(row.get("status"))
    text = _first(row, ("logisticsStatusDesc", "statusDesc")) or _first(status, ("statusDesc",))
    if text and text != "点击查看最新状态":
        return _status_text(text)
    code = _first(row, ("logisticsStatus", "packageStatus", "status", "statusCode", "latestStatus"))
    return _status_text(code or _first(status, ("statusCode",)))


ROUTE_FIELDS = ("origin_city", "destination_city", "route_cities", "predicted_cities",
                "estimated_delivery", "next_station_eta")


def _city_name(name: str) -> str:
    if re.fullmatch(r"[\u3400-\u9fff]{2,14}", name) and not re.search(
        r"街道|小区|社区|路|村|巷|号|小镇|楼|中心|仓库|门店|园区|快递|收货|地址", name
    ):
        return name
    return ""


def _forecast_text(text: str) -> str:
    if len(text) > 56 or re.search(r"\d{5}|电话|联系|地址|小区|收件|取件码|交易|确认收货|自动收货|https?://", text):
        return ""
    if re.search(r"今天|今日|明天|明日|后天|\d{1,2}(?:月|日|点|时|[:/-]\d)", text):
        return text
    return ""


def _daily_estimate(props: dict[str, Any], day: str) -> str:
    """Match a dated forecast only to that day's normalized probability."""
    by_day = _mapping(props.get("PREDICT_EVERY_DAY_PROB_DISTRIBUTION"))
    if not day or not by_day or len(by_day) > 31:
        return ""
    values = {}
    for key, value in by_day.items():
        if not re.fullmatch(r"\d{8}", str(key)) or not re.fullmatch(r"(?:0|1)(?:\.\d+)?", str(value)):
            return ""
        values[str(key)] = float(value)
    chance = values.get(day[:10].replace("-", ""))
    if not chance or chance >= 1 or not 0.98 <= sum(values.values()) <= 1.02:
        return ""
    label = ">99.9%" if chance >= .9995 else "<0.1%" if chance < .0005 else f"约{chance * 100:.1f}%"
    return f" · 当日概率{label}"


def _shipment_hints(*containers: dict[str, Any]) -> dict[str, Any]:
    """Only accept logistics fields. No recipient, phone, street address or GPS."""
    blocks = [
        obj for root in containers for obj in (
            root, _mapping(_mapping(root.get("packageDyn")).get("packageDynInfo")),
            *(_mapping(root.get(key)) for key in (
                "dynamicInfo", "dynInfo", "deliveryInfo", "predictInfo", "timeForecast", "time_forecast",
            ))
        ) if obj
    ]

    def city(*keys: str) -> str:
        for obj in blocks:
            if name := _city_name(_first(obj, keys)):
                return name
        return ""

    def forecast(*keys: str) -> str:
        for obj in blocks:
            for key in keys:
                text = _first(obj, (key,))
                if not text or len(text) > 56:
                    continue
                if text.isdigit():
                    if len(text) in (10, 13) and (stamp := _cainiao_time(obj, (key,))):
                        return stamp
                elif _forecast_text(text):
                    return text
        return ""

    result: dict[str, Any] = {
        "origin_city": city("senderCity", "senderCityName", "sendCity", "originCity", "sender_city"),
        "destination_city": city("receiverCity", "receiverCityName", "receiveCity", "destinationCity", "receiver_city"),
        "estimated_delivery": forecast(
            "estimatedDelivery", "estimatedDeliveryTime", "estimatedDeliveryDesc", "predictDeliveryTime",
            "estimateTime", "eta", "promiseTime", "time_forecast_desc", "timeForecastDesc",
            "predictArriveTime", "expectTimeDesc",
        ),
        "next_station_eta": forecast("nextStationEta", "nextStationTime", "nextNodeEta", "next_station_eta"),
    }
    for root in containers:
        ext = _mapping(root.get("extPackageAttr"))
        trace = _mapping(ext.get("TRACE_SERVICE"))
        for src, dst in (("START_TRACE_CODING", "origin_city"), ("END_TRACE_CODING", "destination_city")):
            if name := _city_name(_first(_mapping(trace.get(src)), ("cityName",))):
                result[dst] = name
        for src, dst in (("PAST_TRACE_CODING", "route_cities"), ("PREDICT_TRACE_CODING", "predicted_cities")):
            cities: list[str] = []
            for point in _list(trace.get(src))[:64]:
                name = _city_name(_first(point, ("cityName",)))
                if name and (not cities or name != cities[-1]):
                    cities.append(name)
            if cities:
                result[dst] = cities
        # This is the carrier's delivery estimate. Route progress, next-hop
        # confidence and the probability of delivery are different quantities.
        service = ext.get("TEMPORALITY_SERVICE")
        for item in _list(service) or [_mapping(service)]:
            if str(item.get("isShow", "")).lower() in ("false", "0"):
                continue
            props = _mapping(item.get("properties"))
            next_time = _cainiao_time(props, ("PREDICT_NEXT_POINT_CALENDAR",))
            if next_time:
                result["next_station_eta"] = next_time
            desc = _forecast_text(_first(item, ("desc",)))
            if desc and re.search("送达|送到|到货|签收|派送", desc) and not re.search("下一站|转运|中转|分拨", desc):
                day = _cainiao_time(item, ("date",))
                if day and re.search("今天|今日|明天|明日|后天", desc):
                    desc = re.sub("今天|今日|明天|明日|后天", datetime.fromisoformat(day).strftime("%m月%d日"), desc)
                if day and "%" not in desc and "概率" not in desc and re.search("送达|送到|到货|签收", desc):
                    if datetime.fromisoformat(day).strftime("%m月%d日") in desc:
                        desc += _daily_estimate(props, day)
                result["estimated_delivery"] = desc
                break
    if re.search("下一站|分拨|转运|中转", result["estimated_delivery"]):
        result["next_station_eta"] = result["next_station_eta"] or result["estimated_delivery"]
        result["estimated_delivery"] = ""
    return result


def _delivery_context(row: dict[str, Any]) -> tuple[str, tuple[str, str] | None]:
    """Keep recipient markers in this fetch only, never in the snapshot.

    These are observed list shapes, not an assertion about the purchaser.
    A linked phone can deliver to more than one person. A name, alias, masked
    number or the position of an account must never be sufficient on its own.
    """
    feature = _mapping(row.get("featureObj")) or _mapping(row.get("feature"))
    kind = _first(row, ("type",))
    bound = _first(feature, ("binding",)).lower() in ("1", "true")
    binding_type = _first(feature, ("bindingType",))
    if not kind and not bound and not binding_type:
        return "", None
    phone = _first(row, ("encryReceiverTel",))
    name = _first(row, ("receiverName",))
    contact = (phone, name) if (
        phone and not re.search(r"[*＊]", phone) and phone.lower() not in ("null", "0", "undefined")
        and len(re.sub(r"[\s*＊]", "", name)) >= 2
    ) else None
    if kind == "3" and not bound:
        return "direct", contact
    if kind == "2":
        if bound and binding_type == "0":
            return "linked", contact
        if not bound and binding_type == "1":
            return "uncertain", contact
    return "uncertain", None


def _assign_scopes(
    parcels: list[Parcel], pending: list[dict[str, str]],
    contexts: dict[str, tuple[str, tuple[str, str] | None]],
) -> None:
    """Resolve only exact matches inside one account, after all pages arrive."""
    if not any(scope for scope, _ in contexts.values()):
        return  # Older list formats without relationship metadata.
    contacts = {
        contact for scope, contact in contexts.values()
        if scope == "direct" and contact is not None
    }

    def resolve(key: str) -> str:
        scope, contact = contexts[key]
        if contact is not None and contact in contacts:
            return "direct"
        return scope or "uncertain"

    for parcel in parcels:
        parcel.account_scope = resolve(parcel.tracking_number.upper())
    for order in pending:
        order["account_scope"] = resolve(order["order_key"])


class CainiaoClient:
    """Minimal account-isolated Cainiao MTOP API client."""

    def __init__(
        self,
        session: ClientSession,
        cookie: str,
        *,
        user_agent: str = DEFAULT_USER_AGENT,
    ) -> None:
        self._session = session
        self._cookies = parse_cookie_header(cookie)
        if not self._cookies:
            raise CainiaoAuthError("Cookie 为空")
        self._user_agent = user_agent
        self._account_id, self._account_hint = cookie_identity(cookie)
        self._detail_cache: dict[str, dict[str, Any]] = {}
        self.rotation = DetailRotation()
        self.sync_stage = "sync"
        self.sync_issue = ""

    @property
    def cookie_header(self) -> str:
        return format_cookie_header(self._cookies)

    @property
    def account_id(self) -> str:
        return self._account_id

    @property
    def account_hint(self) -> str:
        return self._account_hint

    @property
    def platform(self) -> str:
        """Return the provider key used by the multi-platform coordinator."""

        return SOURCE_CAINIAO

    @property
    def credential_updates(self) -> dict[str, str]:
        """Return refreshed credentials that should be persisted by Home Assistant."""

        return {"cookie": self.cookie_header}

    @staticmethod
    def _update_set_cookies(cookies: dict[str, str], headers: Any, *, retry: bool = False,
                            staged: dict[str, str] | None = None) -> None:
        try:
            values = headers.getall("Set-Cookie", [])
        except (AttributeError, KeyError):
            values = [headers.get("Set-Cookie")] if headers else []
        changes: dict[str, str] = {}
        for value in values:
            if not isinstance(value, str) or not value or len(value) > 8192:
                continue
            if any(char in value for char in "\r\n\x00") or re.search(r";\s*Partitioned\b", value, re.I):
                continue
            parsed = SimpleCookie()
            try:
                # Priority is a browser scheduling hint. Keep every scope attribute.
                parsed.load(re.sub(r";[ \t]*Priority=(?:High|Medium|Low)[ \t]*(?=;|$)", "", value, flags=re.I))
            except Exception:  # pragma: no cover - defensive against malformed provider headers
                continue
            if len(parsed) != 1:
                continue
            name, morsel = next(iter(parsed.items()))
            if morsel["domain"].lower().removeprefix(".") not in (
                "", "taobao.com", "m.taobao.com", "h5api.m.taobao.com"
            ) or morsel["path"] != "/":
                continue
            if name in ("unb", "uid", "user_id", "userId"):
                if cookies.get(name) and morsel.value and unquote(cookies[name]) != unquote(morsel.value):
                    raise CainiaoAuthError("返回的账号不一致，请使用原账号重新认证")
                continue
            if name not in cookies and name not in _TOKEN_KEYS:
                continue
            try:
                expired = (int(morsel["max-age"]) <= 0 if morsel["max-age"] else
                           morsel["expires"] and parsedate_to_datetime(morsel["expires"]) <= datetime.now(timezone.utc))
            except (ValueError, TypeError, OverflowError):
                continue
            new_value = morsel.value
            if expired or new_value.lower() in {"", "deleted", "null"}:
                new_value = ""
            elif not re.fullmatch(r"[\x21\x23-\x2b\x2d-\x3a\x3c-\x5b\x5d-\x7e]{1,4096}", new_value):
                continue
            if name in changes and changes[name] != new_value:
                raise CainiaoResponseError("菜鸟返回了冲突的会话更新")
            changes[name] = new_value
        identity = next((key for key in _IDENTITY_KEYS if cookies.get(key)), None)
        for name, new_value in changes.items():
            if name == identity and unquote(cookies[name]) != unquote(new_value):
                raise CainiaoAuthError("菜鸟会话标识变化，请在原账号重新认证")
            if retry and name not in ("_m_h5_tk", "_m_h5_tk_enc"):
                # Never use a proposed session replacement to make the retry.
                # Only commit it if the original identity successfully authenticates.
                if staged is not None and cookies.get("unb") and name == "cookie2" and cookies.get(name) and new_value:
                    staged[name] = new_value
                elif staged is not None:
                    staged.pop(name, None)
                continue
            if not new_value:
                cookies.pop(name, None)
            else:
                cookies[name] = new_value

    async def _async_call(self, api: str, data: dict[str, Any]) -> dict[str, Any]:
        if not self._cookies:
            raise CainiaoAuthError("没有可用会话")
        url = f"{MTOP_BASE}/{api.lower()}/1.0/"
        data_json = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        last_code = ""
        original = self._cookies.copy()
        candidate = original.copy()
        staged: dict[str, str] = {}
        for attempt in range(3):
            timestamp = int(datetime.now(timezone.utc).timestamp() * 1000)
            previous_pair = (candidate.get("_m_h5_tk"), candidate.get("_m_h5_tk_enc"))
            cookie_header = format_cookie_header(candidate)
            old_token = extract_mtop_token(cookie_header)
            params = {
                "jsv": "2.7.4",
                "appKey": MTOP_APP_KEY,
                "t": str(timestamp),
                "sign": mtop_sign(old_token, timestamp, data_json),
                "api": api,
                "v": "1.0",
                "type": "originaljson",
                "dataType": "json",
                "data": data_json,
            }
            headers = {
                "Cookie": cookie_header,
                "User-Agent": self._user_agent,
                "Referer": "https://h5.m.taobao.com/",
                "Accept": "application/json",
            }
            try:
                async with self._session.get(
                    url,
                    params=params,
                    headers=headers,
                    allow_redirects=False,
                ) as response:
                    raw = await response.read()
                    if len(raw) > 8 * 1024 * 1024:
                        raise CainiaoResponseError("响应超过大小限制")
                    if response.status == 429:
                        raise CainiaoRateLimitError("菜鸟接口暂时限流")
                    if response.status in (401, 403):
                        raise CainiaoAuthError("会话失效或需要官方验证")
                    if response.status != 200:
                        raise CainiaoConnectionError(f"接口 HTTP {response.status}")
            except CainiaoError:
                raise
            except (ClientError, TimeoutError) as err:
                raise CainiaoConnectionError("连接菜鸟接口失败") from err
            try:
                root = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as err:
                raise CainiaoResponseError("接口未返回 JSON") from err
            if not isinstance(root, dict):
                raise CainiaoResponseError("接口响应结构无效")
            ret = root.get("ret")
            last_code = str(ret[0] if isinstance(ret, list) and ret else ret or "").upper()
            if last_code.startswith("SUCCESS"):
                candidate.update(staged)
                self._update_set_cookies(candidate, response.headers)
                if self._cookies == original:
                    self._cookies = candidate
                return root
            if "USER_VALIDATE" in last_code or "RGV587" in last_code:
                raise CainiaoVerificationRequired("平台要求安全验证，请先在淘宝或菜鸟官方页面完成验证")
            if "TRAFFIC_LIMIT" in last_code:
                raise CainiaoRateLimitError("菜鸟接口暂时限流")
            code = last_code.partition("::")[0]
            if "SESSION_EXPIRED" in code:
                raise CainiaoSessionExpired("菜鸟登录会话已过期")
            if "ILLEGAL_ACCESS" in code:
                raise CainiaoAuthError("会话失效，请重新导入 Cookie")
            if any(term in code for term in ("TOKEN_EMPTY", "TOKEN_EXPIRED", "TOKEN_EXOIRED")):
                # A renewal can change just the expiry suffix or the paired cookie.
                # A deletion, unrelated Set-Cookie or unchanged pair cannot renew it.
                self._update_set_cookies(candidate, response.headers, retry=True, staged=staged)
                current_pair = (candidate.get("_m_h5_tk"), candidate.get("_m_h5_tk_enc"))
                if (
                    attempt < 2 and current_pair != previous_pair
                    and extract_mtop_token(format_cookie_header(candidate))
                    and (current_pair[1] or not previous_pair[1])
                ):
                    continue
                raise CainiaoTokenError("菜鸟包裹服务未能完成令牌更新")
            if "API_NOT" in last_code or "API_UNAUTHORIZED" in last_code:
                raise CainiaoResponseError("菜鸟接口不存在或当前账号无权访问")
            raise CainiaoResponseError("菜鸟接口未返回可用数据")
        raise CainiaoResponseError("菜鸟接口重试失败")

    async def async_validate(self) -> AccountValidation:
        """Validate credentials with a real signed list call."""

        root = await self._async_call(
            MTOP_LIST_API,
            {
                "pageSize": 1,
                "currentPage": 1,
                "needTemporality": False,
                "needDynInfo": "{'needFindTemporality':true,'needAppointment':true}",
            },
        )
        if not isinstance(_payload(root).get("packages"), list):
            raise CainiaoResponseError("未找到包裹列表字段，接口结构可能已变化")
        return AccountValidation(self.account_id, self.account_hint, self.cookie_header)

    @staticmethod
    def _order_key(raw: dict[str, Any]) -> str:
        """Stable across Cainiao/Taobao views of the same purchase."""
        nested = _list(raw.get("guoguoBizPackInfoList"))
        for field in ("tradeId", "orderId", "orderCode", "packageId"):
            for row in (raw, *nested[:1]):
                value = _first(row, (field,))
                if value and value.lower() not in {"0", "-1", "null", "none", "undefined"}:
                    return sha256(f"guotrace-order:{field}:{value}".encode()).hexdigest()
        return ""

    @classmethod
    def _pending_order(cls, raw: dict[str, Any]) -> dict[str, str] | None:
        """Recognize a real pre-shipment order, never a generic malformed parcel."""
        key = cls._order_key(raw)
        status = _cainiao_status(raw).strip()
        if not key or status.upper() not in {
            "已下单", "待发货", "未发货", "等待发货", "等待卖家发货", "等待商家发货",
            "买家已付款", "买家已付款，等待卖家发货", "CREATE", "WAIT_SEND",
            "WAIT_SELLER_SEND_GOODS", "PENDING_SHIPMENT",
        }:
            return None
        state = _first(raw, ("tradeStatus", "orderStatus", "logisticsStatus")).upper()
        if state in {"CANCEL", "CANCELLED", "TRADE_CLOSED", "REFUNDED", "TRADE_FINISHED"}:
            return None
        items = _list(raw.get("packageItem"))
        goods = items[0] if items else {}
        nested = _list(raw.get("guoguoBizPackInfoList"))
        title = _first(goods, ("itemTitle", "item_title", "goodsName", "title")) or _first(
            _mapping(raw.get("featureObj")), ("recommendPackageTitle",)
        ) or _first(raw, ("itemTitle", "goodsName"))
        source = _first(raw, ("pkgSourceDesc", "orderSource"))
        if not title and not source and not _first(raw, ("tradeId", "orderId")):
            return None
        date = _cainiao_time(raw, ("orderCreateTime", "tradeCreateTime", "createTime"))
        if not date and nested:
            date = _cainiao_time(nested[0], ("orderCreateTime", "gmtCreate"))
        if not date:
            date = _cainiao_time(raw, ("logisticsGmtCreated", "gmtCreate"))
        return {
            "order_key": key,
            "title": title or "待发货订单",
            "source": "taobao" if source in {"淘宝", "天猫", "淘宝订单", "TAOBAO", "TMALL"} else "cainiao",
            "image_url": _find_image(items, cainiao=True) or _find_image(raw, cainiao=True),
            "status": "已下单" if status.upper() in {"CREATE", "已下单"} else "待发货",
            "date": date,
            "kind": "pending_shipment",
        }

    def _parse_package(self, raw: dict[str, Any], account_name: str) -> Parcel | None:
        tracking = _first(raw, ("mailNo", "mail_no", "trackingNumber", "waybillNo"))
        if (
            not _MAIL_RE.fullmatch(tracking)
            or not any(char.isdigit() for char in tracking)
            or tracking in {_first(raw, ("tradeId",)), _first(raw, ("orderId",))}
        ):
            return None
        code, station_name = _station_fields(raw, tracking)
        ticket = _station_ticket(raw, tracking)
        feature = _mapping(raw.get("feature"))
        items = _list(raw.get("packageItem"))
        first_item = items[0] if items else {}
        carrier_info = _mapping(raw.get("cpInfo"))
        logistics = _mapping(raw.get("logisticsCompany"))
        carrier = _first(
            raw,
            (
                "partnerName",
                "tpName",
                "cpName",
                "cp_name",
                "companyName",
                "logisticsCompanyName",
                "expressCompanyName",
                "expressName",
            ),
        ) or _first(carrier_info, ("cpName", "companyName", "name")) or _first(
            logistics, ("name", "companyName", "cpName")
        )
        carrier_code = _first(raw, ("partnerCode", "tpCode", "cpCode", "companyCode")) or _first(carrier_info, ("cpCode", "code"))
        title = _first(feature, ("recommendPackageTitle", "recommend_package_title")) or _first(
            first_item, ("itemTitle", "item_title", "goodsName", "title")
        )
        status = _cainiao_status(raw)
        latest = _first(raw, ("lastLogisticDetail", "latestTrace", "latestDesc", "structureLogisticDetail", "latestStatus"))
        signed_time = _cainiao_time(raw, _SIGN_DATES, scan=True)
        latest_time = _cainiao_time(
            raw, ("statusTime", "latestTime", "logisticsGmtModified", "updateTime", "gmtModified"), scan=True,
        )
        parcel = Parcel(
            account_id=self.account_id,
            account_name=account_name,
            tracking_number=tracking,
            source=SOURCE_CAINIAO,
            order_key=self._order_key(raw),
            carrier=carrier,
            carrier_code=carrier_code,
            title=title,
            image_url=_find_image(items, cainiao=True) or _find_image(raw, cainiao=True),
            raw_status=status,
            latest_event=_status_text(latest) or status,
            latest_location=_first(raw, ("latestLocation", "location")),
            latest_time=latest_time or signed_time,
            **_shipment_hints(raw),
            signed_time=signed_time,
            pickup_code=ticket or code,
            pickup_station=station_name,
            pickup_withheld=not ticket and _pickup_withheld(raw),
            first_seen_at=_cainiao_time(raw, ("logisticsGmtCreated", "createTime", "gmtCreate")),
            last_seen_at=datetime.now(timezone.utc).isoformat(),
        )
        parcel.refresh_status()
        return parcel

    @staticmethod
    def _parse_detail(root: dict[str, Any], tracking: str = "") -> dict[str, Any]:
        data = _mapping(root.get("data"))
        payload = _mapping(data.get("data")) or data
        containers: list[dict[str, Any]] = []
        result_list = _list(payload.get("result"))
        if len(result_list) > 1:
            matches = [row for row in result_list if tracking and _first(row, _MAIL_KEYS).upper() == tracking.upper()]
            if len(matches) != 1:
                return {}
            containers.append(matches[0])
        elif result_list:
            containers.append(result_list[0])
        result_mapping = _mapping(payload.get("result"))
        if result_mapping:
            containers.append(result_mapping)
        if len(result_list) <= 1:
            containers.extend((payload, data))
        numbers = {_first(row, _MAIL_KEYS).upper() for row in containers} - {""}
        if len(numbers) > 1 or (tracking and numbers and tracking.upper() not in numbers):
            return {}
        mail_no = next(iter(numbers), "")
        pickup_code = station = ""
        withheld = any(_pickup_withheld(row) for row in containers)
        if mail_no and not withheld:
            for row in containers:
                value, name = _station_fields(row, mail_no)
                pickup_code = pickup_code or value
                station = station or name
        carriers = list(containers)
        for container in containers:
            companies = _list(container.get("companyList"))
            carriers.extend(
                row for row in companies
                if len(companies) == 1 or (mail_no and _first(row, _MAIL_KEYS).upper() == mail_no)
            )
        company = next(
            (
                value
                for container in carriers
                if (value := _first(container, ("partnerName", "tpName", "cpName", "cp_name", "companyName", "logisticsCompanyName")))
            ),
            "",
        )
        carrier_code = next(
            (value for container in carriers if (value := _first(container, ("partnerCode", "tpCode", "cpCode", "companyCode", "brandCodeOrResCode", "brandCode", "resCode")))),
            "",
        )
        timeline: list[TrackingEvent] = []
        for container in containers:
            for key in ("detailList", "traceList", "transitList", "traces", "routeList"):
                events: list[TrackingEvent] = []
                for item in _list(container.get(key))[:100]:
                    event_code = _first(item, ("statusCode", "status", "code", "actionCode", "action"))
                    text = _first(
                        item,
                        ("standerdDesc", "standardDesc", "statusDesc", "desc", "content", "description"),
                    )
                    text = _status_text(text or event_code)
                    if not text:
                        continue
                    company = company or _first(item, ("tpName", "partnerName", "cpName"))
                    carrier_code = carrier_code or _first(item, ("tpCode", "partnerCode", "cpCode"))
                    events.append(
                        TrackingEvent(
                            time=_cainiao_time(
                                item, ("time", "ocurrTimeStr", "occurTimeStr", "statusTime", "gmtCreate"), scan=True,
                            ),
                            text=text,
                            location=_first(item, ("cityName", "city", "location", "address", "nodeName")),
                            status_code=event_code,
                        )
                    )
                if events:
                    timeline = events
                    break
            if timeline:
                break
        raw_status = next((text for row in containers if (text := _cainiao_status(row))), "")
        signed_time = next((dt for row in containers if (dt := _cainiao_time(row, _SIGN_DATES, scan=True))), "")
        if not signed_time:
            signed = newest_event(
                event for event in timeline
                if event.time and (event.status_code.upper() in _SIGN_CODES or event.text in ("已签收", "本人签收", "收件人已签收"))
            )
            if signed:
                signed_time = signed.time
        return {
            "mail_no": mail_no,
            "pickup_code": pickup_code,
            "pickup_withheld": withheld,
            "pickup_station": station,
            "carrier": company,
            "carrier_code": carrier_code,
            "timeline": timeline,
            "raw_status": raw_status,
            "image_url": _find_image(containers, cainiao=True),
            **_shipment_hints(*containers),
            "signed_time": signed_time,
        }

    async def async_pickup_detail(self, parcel: Parcel) -> tuple[list[TrackingEvent], str]:
        """Return a code only for the selected waybill in its own account."""
        detail = await self._async_detail(parcel.tracking_number)
        number = str(detail.get("mail_no") or "").upper()
        if number and number != parcel.tracking_number.upper():
            return [], ""
        events = detail.get("timeline") or []
        if not number or parcel.pickup_withheld or detail.get("pickup_withheld") or parcel.pickup_code:
            return events, ""
        latest = newest_event(events)
        listed = _parse_datetime(parcel.latest_time)
        traced = _parse_datetime(latest.time) if latest else None
        if latest and (not traced or (listed and traced < listed) or _recipient_signature(latest.text)
                       or confirms_locker_completion(events, latest)):
            return events, ""
        return events, _pickup_code(str(detail.get("pickup_code") or ""), number) or (
            ticket_from_scan(latest.text, number) if latest else ""
        )

    async def async_timeline(self, tracking_number: str) -> list[TrackingEvent]:
        """Read a selected shipment after checking its waybill."""
        detail = await self.async_shipping_detail(tracking_number)
        return detail.get("timeline") or []

    async def async_refresh_parcel(self, parcel: Parcel) -> bool:
        """Missing waybill echoes can enrich history, never prove a new state or code."""
        detail = await self._async_detail(parcel.tracking_number)
        number = str(detail.get("mail_no") or "").upper()
        if number and number != parcel.tracking_number.upper():
            return False
        if not number or parcel.canonical_status in COMPLETED_STATUSES:
            parcel.timeline = detail.get("timeline") or []
            return False
        if detail.get("pickup_code"):
            parcel.pickup_code = ""
        self._apply_detail(parcel, detail)
        return True

    def confirmed_pickup(self, parcel: Parcel, events: list[TrackingEvent]) -> Parcel | None:
        """Reconcile a waiting parcel only with explicit, dated recipient evidence."""
        latest = newest_event(events)
        if parcel.canonical_status != ParcelStatus.READY_FOR_PICKUP or not latest:
            return None
        if confirms_recipient_pickup(latest.text):
            expected = ParcelStatus.PICKED_UP
        elif _recipient_signature(latest.text) or confirms_locker_completion(events, latest):
            # Generic "已签收" may be a station accepting the parcel, not its recipient.
            expected = ParcelStatus.DELIVERED
        else:
            return None
        timestamp = _parse_datetime(latest.time)
        listed = _parse_datetime(parcel.latest_time)
        if not timestamp or (listed and timestamp < listed):
            return None
        updated = replace(parcel)
        self._apply_detail(updated, {"timeline": events})
        if updated.canonical_status != expected:
            return None
        key = parcel.tracking_number.upper()
        self._detail_cache[key] = {**self._detail_cache.get(key, {}), "timeline": events}
        return updated

    async def async_shipping_detail(self, tracking_number: str) -> dict[str, Any]:
        """Only expose logistics fields to an explicitly paired Pinduoduo entry."""
        detail = await self._async_detail(tracking_number)
        if detail.get("mail_no") and detail["mail_no"].upper() != tracking_number.upper():
            return {}
        return {key: detail.get(key) for key in ("carrier", "carrier_code", "timeline", *ROUTE_FIELDS)
                if key not in ROUTE_FIELDS or detail.get(key)}

    async def _async_detail(self, tracking_number: str) -> dict[str, Any]:
        first: dict[str, Any] = {}
        try:
            primary = await self._async_call(MTOP_DETAIL_API, {"mailNo": tracking_number})
            first = self._parse_detail(primary, tracking_number)
            if first.get("timeline"):
                return first
        except (CainiaoAuthError, CainiaoVerificationRequired, CainiaoRateLimitError):
            raise
        except CainiaoError:
            pass
        company_code = ""
        try:
            cp_result = await self._async_call(MTOP_CP_API, {"mailNo": tracking_number})
            data = _mapping(cp_result.get("data"))
            rows = _list(data.get("result"))
            if rows:
                company_code = _first(rows[0], ("tpCode", "cpCode"))
        except (CainiaoAuthError, CainiaoVerificationRequired, CainiaoRateLimitError):
            raise
        except CainiaoError:
            pass
        try:
            alternate = await self._async_call(
                MTOP_TRACE_API,
                {
                    "mailNo": tracking_number,
                    "cpCode": company_code,
                    "actor": "RECEIVER",
                    "isShowAllDetail": True,
                    "isShowExceptionDetail": True,
                    "isShowExpressMan": True,
                    "isShowConsignDetail": True,
                    "isShowDeliveryProgress": True,
                    "isShowStationProxyOrder": True,
                    "isShowServiceProvider": True,
                    "isStandard": True,
                    "isUnique": True,
                    "ignoreInvalidNode": True,
                },
            )
            second = self._parse_detail(alternate, tracking_number)
            for key, value in first.items():
                if not second.get(key) and value:
                    second[key] = value
            return second
        except (CainiaoAuthError, CainiaoVerificationRequired, CainiaoRateLimitError):
            raise
        except CainiaoError:
            return first

    @staticmethod
    def _apply_detail(parcel: Parcel, detail: dict[str, Any], *, cached: bool = False) -> None:
        number = str(detail.get("mail_no") or "").upper()
        if number and number != parcel.tracking_number.upper():
            return
        parcel.carrier = parcel.carrier or str(detail.get("carrier") or "")
        parcel.carrier_code = parcel.carrier_code or str(detail.get("carrier_code") or "")
        parcel.image_url = parcel.image_url or str(detail.get("image_url") or "")
        timeline = detail.get("timeline")
        waiting = parcel.canonical_status == ParcelStatus.READY_FOR_PICKUP
        recipient_time = ""
        if isinstance(timeline, list) and all(isinstance(item, TrackingEvent) for item in timeline):
            newest = newest_event(timeline)
            # A station's signature can precede the recipient's collection by days.
            # An older or undated station trace must not reopen a collected parcel.
            collected = parcel.canonical_status == ParcelStatus.PICKED_UP
            listed_at = _parse_datetime(parcel.signed_time or parcel.latest_time)
            if collected:
                listed_at = _parse_datetime(parcel.latest_time) or listed_at
            traced_at = _parse_datetime(newest.time) if newest else None
            if waiting:
                # A station's signed_time may predate a newer waiting event.
                listed_at = max(
                    (dt for dt in (listed_at, _parse_datetime(parcel.latest_time)) if dt),
                    default=None,
                )
                if newest and (_recipient_signature(newest.text) or confirms_locker_completion(timeline, newest)):
                    if not traced_at:
                        return
                    recipient_time = newest.time
            if collected and (not traced_at or (listed_at and traced_at <= listed_at)):
                return
            if listed_at and traced_at and traced_at < listed_at:
                return
            if cached and parcel.raw_status and not traced_at:
                return
            parcel.timeline = timeline
        for key in ROUTE_FIELDS:
            if cached and (getattr(parcel, key) or key not in ("origin_city", "destination_city", "route_cities")):
                continue
            if detail.get(key):
                setattr(parcel, key, detail[key])
        # A withheld detail must not reintroduce a ticket through the scan text.
        if detail.get("pickup_withheld") and (number or not parcel.pickup_code):
            parcel.pickup_withheld = True
            parcel.pickup_code = ""
        if number and not cached and not parcel.pickup_withheld and parcel.canonical_status not in COMPLETED_STATUSES:
            parcel.pickup_station = parcel.pickup_station or str(detail.get("pickup_station") or "")
            parcel.pickup_code = parcel.pickup_code or _pickup_code(str(detail.get("pickup_code") or ""), number)
        parcel.signed_time = recipient_time or parcel.signed_time or str(detail.get("signed_time") or "")
        detail_status = str(detail.get("raw_status") or "")
        if detail_status and (not cached or not parcel.raw_status):
            parcel.raw_status = detail_status
        parcel.refresh_status()

    async def async_fetch_snapshot(
        self,
        account_name: str,
        *,
        detail_limit: int,
    ) -> ParcelSnapshot:
        """Fetch a fresh package list and enrich a bounded rotating subset."""

        parcels: list[Parcel] = []
        seen: set[str] = set()
        pending: dict[str, dict[str, str]] = {}
        contexts: dict[str, tuple[str, tuple[str, str] | None]] = {}
        shipped: set[str] = set()
        partial = False
        warning = ""
        skip_details = False
        self.sync_issue = ""
        for page in range(1, 11):
            self.sync_stage = "list" if page == 1 else "page"
            try:
                root = await self._async_call(
                    MTOP_LIST_API,
                    {
                        "pageSize": 50,
                        "currentPage": page,
                        "needTemporality": True,
                        "needDynInfo": "{'needFindTemporality':true,'needAppointment':true}",
                    },
                )
            except CainiaoTokenError:
                if page == 1:
                    raise
                partial = skip_details = True
                self.sync_issue = "token_refresh"
                warning = "后续分页的临时令牌更新未完成，已保留本次读到的包裹。请等待下次同步。"
                break
            except CainiaoAuthError:
                # Explicit sign-out, identity changes and verification must stop all requests.
                raise
            except CainiaoRateLimitError:
                if page == 1:
                    raise
                partial = skip_details = True
                self.sync_issue = "limited"
                warning = "后续分页被限流，已保留本次读到的包裹。请等待下次同步。"
                break
            except CainiaoError:
                if page == 1:
                    raise
                partial = True
                warning = "后续分页失败，本次仅展示已成功读取的页面"
                break
            body = _payload(root)
            entries_value = body.get("packages")
            if not isinstance(entries_value, list):
                if page == 1:
                    raise CainiaoResponseError("未找到包裹列表字段，接口结构可能已变化")
                partial = True
                warning = "后续分页缺少包裹列表，仅显示已读取的页面。"
                break
            entries = _list(entries_value)
            if page == 1 and entries_value and not entries:
                raise CainiaoResponseError("包裹列表中没有可识别的记录")
            if page == 1 and len(entries) >= 50 and "totalPage" not in body:
                partial = True
                warning = "本页已满，平台未提供总页数，历史记录可能不完整。"
            if page > 1 and not entries:
                partial = True
                warning = "平台提前返回了空页，部分历史记录可能缺失。"
                break
            size_before = len(seen) + len(pending)
            skipped = len(entries) != len(entries_value)
            for raw in entries:
                parcel = self._parse_package(raw, account_name)
                if parcel is None:
                    if order := self._pending_order(raw):
                        pending.setdefault(order["order_key"], order)
                        contexts.setdefault(order["order_key"], _delivery_context(raw))
                    else:
                        skipped = True
                    continue
                if parcel.order_key:
                    shipped.add(parcel.order_key)
                key = parcel.tracking_number.upper()
                if key in seen:
                    continue
                seen.add(key)
                contexts[key] = _delivery_context(raw)
                if cached := self._detail_cache.get(key):
                    self._apply_detail(parcel, cached, cached=True)
                parcels.append(parcel)
            if skipped:
                partial = True
                warning = "平台返回的部分记录缺少有效运单信息，已跳过。"
            try:
                total_pages = max(1, int(str(body.get("totalPage", 1))))
            except ValueError:
                total_pages = 1
                partial = True
                warning = "平台未提供有效页数，仅显示已读取的页面。"
            if page == 1 and not entries and total_pages > 1:
                raise CainiaoResponseError("平台返回了空首页但仍有后续分页，请稍后重试")
            if entries and len(seen) + len(pending) == size_before:
                if not seen and not pending:
                    raise CainiaoResponseError("包裹列表中没有可识别的运单")
                partial = True
                warning = "平台返回重复或无效分页，部分历史记录可能缺失。"
                break
            if page >= total_pages or not entries:
                break
            if page == 10:
                partial = True
                warning = "账号包裹超过 10 页，本次仅读取前 10 页"

        untracked = [order for key, order in pending.items() if key not in shipped]
        _assign_scopes(parcels, untracked, contexts)
        contexts.clear()
        self._detail_cache = {key: value for key, value in self._detail_cache.items() if key in seen}
        limit = max(0, min(MAX_DETAIL_LIMIT, int(detail_limit)))
        candidates = [
            parcel
            for parcel in parcels
            if parcel.canonical_status not in COMPLETED_STATUSES
        ]
        # The Docker adapter spends unused slots on history after it has checked
        # the account identity and hidden IDs, without reclassifying signed items.
        if candidates and limit and not skip_details:
            self.sync_stage = "detail"
            for parcel in self.rotation.select(candidates, limit):
                try:
                    detail = await self._async_detail(parcel.tracking_number)
                except CainiaoTokenError:
                    partial = True
                    self.sync_issue = "token_refresh"
                    warning = "轨迹详情的临时令牌更新未完成，已保留包裹列表。请等待下次同步。"
                    break
                except CainiaoRateLimitError:
                    partial = True
                    self.sync_issue = "limited"
                    warning = warning or "轨迹详情被限流，包裹列表仍可用"
                    break
                except (CainiaoAuthError, CainiaoVerificationRequired):
                    raise
                except CainiaoError as err:
                    _LOGGER.debug("Unable to enrich parcel (%s)", type(err).__name__)
                    continue
                number = str(detail.get("mail_no") or "").upper()
                if number and number != parcel.tracking_number.upper():
                    continue
                self._detail_cache[parcel.tracking_number.upper()] = detail
                self._apply_detail(parcel, detail)
                # An older detail must not regress a newer list status. Its
                # historical scans still belong on the map and in the timeline.
                if not parcel.timeline and detail.get("timeline"):
                    parcel.timeline = detail["timeline"]
                for key in ("origin_city", "destination_city", "route_cities"):
                    if not getattr(parcel, key) and detail.get(key):
                        setattr(parcel, key, detail[key])

        untracked.sort(key=lambda row: row["date"], reverse=True)
        updated_at = datetime.now(timezone.utc).isoformat()
        return ParcelSnapshot(
            account_id=self.account_id,
            account_name=account_name,
            parcels=parcels,
            updated_at=updated_at,
            untracked_orders=untracked,
            order_summary={"without_tracking": sum(
                order.get("account_scope", "direct") == "direct" for order in untracked
            )} if untracked else {},
            partial=partial,
            warning=warning,
        )
