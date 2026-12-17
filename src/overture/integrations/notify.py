"""The body each notification service takes, chosen by the ``NOTIFY_URL`` it is sent to.

Discord, Slack, Telegram, Gotify and ntfy.sh webhooks are recognised by their
address and get the body their API documents. Any other URL gets the JSON an
Apprise API server takes, which reaches every service Apprise supports.
"""

lazy import re
lazy from collections.abc import Callable
lazy from dataclasses import dataclass
lazy from enum import StrEnum
lazy from urllib.parse import parse_qs, urlsplit

lazy from overture.domain import NotifyService
lazy from overture.integrations.http import RequestOptions

#: A Discord webhook's path, with or without an API version.
_DISCORD_WEBHOOK = re.compile(r"^/api(?:/v\d+)?/webhooks/")
#: The longest message Discord and Telegram accept, in characters.
_DISCORD_LIMIT = 2000
_TELEGRAM_LIMIT = 4096


class NotifyLevel(StrEnum):
    """How a notification reads; the values are Apprise's notification types."""

    SUCCESS = "success"
    WARNING = "warning"
    FAILURE = "failure"


@dataclass(frozen=True, slots=True)
class NotifyMessage:
    """One notification, before a service's format is applied."""

    title: str
    body: str
    level: NotifyLevel


def notify_service(url: str) -> NotifyService:
    """Return the service *url* is a webhook of."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    path = parts.path.rstrip("/")
    if (
        host in {"discord.com", "discordapp.com"} or host.endswith(".discord.com")
    ) and _DISCORD_WEBHOOK.match(path):
        return NotifyService.DISCORD
    if host == "hooks.slack.com":
        return NotifyService.SLACK
    if host == "api.telegram.org" and path.endswith("/sendMessage"):
        return NotifyService.TELEGRAM
    if host == "ntfy.sh":
        return NotifyService.NTFY
    if path.endswith("/message") and "token" in parse_qs(parts.query):
        return NotifyService.GOTIFY
    return NotifyService.APPRISE


def _discord(message: NotifyMessage) -> RequestOptions:
    # An error can quote "@everyone"; a notification pings no one.
    return {
        "json": {
            "content": _fit(f"**{message.title}**", message.body, _DISCORD_LIMIT),
            "allowed_mentions": {"parse": []},
        }
    }


def _slack(message: NotifyMessage) -> RequestOptions:
    # Slack reads <...> as links and mentions such as <!channel>.
    title, body = _slack_text(message.title), _slack_text(message.body)
    return {"json": {"text": f"*{title}*\n{body}"}}


def _telegram(message: NotifyMessage) -> RequestOptions:
    # The chat comes from the URL's chat_id parameter.
    return {"json": {"text": _fit(message.title, message.body, _TELEGRAM_LIMIT)}}


def _gotify(message: NotifyMessage) -> RequestOptions:
    return {
        "json": {
            "title": message.title,
            "message": message.body,
            "priority": 8 if message.level is NotifyLevel.FAILURE else 5,
        }
    }


def _ntfy(message: NotifyMessage) -> RequestOptions:
    # ntfy publishes the request body to the URL's topic as is.
    # Titles are Overture's own words, so they fit in a header.
    return {
        "content": message.body.encode(),
        "headers": {"Title": message.title, "Tags": _NTFY_EMOJI[message.level]},
    }


def _apprise(message: NotifyMessage) -> RequestOptions:
    return {
        "json": {
            "title": message.title,
            "body": message.body,
            "type": message.level.value,
        }
    }


#: How each service is sent a message.
_REQUESTS: frozendict[NotifyService, Callable[[NotifyMessage], RequestOptions]] = (
    frozendict(
        {
            NotifyService.DISCORD: _discord,
            NotifyService.SLACK: _slack,
            NotifyService.TELEGRAM: _telegram,
            NotifyService.GOTIFY: _gotify,
            NotifyService.NTFY: _ntfy,
            NotifyService.APPRISE: _apprise,
        }
    )
)


def notify_request(service: NotifyService, message: NotifyMessage) -> RequestOptions:
    """Return the keyword arguments of the ``POST`` sending *message* to *service*."""
    return _REQUESTS[service](message)


#: The emoji ntfy shows for each level, by the tag that names it.
_NTFY_EMOJI = {
    NotifyLevel.SUCCESS: "white_check_mark",
    NotifyLevel.WARNING: "warning",
    NotifyLevel.FAILURE: "rotating_light",
}


def _fit(title: str, body: str, limit: int) -> str:
    """Join *title* and *body*, cutting the body short to fit *limit* characters."""
    text = f"{title}\n{body}"
    return text if len(text) <= limit else text[: limit - 1] + "\u2026"


def _slack_text(text: str) -> str:
    """Escape the characters Slack's message format gives a meaning."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
