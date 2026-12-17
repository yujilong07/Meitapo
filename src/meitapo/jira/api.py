"""Jira Cloud issues, created through its REST API (decision 95).

The owner's choice: Jira Cloud, a site on atlassian.net, and an API token kept in the settings the way
the search key is. The token is sent to that site only: the site must be https, on atlassian.net, and
nothing else, so a typo in the settings cannot send it elsewhere. Nothing is created without the user's
approval of the draft (the sheet, then app/jira.py).

Pure functions build and read the requests; `create` is the only one that sends anything, through the
`httpx.Client` it is given (tests use httpx.MockTransport).
"""

from __future__ import annotations

import base64
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import SplitResult, urlsplit

import httpx

from meitapo.errors import Refusal

SITE_DOMAIN = "atlassian.net"
TITLE_LENGTH = 255  # Jira's limit for a summary
BODY_LENGTH = 32_000  # a description: far above what a draft needs, below Jira's own limit
TIMEOUT = 30.0  # seconds for each request
USER_AGENT = "Meitapo"  # names the program, not the user
PROJECT_KEY = re.compile(r"^[A-Z][A-Z0-9_]+$")
SITE_NAME = re.compile(r"[a-z0-9-]+")  # one label of a host name: no space, dot or other character
CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")  # characters a Jira text may not hold


@dataclass(frozen=True)
class Account:
    """What a request needs: the site, the user's email and API token, and the project key."""

    site: str  # https://<name>.atlassian.net, as checked by `check_site`
    email: str
    token: str
    project: str  # a project key such as SHOP


@dataclass(frozen=True)
class Created:
    key: str  # the issue's key, e.g. SHOP-12
    url: str  # where it is in the browser


def check_site(raw: str) -> str:
    """The site as https://<name>.atlassian.net: one name, no path, port, query or user; a refusal otherwise."""
    parts = _split(raw.strip().rstrip("/"))
    host = (parts.hostname or "").lower() if parts is not None else ""
    name = host.removesuffix("." + SITE_DOMAIN)
    if (
        parts is not None
        and parts.scheme == "https"
        and not (parts.username or parts.password or parts.path or parts.query or parts.fragment)
        and parts.port is None
        and name != host
        and SITE_NAME.fullmatch(name)
    ):  # fmt: skip
        return f"https://{host}"
    raise Refusal("the Jira site is an address like https://your-team.atlassian.net", "jira.bad_site")


def _split(text: str) -> SplitResult | None:
    try:
        parts = urlsplit(text)
        parts.port  # noqa: B018 (raises for a port that is not a number)
    except ValueError:
        return None
    return parts


def check_project(raw: str) -> str:
    """The project key in capitals, as Jira has it (SHOP, WEB2); a refusal when it cannot be one."""
    key = raw.strip().upper()
    if not PROJECT_KEY.match(key):
        raise Refusal("a Jira project key is capitals and digits, such as SHOP", "jira.bad_project")
    return key


def check_title(raw: str) -> str:
    title = " ".join(raw.split())
    if not title:
        raise Refusal("an issue needs a title", "jira.title_empty")
    if len(title) > TITLE_LENGTH:
        raise Refusal(f"the title is longer than {TITLE_LENGTH} characters", "jira.title_long")
    return title


def check_body(body: str) -> str:
    if len(body) > BODY_LENGTH:
        raise Refusal(f"the body is longer than {BODY_LENGTH} characters", "jira.body_long")
    return body


def document(text: str) -> dict[str, Any]:
    """Plain text as Jira's document format (ADF): a paragraph per blank-line block, a line break
    inside it. Control characters are dropped: Jira refuses them."""
    clean = CONTROL.sub("", text).strip()
    blocks: list[dict[str, Any]] = []
    for block in re.split(r"\n\s*\n", clean) if clean else []:
        inline: list[dict[str, Any]] = []
        for number, line in enumerate(block.split("\n")):
            if number:
                inline.append({"type": "hardBreak"})
            if line:
                inline.append({"type": "text", "text": line})
        blocks.append({"type": "paragraph", "content": inline} if inline else {"type": "paragraph"})
    return {"version": 1, "type": "doc", "content": blocks or [{"type": "paragraph"}]}


