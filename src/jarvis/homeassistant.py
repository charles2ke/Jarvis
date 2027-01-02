"""Forward smart-home commands to the user's own Home Assistant, off by default.

Set ``JARVIS_HOME_ASSISTANT_ENABLED=1``, ``JARVIS_HOME_ASSISTANT_URL`` and
``JARVIS_HOME_ASSISTANT_TOKEN`` (a long-lived access token). The words are sent
to Home Assistant's conversation API, which decides what they mean, and its
answer is shown. The token is never sent over plain HTTP outside the local
network, through a proxy, or to another address by a redirect.
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
import socket
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Mapping, Optional

from jarvis.nl import VERBATIM_POLITE, flatten
from jarvis.notifications import flag

SKILL = "home-assistant"
ENABLE_ENV_VAR = "JARVIS_HOME_ASSISTANT_ENABLED"
URL_ENV_VAR = "JARVIS_HOME_ASSISTANT_URL"
TOKEN_ENV_VAR = "JARVIS_HOME_ASSISTANT_TOKEN"
TIMEOUT = 15.0
MAX_BYTES = 1_000_000
MAX_TEXT = 300

_LOCAL_NETWORKS = tuple(
    ipaddress.ip_network(network)
    for network in (
        "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",
        "127.0.0.0/8", "169.254.0.0/16",
        "fc00::/7", "fe80::/10", "::1/128",
    )
)

_END = r"\s*[?!.]*\s*$"
_THING = (
    r"(?:lights?|lamps?|bulbs?|fans?|switch(?:es)?|plugs?|sockets?|outlets?|heating|heater"
    r"|thermostat|radiators?|air\s*con(?:ditioning|ditioner)?|ac|tv|television|blinds?|curtains?"
    r"|shutters?|garage(?:\s+door)?|kettle|vacuum|sprinklers?|coffee\s+(?:machine|maker))"
)
PATTERNS = (
    VERBATIM_POLITE + r"(?:(?:ask|tell)\s+)?(?:home\s*assistant|my\s+(?:smart\s+)?home)"
    r"(?:\s+to|[,:])\s+(?P<command>.+?)" + _END,
    VERBATIM_POLITE + r"(?P<command>(?:turn|switch)\s+(?:on|off)\s+(?:[\w'-]+\s+){0,5}?" + _THING
    + r"(?:\s+(?:in|on|at)\s+(?:the\s+|my\s+)?[\w' -]+)?)" + _END,
    VERBATIM_POLITE + r"(?P<command>(?:turn|switch)\s+(?:[\w'-]+\s+){0,5}?" + _THING
    + r"(?:\s+in\s+(?:the\s+|my\s+)?[\w' -]+?)?\s+(?:on|off))" + _END,
    VERBATIM_POLITE + r"(?P<command>(?:dim|brighten)\s+(?:[\w'-]+\s+){0,5}?(?:lights?|lamps?)"
    r"(?:\s+(?:in|to|by)\s+[\w'% -]+)?)" + _END,
    VERBATIM_POLITE + r"(?P<command>(?:open|close)\s+(?:the|my)\s+(?:[\w'-]+\s+){0,3}?"
    r"(?:blinds?|curtains?|shutters?|garage(?:\s+door)?))" + _END,
    VERBATIM_POLITE + r"(?P<command>set\s+(?:the\s+|my\s+)?(?:[\w'-]+\s+){0,3}?"
    r"(?:thermostat|heating|heater|lights?|lamps?)\s+to\s+[\w'%°. -]+?)" + _END,
)


class HomeAssistantError(RuntimeError):
    """The command could not be sent; the message says why."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_: Any, **__: Any) -> None:
        return None


def _open(request: urllib.request.Request, timeout: float) -> Any:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
    return opener.open(request, timeout=timeout)


def _is_local(host: str) -> bool:
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return bool(re.fullmatch(r"[a-z][a-z0-9-]*(?:\.[a-z0-9-]+)*", host)) and (
            "." not in host or host.endswith((".local", ".lan", ".home.arpa", ".internal"))
        )
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    return any(address.version == network.version and address in network for network in _LOCAL_NETWORKS)


def _pin_http(url: str) -> tuple[str, str]:
    parts = urllib.parse.urlsplit(url)
    host = parts.hostname or ""
    lookup_host = host
    if "%" in host:
        address_text, separator, zone = host.partition("%25")
        try:
            scoped_address = ipaddress.IPv6Address(address_text)
        except ValueError:
            separator = ""
        if (
            not separator
            or not re.fullmatch(r"[A-Za-z0-9._~-]+", zone)
            or not scoped_address.is_link_local
        ):
            raise HomeAssistantError(f"{URL_ENV_VAR} must use a valid scoped IPv6 address.")
        lookup_host = f"{address_text}%{zone}"
    try:
        addresses = socket.getaddrinfo(lookup_host, parts.port or 80, type=socket.SOCK_STREAM)
        resolved = []
        for info in addresses:
            address = ipaddress.ip_address(info[4][0])
            if isinstance(address, ipaddress.IPv6Address):
                scope_id = info[4][3] if len(info[4]) > 3 else 0
                scope_id = scope_id or address.scope_id
                if address.is_link_local and not scope_id:
                    raise ValueError("link-local IPv6 address has no scope")
                if scope_id:
                    address_text = address.compressed.split("%", 1)[0]
                    address = ipaddress.IPv6Address(f"{address_text}%{scope_id}")
            resolved.append(address)
    except (OSError, ValueError):
        raise HomeAssistantError("the local Home Assistant address could not be resolved.") from None
    if not resolved or not all(_is_local(str(address)) for address in resolved):
        raise HomeAssistantError(f"{URL_ENV_VAR} must use https:// outside your local network.")
    address = str(resolved[0])
    if ":" in address:
        address = f"[{address.replace('%', '%25')}]"
    if parts.port is not None:
        address += f":{parts.port}"
    return urllib.parse.urlunsplit((parts.scheme, address, parts.path, "", "")), parts.netloc


