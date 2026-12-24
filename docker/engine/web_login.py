"""Parse a user-selected request from the official shopping site, as text only."""

from __future__ import annotations

import re
import shlex
from urllib.parse import unquote, urlsplit

from .api import CainiaoAuthError, format_cookie_header, parse_cookie_header
from .const import (
    CONF_ACCESS_TOKEN, CONF_COOKIE, PLATFORM_CAINIAO, PLATFORM_JD, PLATFORM_PDD, PLATFORM_TAOBAO, PROVIDERS,
)

LOGIN_PAGES = {
    key: PROVIDERS[key]["configuration_url"] for key in (PLATFORM_JD, PLATFORM_PDD)
}
_DOMAINS = {
    PLATFORM_TAOBAO: ("taobao.com",),
    PLATFORM_CAINIAO: ("taobao.com",),
    PLATFORM_JD: ("jd.com",),
    PLATFORM_PDD: ("pinduoduo.com", "pinduoduo.net", "yangkeduo.com"),
}
_COOKIE_PAIR = re.compile(r"[\w!#$%&'*+.^\x60|~-]+=")
_CONTINUATION = re.compile(r";[ \t]*\r?\n[ \t]*(?=" + _COOKIE_PAIR.pattern + r")")


class SessionImportError(CainiaoAuthError):
    """A translation key describing a local paste error, never the pasted data."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _unwrap(value: str) -> str:
    """Unwrap only a cookie continuation, never an unrelated header or request body."""
    return _CONTINUATION.sub("; ", value)


def manual_cookie(value: str) -> str:
    """Accept a Cookie field or its value, including a plain PDD token."""
    raw = re.sub(r"(?i)^cookie[ \t]*[:：]\s*", "", value.strip(), count=1)
    raw = _unwrap(raw)
    if (
        not raw or len(raw) > 65536 or len(raw.splitlines()) != 1
        or re.match(r"(?i)^curl(?:\.exe)?\s", raw)
        or re.match(r"^[\w-]+[ \t]*[:：]", raw)
    ):
        raise CainiaoAuthError("invalid_auth")
    return raw


def _check_origin(platform: str, source: str) -> None:
    try:
        url = urlsplit(source)
        if url.scheme == "https" and url.port in {None, 443} and url.username is None:
            host = url.hostname or ""
            if platform == "jd_hk_list":
                if host == "order.jd.hk" and url.path == "/center/list.action":
                    return
            elif any(host == d or host.endswith("." + d) for d in _DOMAINS[platform]):
                return
    except ValueError:
        pass
    raise SessionImportError("web_wrong_site")


def _browser_headers(platform: str, value: str) -> dict[str, str]:
    """Recognize copied DevTools fields even when the label is on its own line."""
    lines = _unwrap(value).splitlines()
    if len(lines) == 1 and _COOKIE_PAIR.match(lines[0]):
        return {"cookie": lines[0]}
    headers = {}
    for index, line in enumerate(lines):
        if not line.strip():
            break
        field = re.match(
            r"^\s*(request url|请求网址|请求 url|cookie|accesstoken)\s*[:：]\s*(.*)$", line, re.I
        )
        if not field:
            continue
        key, content = field[1].lower(), field[2].strip()
        if not content and index + 1 < len(lines):
            content = lines[index + 1].strip()
        if key == "cookie":
            if _COOKIE_PAIR.match(content):
                headers[key] = content
        elif key == "accesstoken":
            if content and not re.search(r"[\s:：;]", content):
                headers[key] = content
        else:
            _check_origin(platform, content)
            headers["origin_host"] = urlsplit(content).hostname or ""
            headers["origin_path"] = urlsplit(content).path
    return headers


def _request_fields(platform: str, value: str) -> dict[str, str]:
    """Discard the URL, unrelated headers, and body. Never contact a pasted URL."""
    value = value.strip()
    if not value or len(value) > 65536 or platform not in (*_DOMAINS, "jd_hk_list"):
        raise SessionImportError("web_missing_session")
    headers: dict[str, str] = {}
    if re.match(r"(?i)^curl(?:\.exe)?\s", value):
        # DevTools cURL (bash or cmd). Never run commands or read files.
        if '^"' in value:
            value = re.sub(r'\^(["&%|<>()^])', r'\1', value)
        value = re.sub(r"[\\^]\r?\n", " ", value)
        try:
            args = shlex.split(value)
        except ValueError:
            raise SessionImportError("web_wrong_site") from None
        # Edge may use --url or --url=. Only one request target is allowed.
        args = args[1:]
        if args[:1] == ["--url"]:
            args = args[1:]
        if not args:
            raise SessionImportError("web_wrong_site")
        target = args[0].removeprefix("--url=")
        if not target.lower().startswith("https://") or any(
            arg.lower().startswith(("http://", "https://", "--url="))
            or arg.lower() in {"curl", "curl.exe", "--url", "--next"} for arg in args[1:]
        ):
            raise SessionImportError("web_wrong_site")
        _check_origin(platform, target)
        headers["origin_host"] = urlsplit(target).hostname or ""
        headers["origin_path"] = urlsplit(target).path
        for match in re.finditer(
            r"""(?:^|\s)(-b|--cookie|-H|--header)(?:\s+|=)(['"])([^\r\n]*?)\2""", value
        ):
            if match[1] in {"-b", "--cookie"}:
                headers["cookie"] = match[3]
            else:
                key, _, content = match[3].partition(":")
                if key.strip().lower() in {"cookie", "accesstoken"}:
                    headers[key.strip().lower()] = content.strip()
    else:
        headers = _browser_headers(platform, value)
    raw_cookie = headers.get("cookie", "")
    if any(ord(c) < 32 and c != "\t" for c in raw_cookie):
        raise SessionImportError("web_no_cookie")
    return headers


def _jd_desktop_items(raw: str) -> dict[str, str]:
    """Do not pick one of several possible account or session values."""
    seen = set()
    for part in raw.split(";"):
        name, sep, _ = part.strip().partition("=")
        if sep and name in {"pin", "pt_pin", "thor"}:
            if name in seen:
                raise SessionImportError("jd_hk_pair")
            seen.add(name)
    return parse_cookie_header(raw)


def validate_jd_hk_pair(primary: str, listing: str, *, details_only: bool = False) -> None:
    """Require separate sessions, even if one field matches in two site-specific requests."""
    desktop, hk = _jd_desktop_items(primary), _jd_desktop_items(listing)
    if (not desktop.get("pin") or not desktop.get("thor") or not hk.get("thor")
            or desktop.get("pt_key") or hk.get("pt_key") or desktop == hk):
        raise SessionImportError("jd_hk_pair")
    # Only the explicitly scoped detail + list path has two independently
    # checked origins and no domestic list preflight. Never infer a domain.
    if desktop["thor"] == hk["thor"] and not details_only:
        raise SessionImportError("jd_hk_pair")
    for key in ("pin", "pt_pin"):
        if hk.get(key) and unquote(hk[key]) != unquote(desktop["pin"]):
            raise SessionImportError("web_mixed_accounts")


def _single_desktop_request(platform: str, value: str) -> dict[str, str]:
    """Reject combined requests before interpreting their login fields."""
    if (len(re.findall(r"(?im)^\s*curl(?:\.exe)?\s+", value)) > 1
            or len(re.findall(r"(?im)^\s*(?:request url|请求网址|请求 url)\s*[:：]", value)) > 1
            or len(re.findall(r"""(?i)(?:^|\s)(?:(?:-b|--cookie)(?:\s+|=)|['"]?cookie\s*[:：])""", value)) > 1):
        raise SessionImportError("jd_hk_pair")
    return _request_fields(platform, value)


def _desktop_fields(raw: str, pin: str) -> str:
    """Reject conflicting identities before discarding unrelated mobile fields."""
    items = _jd_desktop_items(raw)
    for key in ("pin", "pt_pin"):
        if items.get(key) and unquote(items[key]) != unquote(pin):
            raise SessionImportError("web_mixed_accounts")
    return format_cookie_header({k:v for k,v in items.items() if not k.lower().startswith("pt_")})


def import_jd_hk_pair(main: str, value: str) -> dict[str, str | bool]:
    """Bind list and detail requests to their own origins. Discard URLs and order IDs."""
    fields = _single_desktop_request("jd_hk_list", value)
    if fields.get("origin_host") != "order.jd.hk":
        raise SessionImportError("jd_hk_pair")
    if not main.strip():
        raise SessionImportError("jd_hk_details_required")
    first = _single_desktop_request(PLATFORM_JD, main)
    source = first.get("origin_host")
    if source == "details.jd.com":
        if first.get("origin_path") != "/normal/item.action":
            raise SessionImportError("web_wrong_site")
    elif source not in (None, "order.jd.com"):
        raise SessionImportError("web_wrong_site")
    raw = first.get("cookie", "")
    identity = _jd_desktop_items(raw)
    if not identity.get("pin") or not identity.get("thor"):
        raise SessionImportError("jd_hk_pair")
    primary = _desktop_fields(raw, identity["pin"])
    listing = _desktop_fields(fields.get("cookie", ""), identity["pin"])
    validate_jd_hk_pair(primary, listing, details_only=source == "details.jd.com")
    result: dict[str, str | bool] = {CONF_COOKIE:primary, "jd_hk_cookie":listing}
    if source == "details.jd.com":
        result["jd_details_only"] = True
    return result


def _jd_session(headers, cookies, source):
    """Select exactly one domestic session. Never try both or forward pasted URLs."""
    if source not in ("auto", "desktop", "mobile"):
        raise SessionImportError("web_jd_source")
    host = headers.get("origin_host")
    known = {"order.jd.com": "desktop", "trade.m.jd.com": "mobile", "o.m.jd.com": "mobile"}
    if host:
        if host not in known or source not in ("auto", known[host]):
            raise SessionImportError("web_jd_source")
        source = known[host]

    seen = {}
    for part in headers["cookie"].split(";"):
        name, sep, value = part.strip().partition("=")
        if sep and name in ("pt_key", "pt_pin", "thor", "pin"):
            if name in seen and seen[name] != value.strip():
                raise SessionImportError("web_mixed_accounts")
            seen[name] = value.strip()
    if cookies.get("pin") and cookies.get("pt_pin") and unquote(cookies["pin"]) != unquote(cookies["pt_pin"]):
        raise SessionImportError("web_mixed_accounts")
    desktop = cookies.get("thor") and cookies.get("pin")
    mobile = cookies.get("pt_key") and cookies.get("pt_pin")
    if source == "auto":
        source = "desktop" if desktop else "mobile"
    if source == "desktop" and desktop:
        # Keep the desktop request context, excluding any stale mobile session.
        return {CONF_COOKIE: format_cookie_header({
            k: v for k, v in cookies.items() if k not in ("pt_key", "pt_pin")
        })}
    if source == "mobile" and mobile:
        return {CONF_COOKIE: format_cookie_header({k: cookies[k] for k in ("pt_key", "pt_pin")})}
    raise SessionImportError("web_jd_incomplete")


def import_session(platform: str, value: str, *, jd_source: str = "auto") -> dict[str, str]:
    if platform not in _DOMAINS:
        raise SessionImportError("web_wrong_site")
    headers = _request_fields(platform, value)
    raw_cookie = headers.get("cookie", "")
    cookies = parse_cookie_header(raw_cookie)
    if not cookies and not (platform == PLATFORM_PDD and headers.get("accesstoken")):
        raise SessionImportError("web_no_cookie")
    if platform in (PLATFORM_TAOBAO, PLATFORM_CAINIAO):
        if not any(cookies.get(k) for k in (
            "unb", "lgc", "tracknick", "_nk_", "uid", "user_id", "cookie2", "_m_h5_tk",
            "sgcookie", "cookie17", "cookie1", "uc1", "_tb_token_",
        )):
            raise SessionImportError("web_taobao_incomplete")
        return {CONF_COOKIE: raw_cookie}
    if platform == PLATFORM_JD:
        return _jd_session(headers, cookies, jd_source)
    elif platform == PLATFORM_PDD:
        token = cookies.get("PDDAccessToken") or headers.get("accesstoken")
        if token and not re.search(r"[\s;]", token):
            keep = {"PDDAccessToken": token}
            for name in ("pdd_user_id", "pdduid"):
                if cookies.get(name):
                    keep[name] = cookies[name]
            return {CONF_ACCESS_TOKEN: token, CONF_COOKIE: format_cookie_header(keep)}
    raise SessionImportError("web_jd_incomplete" if platform == PLATFORM_JD else "web_pdd_incomplete")