def task_type(project: dict[str, Any]) -> str:
    """The id of the issue type a new issue gets: "Task" when the project has it, else its first type
    that is not a subtask. A refusal when the project has none."""
    types = [t for t in project.get("issueTypes") or [] if isinstance(t, dict) and not t.get("subtask")]
    for kind in types:
        if str(kind.get("name", "")).casefold() == "task" and kind.get("id"):
            return str(kind["id"])
    for kind in types:
        if kind.get("id"):
            return str(kind["id"])
    raise Refusal("the Jira project has no issue type a new issue can use", "jira.no_issue_type")


def payload(project_key: str, type_id: str, title: str, body: str) -> dict[str, Any]:
    return {
        "fields": {
            "project": {"key": project_key},
            "issuetype": {"id": type_id},
            "summary": title,
            "description": document(body),
        }
    }


def create(client: httpx.Client, account: Account, title: str, body: str) -> Created:
    """Creates the issue: reads the project's issue types, then posts the issue. Raises a Refusal with
    a `jira.*` code for each way it can fail; nothing is retried."""
    headers = {
        "Authorization": "Basic " + base64.b64encode(f"{account.email}:{account.token}".encode()).decode(),
        "Accept": "application/json",
        "Content-Type": "application/json",
        "User-Agent": USER_AGENT,
    }
    site = check_site(account.site)  # every check comes before the first request
    project_key = check_project(account.project)
    summary, text = check_title(title), check_body(body)
    try:
        found = client.get(f"{site}/rest/api/3/project/{project_key}", headers=headers, timeout=TIMEOUT)
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        raise Refusal(f"Jira did not answer: {type(exc).__name__}", "jira.unreachable") from exc
    _check_status(found, "jira.no_project", project=project_key)
    type_id = task_type(_json(found))
    try:
        made = client.post(
            f"{site}/rest/api/3/issue",
            headers=headers,
            json=payload(project_key, type_id, summary, text),
            timeout=TIMEOUT,
        )
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        raise Refusal(f"Jira did not answer: {type(exc).__name__}", "jira.unreachable") from exc
    _check_status(made, "jira.failed", status=made.status_code)
    key = str(_json(made).get("key", ""))
    if not key:
        raise Refusal("Jira did not say which issue it made", "jira.failed", status=made.status_code)
    return Created(key=key, url=f"{site}/browse/{key}")


def _check_status(response: httpx.Response, not_found: str, **params: object) -> None:
    if response.status_code in (401, 403):
        raise Refusal(
            f"Jira refused the email and API token (HTTP {response.status_code})", "jira.unauthorized",
            status=response.status_code,
        )  # fmt: skip
    if response.status_code == 404:
        raise Refusal("Jira has no such project for this account", not_found, **params)
    if response.status_code == 400:
        raise Refusal(
            "Jira rejected the issue", "jira.rejected", detail=_reason(response),
        )  # fmt: skip
    if not response.is_success:
        raise Refusal(f"Jira answered HTTP {response.status_code}", "jira.failed", status=response.status_code)


def _json(response: httpx.Response) -> dict[str, Any]:
    try:
        data = response.json()
    except ValueError as exc:
        raise Refusal("Jira's answer was not JSON", "jira.failed", status=response.status_code) from exc
    if not isinstance(data, dict):
        raise Refusal("Jira's answer had an unexpected shape", "jira.failed", status=response.status_code)
    return data


def _reason(response: httpx.Response) -> str:
    """Jira's own words for a rejection (data, shown as it is)."""
    try:
        data = response.json()
    except ValueError:
        return ""
    if not isinstance(data, dict):
        return ""
    listed, fields = data.get("errorMessages"), data.get("errors")
    messages = [str(m) for m in listed] if isinstance(listed, list) else []
    messages += [str(v) for v in fields.values()] if isinstance(fields, dict) else []
    return messages[0] if messages else ""
