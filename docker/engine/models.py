"""Provider-neutral parcel models and conservative status classification.

The classification rules are adapted from O96u/ParcelHelper's lifecycle logic.
They deliberately distinguish a station's signature from collection by the
recipient and never let a stale pickup code override a terminal status.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from enum import StrEnum
import hashlib
import re
from typing import Any, Iterable


@dataclass
class DetailRotation:
    """Resume the bounded detail pass when the next sync recreates the client."""

    cursor: int = 0
    checked: set[str] = field(default_factory=set)

    def select(self, candidates, limit, parcels=None):
        self.checked.clear()
        size = len(candidates)
        if not size:
            self.cursor = 0
            return
        start = self.cursor % size
        for offset in range(min(size, max(0, limit))):
            index = (start + offset) % size
            candidate = candidates[index]
            parcel = candidate if parcels is None else parcels[candidate]
            self.checked.add(parcel.tracking_number.upper())
            self.cursor = (index + 1) % size
            yield candidate


class ParcelStatus(StrEnum):
    """Mutually exclusive normalized parcel lifecycle states."""

    PENDING_SHIPMENT = "pending_shipment"
    IN_TRANSIT = "in_transit"
    OUT_FOR_DELIVERY = "out_for_delivery"
    READY_FOR_PICKUP = "ready_for_pickup"
    DELIVERED = "delivered"
    PICKED_UP = "picked_up"
    RETURNED = "returned"
    EXCEPTION = "exception"
    CANCELLED = "cancelled"
    UNKNOWN = "unknown"


ACTIVE_STATUSES = {
    ParcelStatus.PENDING_SHIPMENT,
    ParcelStatus.IN_TRANSIT,
    ParcelStatus.OUT_FOR_DELIVERY,
    ParcelStatus.READY_FOR_PICKUP,
}
COMPLETED_STATUSES = {ParcelStatus.DELIVERED, ParcelStatus.PICKED_UP}
PROBLEM_STATUSES = {
    ParcelStatus.RETURNED,
    ParcelStatus.EXCEPTION,
    ParcelStatus.CANCELLED,
}

_PICKUP_EXCLUSIONS = (
    "快递员已取件",
    "快递员完成取件",
    "快递员取件",
    "揽收取件",
    "商家已取件",
    "商家完成取件",
    "驿站代签收",
    "代为签收",
    "待取件",
    "请取件",
    "未取件",
    "预约取件",
    "上门取件",
    "未完成取件",
    "取件未完成",
    "未成功取件",
    "取件失败",
    "取件取消",
    "等待取件",
    "取件完成后",
    "取件成功后",
    "取件成功前",
)
_PICKUP_CONFIRMATIONS = (
    "您已取件",
    "您已经取件",
    "您已成功取件",
    "您已取走",
    "本人已取件",
    "收件人已取",
    "用户已取件",
    "用户已取走",
    "取件成功",
    "取件完成",
    "已完成取件",
    "已从代收点取出",
    "已从驿站取出",
    "已从菜鸟驿站取出",
    "已从快递柜取出",
    "已从自提点取出",
    "包裹已取出",
    "包裹已取走",
    "包裹已被取走",
    "快件已被取走",
    "已领取",
    "已被领取",
)
# A signature explicitly recorded with a collection code differs from a
# station's handoff followed by instructions to use that code later.
_CODE_SIGNATURE = re.compile(
    r"已签收[，,！!。；;]*(?:"
    r"签收人[：:为]?凭取[件货]码(?:签收)?(?=$|[，,。！!；;])"
    r"|[（(]凭取[件货]码[）)])"
)
_CODE_INSTRUCTION = re.compile(
    r"(?:如|若|假设|请|待|未)[^，,。！!；;]{0,12}已签收"
    r"|(?:请|待|未|需|应|尽快|前往)[^，,。！!；;]{0,24}(?:取件|领取|取货|自提|取走)"
)
_PICKUP_AT_STATION = re.compile(
    r"(?:您|收件人|用户|本人)已在.{0,40}(?:驿站|代收点|自提点|快递柜|自提柜)完成取件"
)
_RETURN_TERMS = (
    "退回",
    "退件",
    "已退货",
    "退运",
    "原路返回",
    "RETURN",
    "REJECT",
)
_CANCEL_TERMS = ("取消", "已关闭", "CANCEL", "CLOSED")
_EXCEPTION_TERMS = (
    "异常",
    "丢失",
    "遗失",
    "破损",
    "拒收",
    "无法派送",
    "LOST",
    "EXCEPTION",
)
_STATION_TERMS = ("驿站", "代收点", "快递柜", "自提点", "自提柜", "取件点", "菜鸟驿站")
_STATION_HANDOFF_TERMS = (
    "已放至", "已放到", "已存入", "已投放", "已投递至", "已投递到",
    "已投至", "凭码领取", "凭码取件", "请凭取件码", "代收成功", "已妥投",
    "已派送至",
    "派送成功",
    "已签收",
    "代签收",
    "代为签收",
    "驿站签收",
    "快递柜签收",
    "已送达",
    "已到达",
    "已放入",
    "已存放",
    "已入库",
    "已暂存",
    "已代收",
    "待取件",
    "请取件",
    "送达代收点",
    "已到站",
    "待自提",
    "待领取",
    "已入柜",
)
_NOT_ARRIVED_TERMS = (
    "正在派送",
    "派送途中",
    "即将送达",
    "将送达",
    "预计送达",
    "预计到达",
    "即将到达",
    "尚未到达",
    "尚未入库", "尚未到站", "还未到站", "还未入库", "未入库", "请勿前往",
    "等待入库", "仍在途中", "正在发往", "即将入库", "派往", "预计将",
)
_PERSONAL_DELIVERY_TERMS = (
    "本人签收",
    "收件人签收",
    "本人已签收",
    "收件人已签收",
    "已交付收件人",
    "已送达收件人",
    "门口签收",
    "前台签收",
    "签收成功",
    "妥投",
)
_GENERIC_DELIVERY_TERMS = ("已签收", "已送达")
# Match whole provider codes. CONSIGN and ASSIGN are not signatures.
_DELIVERY_CODE = re.compile(r"(?<![A-Z0-9_])(?:SIGN|SIGNED|DELIVERED)(?![A-Z0-9_])", re.I)
_OUT_FOR_DELIVERY_TERMS = (
    "派送中",
    "正在派送",
    "派件中",
    "派送途中",
    "开始派送",
    "即将送达",
    "OUT_FOR_DELIVERY",
    "DELIVERING",
)
_PENDING_SHIPMENT_TERMS = (
    "待发货",
    "等待发货", "等待商家发货", "等待卖家发货", "商家备货中", "等待出库",
    "待出库", "待揽收", "等待快递员揽收", "等待快递公司揽收", "待寄出",
    "未发货",
    "已下单",
    "等待揽收",
    "PENDING_SHIPMENT",
    "WAIT_SEND",
    "NOT_SEND",
    "UNSEND",
)
_TRANSIT_TERMS = (
    "快递员已取件",
    "快递员完成取件",
    "商家已取件",
    "商家完成取件",
    "已揽收",
    "揽收成功",
    "已收寄", "已揽件", "收寄成功", "正发往", "已发出", "已出库", "待收货", "等待收货",
    "运输中",
    "转运中",
    "中转",
    "发往",
    "到达",
    "离开",
    "运输",
    "在途",
    "ACCEPT",
    "TRANSPORT",
    "IN_TRANSIT",
    "SHIPPING",
)


def _contains(text: str, terms: Iterable[str]) -> bool:
    upper = text.upper()
    return any(term.upper() in upper for term in terms)


def confirms_recipient_pickup(text: str) -> bool:
    """Return True only for an unequivocal recipient collection event."""

    if "凭取" in text and "已签收" in text:
        compact = "".join(text.split())
        if _CODE_SIGNATURE.search(compact) and not _CODE_INSTRUCTION.search(compact):
            return True

    for clause in re.split(r"[，,。；;！!\n]", text):
        value = clause.strip()
        if not value or value.startswith(("如", "若", "假如", "请", "等待")):
            continue
        if _contains(value, _PICKUP_EXCLUSIONS) or _contains(
            value, ("快递员", "快递小哥", "揽收员", "商家", "寄件人", "骑手")
        ):
            continue
        if value in {
            "本人取件", "用户取件", "收件人取件", "已取件", "已取走", "完成取件",
            "菜鸟驿站完成取件", "驿站完成取件",
        }:
            return True
        if _contains(value, _PICKUP_CONFIRMATIONS) or _PICKUP_AT_STATION.search(value):
            return True
    return False


def confirms_station_completion(text: str) -> bool:
    """Some carriers prefix even their final handover scan with the station channel."""
    message = re.sub(r"\s+", "", text)
    if not re.match(r"^(?:【驿站】|\[驿站\])(?:您的?)?(?:包裹|快件|快递)已签收", message):
        return False
    if _contains(message, ("代签", "代收", "待取", "取件码", "取货码", "请取件", "请您取件",
                           "待领取", "待自提", "已入柜", "已入库", "已放入", "请及时", "未妥投")):
        return False
    return bool(re.search(r"(?:您的?)?(?:快递|快件|包裹|邮件)已(?:经)?妥投", message))


def is_station_arrival(text: str) -> bool:
    """Return True when a station/locker has the parcel for collection."""

    value = text.strip()
    if not value or confirms_recipient_pickup(value) or confirms_station_completion(value):
        return False
    if _contains(value, _RETURN_TERMS) or _contains(value, _NOT_ARRIVED_TERMS):
        return False
    if _contains(value, ("待取件", "已到站", "待自提", "待领取", "已入柜", "请凭取件码领取", "请凭取货码领取")):
        return True
    # Some pickup shops are identified only by their address or collection instructions.
    if not _contains(value, ("已送达收件人", "快递员取件", "上门取件", "送达后", "到站后", "入库后")):
        instruction = (r"请(?:您)?(?:凭|出示)(?:(?:手机号码?|尾号|取件号)[^，,。；;]{0,16}取件"
                       r"|(?:取件码|取货码)[\s:：【】\[\]0-9A-Za-z－-]{0,22}(?:取件|领取))|扫码取件或通过取件号取件")
        if re.fullmatch(rf"(?:{instruction})[。！!]?", value):
            return True
        if (_contains(value, ("已送达", "已暂存", "已到达", "已存放", "已代收", "已入库", "取件地址"))
                and re.search(rf"请(?:您)?(?:及时|尽快|前往)取件|扫码取件|凭取货码.{{0,6}}领取|{instruction}", value)):
            return True
    return _contains(value, _STATION_TERMS) and (
        _contains(value, _STATION_HANDOFF_TERMS)
        or bool(re.search(r"(?:已由|已被|已放在|已送至).{0,42}(?:驿站|代收点|快递柜|自提柜|自提点)(?:.{0,10}代收)?", value))
        or bool(re.search(r"(?:驿站|快递柜|自提点).{0,16}(?:代收|妥投|已入库|已收取)", value))
    )


def _evidence(text: str) -> str:
    """Ignore reminders about possible future events and customer-service footers."""
    text = re.split(r"(?:^|[，,。！!；;\s]+)(?=如有|如遇|如未|如果|若有|若未|若您|温馨提示|如需|逾期将|超时将|若已)", text.strip(), maxsplit=1)[0]
    return re.sub(r"(?:如|若|如果|假如|等待|请在|尚未|并未|未)(?:您|用户|本人|收件人)?已?(?:签收|取件|妥投|送达)", "", text)


# Capture the whole labelled value, including redaction characters. A partial code
# must never become a shorter valid code. Contact masks outside the field are unrelated.
PICKUP_LABEL = r"(?:取件码|取货码|提货码|取件编号|取件号码?)\s*(?:[为是]\s*)?[:：]?\s*"
_TICKET = re.compile(
    PICKUP_LABEL + r"[【\[(（]?"
    r"([A-Za-z0-9_*＊•●·…－/-]+(?:[ \t]+[0-9*＊•●·…－/-]+)*(?:\.{2,})?)[】\])）]?"
)


def ticket_from_scan(message: str, tracking: str) -> str:
    """Accept a single explicitly labelled station ticket, never an arbitrary number."""
    if re.search(r"验证码|校验码|动态码|已失效|已作废|旧码|原取件码|取件码已隐藏", message):
        return ""
    codes = {m.replace("－", "-") for m in _TICKET.findall(message)}
    if len(codes) != 1:
        return ""
    code = codes.pop()
    if not re.fullmatch(r"[A-Za-z0-9]{1,8}(?:-[A-Za-z0-9]{1,8}){0,3}", code):
        return ""
    plain = code.replace("-", "")
    if not 3 <= len(plain) <= 12 or not any(ch.isdigit() for ch in plain):
        return ""
    if (plain.isdigit() and len(plain) > 8) or plain.upper() == tracking.replace("-", "").upper():
        return ""
    return code


def mask_scan_ticket(message: str) -> str:
    return _TICKET.sub("取件码已隐藏", message)


def normalize_status(
    raw_status: str,
    latest_event: str = "",
    pickup_code: str = "",
    pickup_station: str = "",
) -> ParcelStatus:
    """Map provider data to one mutually exclusive lifecycle state.

    Terminal and explicit timeline wording is evaluated before pickup codes.
    This fixes the old Android behavior where a stale code kept a signed parcel
    in the ready-for-pickup count forever.
    """

    status = _evidence(raw_status)
    event = _evidence(latest_event)
    text = " ".join(part for part in (status, event) if part)
    upper_status = status.upper()

    if confirms_recipient_pickup(event) or confirms_recipient_pickup(status):
        return ParcelStatus.PICKED_UP
    if upper_status in {"RETURN", "REJECT"} or _contains(text, _RETURN_TERMS):
        return ParcelStatus.RETURNED
    if upper_status in {"CANCEL", "CLOSED"} or _contains(text, _CANCEL_TERMS):
        return ParcelStatus.CANCELLED
    if upper_status in {"LOST", "EXCEPTION", "FAIL"} or _contains(text, _EXCEPTION_TERMS):
        return ParcelStatus.EXCEPTION

    personal = ("本人签收", "收件人签收", "本人已签收", "收件人已签收", "已交付收件人",
                "签收人：本人", "签收人:本人", "签收人是本人", "签收人：【本人】", "签收人：【家门口】",
                "已放在家门口", "已投递至家门口", "门口签收")
    if _contains(text, personal) or confirms_station_completion(latest_event) or confirms_station_completion(raw_status):
        return ParcelStatus.DELIVERED
    if is_station_arrival(event):
        return ParcelStatus.READY_FOR_PICKUP
    if _contains(text, _PERSONAL_DELIVERY_TERMS):
        return ParcelStatus.DELIVERED
    if is_station_arrival(status):
        return ParcelStatus.READY_FOR_PICKUP
    if status in {"已完成", "已收货", "交易成功", "确认收货", "已确认收货"}:
        return ParcelStatus.DELIVERED
    if _DELIVERY_CODE.search(text) or _contains(text, _GENERIC_DELIVERY_TERMS):
        return ParcelStatus.DELIVERED

    # These phrases describe the courier collecting a shipment from its sender,
    # never the recipient collecting it from a station. They must also beat a
    # stale pickup code left over from a previous provider snapshot.
    if _contains(
        text,
        ("快递员已取件", "快递员完成取件", "商家已取件", "商家完成取件"),
    ):
        return ParcelStatus.IN_TRANSIT
    if upper_status in {"DELIVERING", "DISPATCH", "派送中"} or _contains(text, _OUT_FOR_DELIVERY_TERMS):
        return ParcelStatus.OUT_FOR_DELIVERY
    if _contains(event, ("已揽收", "揽收成功", "已收寄", "已离开", "已发往", "已到达", "已出库")):
        return ParcelStatus.IN_TRANSIT
    if _contains(text, _PENDING_SHIPMENT_TERMS):
        return ParcelStatus.PENDING_SHIPMENT

    clean_code = pickup_code.strip()
    if clean_code and clean_code.casefold() not in {"0", "-1", "null", "none", "needsms", "need_sms"}:
        return ParcelStatus.READY_FOR_PICKUP
    if pickup_station.strip() and _contains(text, ("已到达", "已入库", "待取", "已放入")):
        return ParcelStatus.READY_FOR_PICKUP
    if _contains(text, _TRANSIT_TERMS):
        return ParcelStatus.IN_TRANSIT
    return ParcelStatus.UNKNOWN


# Compatibility name used by early GuoTrace fixtures and downstream tools.
classify_status = normalize_status


_CHINA_TIME = timezone(timedelta(hours=8))
_SHORT_SCAN = re.compile(r"\d{1,2}-\d{1,2} \d{1,2}:\d{2}(?::\d{2})?")


def _parse_event_time(value: str | None) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    if text.isdigit():
        if len(text) not in (10, 13) or not text.isascii():
            return None
        number = int(text)
        if not number:
            return None
        try:
            return datetime.fromtimestamp(number / (1000 if len(text) == 13 else 1), timezone.utc)
        except (OSError, OverflowError, ValueError):
            return None
    if _SHORT_SCAN.fullmatch(text):
        # A December scan seen in January belongs to the previous year. Use the
        # carrier clock, not the host timezone, and parse leap days with a year.
        now = datetime.now(_CHINA_TIME)
        fmt = "%Y-%m-%d %H:%M" + (":%S" if text.count(":") == 2 else "")
        for year in (now.year, now.year - 1):
            try:
                dt = datetime.strptime(f"{year}-{text}", fmt).replace(tzinfo=_CHINA_TIME)
            except ValueError:
                continue
            if dt.date() <= now.date():
                return dt
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00").replace("/", "-"))
    except ValueError:
        try:
            dt = datetime.strptime(text.replace("/", "-"), "%Y-%m-%d %H:%M:%S")
        except ValueError:
            return None
    return dt if dt.tzinfo else dt.replace(tzinfo=_CHINA_TIME)


def scan_time(value: str) -> str:
    """Resolve ambiguous formats once so browsers and HA use the same date."""
    text = str(value or "").strip()
    if text.isdigit() or _SHORT_SCAN.fullmatch(text):
        parsed = _parse_event_time(text)
        return parsed.astimezone(_CHINA_TIME).isoformat() if parsed else ""
    return text


@dataclass(slots=True, frozen=True)
class TrackingEvent:
    """One provider tracking event."""

    time: str = ""
    text: str = ""
    location: str = ""
    status_code: str = ""

    def as_dict(self) -> dict[str, str]:
        return {
            "time": scan_time(self.time),
            "text": mask_scan_ticket(self.text),
            "location": self.location,
            "status_code": self.status_code,
        }


def newest_event(events: Iterable[TrackingEvent]) -> TrackingEvent | None:
    """Pick the actual newest event even when the provider reverses arrays."""

    rows = list(events)
    if not rows:
        return None
    dated = [(parsed, item) for item in rows if (parsed := _parse_event_time(item.time))]
    if dated:
        return max(dated, key=lambda pair: pair[0])[1]
    return rows[0]


_LOCKER_CHANNEL = re.compile(r"^(?:【(?:自提柜|快递柜)】|\[(?:自提柜|快递柜)\])")


def confirms_locker_completion(events: list[TrackingEvent], latest: TrackingEvent) -> bool:
    """A distinct final locker receipt must be later than the deposit on this waybill."""
    text = re.sub(r"\s+", "", latest.text)
    if not _LOCKER_CHANNEL.match(text):
        return False
    text = _LOCKER_CHANNEL.sub("", text, count=1)
    if (not re.match(r"^(?:您的?)?(?:包裹|快件|快递)已签收(?:[，,。！!；;]|$)", text)
            or not re.search(r"(?:^|[，,。！!；;])(?:您的?)?(?:快递|快件|包裹|邮件)已(?:经)?妥投(?:[，,。！!；;]|$)", text)
            or _contains(text, ("代签", "代收", "待取", "待领", "待自提", "取件码", "取货码", "请取",
                                "请您取", "请及时", "入柜", "存放", "存入", "投放", "未妥投", "凭码"))
            or re.search(r"请.{0,15}(?:取件|领取|取出|取走|自提)", text)):
        return False
    final_at = _parse_event_time(latest.time)
    if not final_at:
        return False
    deposited = False
    for event in events:
        if event is latest:
            continue
        when = _parse_event_time(event.time)
        if when and (when > final_at or (when == final_at and event.text != latest.text)):
            return False
        if (when and when < final_at and _LOCKER_CHANNEL.match(event.text.strip())
                and _contains(event.text, ("已存放至", "已存放在", "已放入", "已入柜", "已存入", "已投放至"))):
            deposited = True
    return deposited


def mask_tracking_number(value: str) -> str:
    """Mask a tracking number while retaining enough characters to identify it."""

    text = value.strip()
    if len(text) <= 6:
        return "*" * len(text)
    return f"{text[:3]}{'*' * min(8, len(text) - 6)}{text[-3:]}"


@dataclass(slots=True)
class Parcel:
    """Normalized package record for one configured account."""

    account_id: str
    account_name: str
    tracking_number: str
    source: str = "cainiao"
    carrier: str = ""
    carrier_code: str = ""
    title: str = ""
    image_url: str = ""
    raw_status: str = ""
    canonical_status: ParcelStatus = ParcelStatus.UNKNOWN
    latest_event: str = ""
    latest_location: str = ""
    latest_time: str = ""
    estimated_delivery: str = ""
    signed_time: str = ""
    pickup_code: str = ""
    pickup_station: str = ""
    timeline: list[TrackingEvent] = field(default_factory=list)
    first_seen_at: str = ""
    last_seen_at: str = ""
    # Internal correlation only. Never send the source order number to the card.
    order_key: str = ""
    timeline_source: str = ""
    # Only the scope, never the recipient name or encrypted phone identifier.
    account_scope: str = ""
    # Order creation is a fallback for display retention, never a delivery event.
    order_time: str = ""
    origin_city: str = ""
    destination_city: str = ""
    next_station_eta: str = ""
    route_cities: list[str] = field(default_factory=list)
    predicted_cities: list[str] = field(default_factory=list)
    # Provider visibility is internal. Never turn a hidden list code back on from detail.
    pickup_withheld: bool = False
    pickup_source: str = ""
    manual_collection_at: str = ""

    @property
    def parcel_id(self) -> str:
        value = f"{self.account_id}:{self.tracking_number.upper()}".encode()
        return hashlib.sha256(value).hexdigest()[:24]

    def refresh_status(self) -> None:
        latest = newest_event(self.timeline)
        if latest is not None:
            listing, scanned = _parse_event_time(self.latest_time), _parse_event_time(latest.time)
            if listing and scanned and scanned < listing:
                latest = None
        # A generic signature can be the station accepting the parcel. Keep
        # the existing pickup evidence until the recipient's collection is clear.
        if (latest and self.canonical_status == ParcelStatus.READY_FOR_PICKUP
                and latest.text.strip().rstrip("。.!！").upper() in (*_GENERIC_DELIVERY_TERMS, "SIGN", "SIGNED", "DELIVERED")
                and not (confirms_recipient_pickup(self.raw_status)
                         or _contains(self.raw_status, _PERSONAL_DELIVERY_TERMS))):
            return
        if latest is not None:
            self.latest_event = latest.text or self.latest_event
            self.latest_location = latest.location or self.latest_location
            self.latest_time = latest.time or self.latest_time
        self.canonical_status = normalize_status(
            self.raw_status,
            self.latest_event,
            self.pickup_code,
            self.pickup_station,
        )
        if (latest and self.source in ("cainiao", "taobao")
                and self.canonical_status not in (ParcelStatus.PICKED_UP, ParcelStatus.EXCEPTION,
                                                  ParcelStatus.RETURNED, ParcelStatus.CANCELLED)
                and confirms_locker_completion(self.timeline, latest)):
            self.canonical_status = ParcelStatus.DELIVERED
            self.signed_time = latest.time
            self.pickup_code = ""
        if self.canonical_status in COMPLETED_STATUSES and latest and latest.time:
            if normalize_status("", latest.text) in COMPLETED_STATUSES:
                self.signed_time = latest.time
        if (self.canonical_status == ParcelStatus.READY_FOR_PICKUP and not self.pickup_code
                and not self.pickup_withheld and not self.timeline_source):
            self.pickup_code = ticket_from_scan(self.latest_event, self.tracking_number)

    def as_dict(self, *, include_sensitive: bool = True) -> dict[str, Any]:
        return {
            "parcel_id": self.parcel_id,
            "account_id": self.account_id,
            "account_name": self.account_name,
            "source": self.source,
            **({"account_scope": self.account_scope} if self.account_scope else {}),
            "tracking_number": self.tracking_number if include_sensitive else mask_tracking_number(self.tracking_number),
            "masked_tracking_number": mask_tracking_number(self.tracking_number),
            "carrier": self.carrier,
            "carrier_code": self.carrier_code,
            "title": self.title or "快递包裹",
            "image_url": self.image_url,
            "canonical_status": self.canonical_status.value,
            "raw_status": mask_scan_ticket(self.raw_status),
            "latest_event": mask_scan_ticket(self.latest_event),
            "latest_location": self.latest_location,
            "latest_time": scan_time(self.latest_time),
            "estimated_delivery": self.estimated_delivery,
            **({"origin_city": self.origin_city} if self.origin_city else {}),
            **({"destination_city": self.destination_city} if self.destination_city else {}),
            **({"next_station_eta": self.next_station_eta} if self.next_station_eta else {}),
            **({"route_cities": list(self.route_cities)} if self.route_cities else {}),
            **({"predicted_cities": list(self.predicted_cities)} if self.predicted_cities else {}),
            "signed_time": scan_time(self.signed_time),
            **({"manual_collection_at": self.manual_collection_at} if self.manual_collection_at else {}),
            **({"order_time": self.order_time} if self.order_time else {}),
            "pickup_code": (
                self.pickup_code if include_sensitive and not self.pickup_withheld
                and self.canonical_status == ParcelStatus.READY_FOR_PICKUP else ""
            ),
            "pickup_station": self.pickup_station,
            **({"pickup_source": self.pickup_source} if self.pickup_source and self.pickup_code
               and include_sensitive and not self.pickup_withheld
               and self.canonical_status == ParcelStatus.READY_FOR_PICKUP else {}),
            "timeline": [item.as_dict() for item in self.timeline],
            **({"timeline_source": self.timeline_source} if self.timeline_source else {}),
            "first_seen_at": self.first_seen_at,
            "last_seen_at": self.last_seen_at,
        }


def status_groups(status: ParcelStatus) -> tuple[str, ...]:
    """A parcel always belongs to its own status, total and at most one aggregate."""
    if status in ACTIVE_STATUSES:
        return ("total", "active", status.value)
    if status in COMPLETED_STATUSES:
        return ("total", "completed", status.value)
    if status in PROBLEM_STATUSES and status != ParcelStatus.EXCEPTION:
        return ("total", "exception", status.value)
    return ("total", status.value)


def count_statuses(parcels: Iterable[Parcel | dict[str, Any]]) -> dict[str, int]:
    """Compute counts with the same membership rules as entity details."""
    counts = dict.fromkeys(("total", "active", "completed", *(s.value for s in ParcelStatus)), 0)
    for parcel in parcels:
        raw = parcel.canonical_status if isinstance(parcel, Parcel) else parcel.get("canonical_status", "unknown")
        try:
            status = raw if isinstance(raw, ParcelStatus) else ParcelStatus(str(raw))
        except ValueError:
            status = ParcelStatus.UNKNOWN
        for group in status_groups(status):
            counts[group] += 1
    return counts


@dataclass(slots=True)
class ParcelSnapshot:
    """One account's fresh provider snapshot."""

    account_id: str
    account_name: str
    parcels: list[Parcel]
    updated_at: str
    platform: str = "cainiao"
    revision: int = 0
    partial: bool = False
    warning: str = ""
    order_summary: dict[str, int] = field(default_factory=dict)
    untracked_orders: list[dict[str, str]] = field(default_factory=list)
    stale: bool = False
    jd_order_state: str = ""
    jd_read_source: str = ""
    pdd_recent_state: str = ""
    pdd_history_state: str = ""

    @property
    def counts(self) -> dict[str, int]:
        return count_statuses(p for p in self.parcels if p.account_scope in ("", "direct"))

    def sensor_counts(self, include_other_scopes: bool) -> dict[str, int]:
        """Wider counting is opt-in and never reassigns a shipment to an owner."""
        return count_statuses(p for p in self.parcels if self.in_sensor_scope(p.account_scope, include_other_scopes))

    def in_sensor_scope(self, scope: str, include_other_scopes: bool) -> bool:
        return scope in ("", "direct") or (
            include_other_scopes is True and self.platform in ("cainiao", "taobao")
        )

    def scope_summary(self) -> dict[str, dict[str, int]]:
        """Aggregate pre-filter totals without retaining recipient information."""
        if self.platform not in ("cainiao", "taobao"):
            return {}
        totals = dict.fromkeys(("direct", "linked", "uncertain"), 0)
        pickups = totals.copy()
        for parcel in self.parcels:
            scope = parcel.account_scope or "direct"
            totals[scope] += 1
            if parcel.canonical_status == ParcelStatus.READY_FOR_PICKUP:
                pickups[scope] += 1
        return {"scope_counts": totals, "scope_ready_for_pickup": pickups}

    def coverage_notice(self, previous: ParcelSnapshot | None) -> str:
        """Flag an abrupt change without treating outdated parcels as current."""
        if previous is None or previous.account_id != self.account_id:
            return ""
        before, after = len(previous.parcels), len(self.parcels)
        difference = abs(before - after)
        if before == after or (after and (difference < 4 or difference * 5 < max(before, after) * 2)):
            return ""
        return f"上次 {before} 件，本次 {after} 件。平台返回范围可能有变化，请核对官方应用。"
