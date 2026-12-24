"""Constants for the GuoTrace integration.

GuoTrace is a GPL-3.0-only derivative of O96u/ParcelHelper.
"""

from __future__ import annotations

from datetime import timedelta

DOMAIN = "guotrace"
NAME = "裹迹 · GuoTrace"
VERSION = "0.11.15"

PLATFORMS = ["sensor"]

CONF_ACCOUNT_NAME = "account_name"
CONF_ACCOUNT_ID = "account_id"
CONF_PLATFORM = "platform"
CONF_COOKIE = "cookie"
CONF_ACCESS_TOKEN = "access_token"
CONF_PHONE = "phone"
CONF_SMS_CODE = "sms_code"
CONF_SERVICE_TOKEN = "service_token"
CONF_USER_ID = "user_id"
CONF_PHONE_NUMBERS = "phone_numbers"
CONF_DETAIL_LIMIT = "detail_limit"
CONF_CAINIAO_ENTRY = "cainiao_entry_id"
CONF_EXCLUDE_HIDDEN = "exclude_hidden"
CONF_PARCEL_ATTRIBUTES = "parcel_attributes"
CONF_INCLUDE_OTHER_SCOPES = "include_other_scopes"
DATA_COURIER = "courier"
COURIER_SERVICES = {"kuaidi100": "快递100", "kdniao": "快递鸟 1002", "kdniao_8001": "快递鸟 8001"}

PLATFORM_CAINIAO = "cainiao"
PLATFORM_TAOBAO = "taobao"
PLATFORM_JD = "jd"
PLATFORM_PDD = "pdd"
PLATFORM_FENGCHAO = "fengchao"
PLATFORM_XIAOMI = "xiaomi"


PROVIDERS: dict[str, dict[str, str]] = {
    PLATFORM_CAINIAO: {
        "name": "菜鸟",
        "default_account": "我的菜鸟",
        "configuration_url": "https://h5.m.taobao.com/mlapp/olist.html",
    },
    PLATFORM_TAOBAO: {
        "name": "淘宝订单",
        "default_account": "我的淘宝",
        "configuration_url": "https://h5.m.taobao.com/mlapp/olist.html",
    },
    PLATFORM_JD: {
        "name": "京东订单",
        "default_account": "我的京东",
        "configuration_url": "https://order.jd.com/center/list.action",
    },
    PLATFORM_PDD: {
        "name": "拼多多",
        "default_account": "我的拼多多",
        "configuration_url": "https://mobile.yangkeduo.com/orders.html",
    },
    PLATFORM_FENGCHAO: {
        "name": "丰巢",
        "default_account": "我的丰巢",
        "configuration_url": "https://www.fcbox.com/",
    },
    PLATFORM_XIAOMI: {
        "name": "小米快递",
        "default_account": "我的小米",
        "configuration_url": "https://account.xiaomi.com/",
    },
}

DEFAULT_PLATFORM = PLATFORM_CAINIAO
DEFAULT_ACCOUNT_NAME = PROVIDERS[DEFAULT_PLATFORM]["default_account"]
DEFAULT_DETAIL_LIMIT = 12
MIN_DETAIL_LIMIT = 0
MAX_DETAIL_LIMIT = 30

# The provider uses private mobile APIs and can rate-limit aggressive polling.
# Intentionally not exposed as a user option.
UPDATE_INTERVAL = timedelta(minutes=15)

DATA_COORDINATORS = "coordinators"
DATA_FRONTEND_REGISTERED = "frontend_registered"
DATA_WEBSOCKET_REGISTERED = "websocket_registered"

EVENT_UPDATED = f"{DOMAIN}_updated"
EVENT_PARCELS_CHANGED = f"{DOMAIN}_parcels_changed"
WS_TYPE_PACKAGES = f"{DOMAIN}/packages"
WS_TYPE_TIMELINE = f"{DOMAIN}/timeline"

CARD_URL = f"/{DOMAIN}/guotrace-card.js?v={VERSION}"
STATIC_URL = f"/{DOMAIN}"
DASHBOARD_URL_PATH = "guotrace-packages"
DASHBOARD_TITLE = "裹迹"

SOURCE_CAINIAO = "cainiao"

MTOP_APP_KEY = "12574478"
MTOP_BASE = "https://h5api.m.taobao.com/h5"
MTOP_LIST_API = "mtop.cainiao.lpc.packageservice.queryPdsPackageDataList"
MTOP_DETAIL_API = "mtop.cainiao.logisticsdetail.packages.pid.orderCode.mailNo.get"
MTOP_CP_API = "mtop.taobao.logisticsDetailTraceQueryService.queryCpByMailNo"
MTOP_TRACE_API = "mtop.taobao.logisticstracedetailservice.queryalltrace"

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/122.0 Mobile Safari/537.36"
)