def base_url(environ: Mapping[str, str]) -> str:
    """The configured address, refused when it could give the token away."""

    configured = (environ.get(URL_ENV_VAR) or "").strip().rstrip("/")
    try:
        parts = urllib.parse.urlsplit(configured)
        host = parts.hostname or ""
        local_host = host
        if parts.scheme == "http" and "%" in host:
            address_text, separator, zone = host.partition("%25")
            scoped_address = ipaddress.IPv6Address(address_text)
            if (
                not separator
                or not re.fullmatch(r"[A-Za-z0-9._~-]+", zone)
                or not scoped_address.is_link_local
            ):
                raise ValueError("invalid scoped IPv6 address")
            local_host = f"{address_text}%{zone}"
        valid = parts.scheme in ("http", "https") and host and parts.port != 0
    except ValueError:
        valid = False
    if not valid or re.search(r"\s", configured) or parts.query or parts.fragment:
        raise HomeAssistantError(f"{URL_ENV_VAR} must be an address such as http://homeassistant.local:8123.")
    if parts.username or parts.password:
        raise HomeAssistantError(f"{URL_ENV_VAR} must not contain a user name or password.")
    if parts.scheme == "http" and not _is_local(local_host):
        raise HomeAssistantError(f"{URL_ENV_VAR} must use https:// outside your local network.")
    return configured


def send(
    text: str,
    environ: Optional[Mapping[str, str]] = None,
    opener: Optional[Callable[..., Any]] = None,
) -> str:
    """Send ``text`` to Home Assistant and return what it answered."""

    values = os.environ if environ is None else environ
    url = base_url(values)
    host_header = None
    if urllib.parse.urlsplit(url).scheme == "http":
        url, host_header = _pin_http(url)
    token = (values.get(TOKEN_ENV_VAR) or "").strip()
    if not re.fullmatch(r"[\x21-\x7e]+", token):
        raise HomeAssistantError(f"{TOKEN_ENV_VAR} must hold a long-lived access token.")
    request = urllib.request.Request(
        f"{url}/api/conversation/process",
        data=json.dumps({"text": text, "language": "en"}).encode(),
        method="POST",
        headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
    )
    if host_header:
        request.add_unredirected_header("Host", host_header)
    try:
        with (opener or _open)(request, timeout=TIMEOUT) as response:
            answer = json.loads(response.read(MAX_BYTES).decode("utf-8", "replace"))
        response = answer["response"]
        speech = response["speech"]["plain"]["speech"]
    except urllib.error.HTTPError as exc:
        reason = {401: "it did not accept the token", 404: "it has no conversation API"}.get(
            exc.code, f"it answered with status {exc.code}"
        )
        raise HomeAssistantError(reason) from None
    except (OSError, urllib.error.URLError) as exc:
        reason = getattr(exc, "reason", None) or exc
        raise HomeAssistantError(f"it could not be reached ({reason})") from None
    except (ValueError, KeyError, TypeError):
        raise HomeAssistantError("its answer could not be read") from None
    said = flatten(re.sub(r"[\x00-\x1f\x7f-\x9f]", " ", str(speech)))[:500]
    if response.get("response_type") == "error":
        return f"Home Assistant could not do that: {said or 'no reason was given'}"
    return f"Home Assistant: {said or 'done.'}"


def handle(
    match: "re.Match[str]",
    context: Any,
    environ: Optional[Mapping[str, str]] = None,
    opener: Optional[Callable[..., Any]] = None,
) -> str:
    text = flatten(match["command"])
    if len(text) > MAX_TEXT:
        return f"Home Assistant commands can be at most {MAX_TEXT} characters; nothing was sent."
    if not flag(ENABLE_ENV_VAR, environ):
        return (
            f"I would ask Home Assistant to '{text}', but that is turned off, so nothing was sent. "
            f"Set {ENABLE_ENV_VAR}=1, {URL_ENV_VAR} and {TOKEN_ENV_VAR} to use your own "
            "Home Assistant."
        )
    if context is not None and context.notify is not None:
        context.notify("(asking Home Assistant...)")
    try:
        return send(text, environ, opener)
    except HomeAssistantError as exc:
        return f"I could not use Home Assistant: {str(exc).rstrip('.')}."
