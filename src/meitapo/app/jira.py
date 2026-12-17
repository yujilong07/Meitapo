"""Jira issues the user approved (decision 95): the account is read from the settings at each call, and an
issue is created only when the user presses create on the sheet (the draft the model wrote, read and edited).

The owner's choice: Jira Cloud, an API token in the settings (the way the search key is kept). Nothing else
of Jira is read: no projects list, no issues; the project key is typed or kept in the settings.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace

import httpx
from pydantic import BaseModel, ConfigDict

from meitapo.errors import Refusal
from meitapo.jira import api
from meitapo.settings import JiraSettings


class JiraStatus(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    configured: bool  # a site, an email and a token are saved
    site: str  # "" when not configured
    project: str  # the default project key, "" when none is saved


class JiraIssue(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    key: str  # e.g. SHOP-12
    url: str


def account_of(settings: JiraSettings) -> api.Account | None:
    """The account the settings describe, or None while the site, email or token is missing."""
    if not (settings.site and settings.email and settings.token):
        return None
    return api.Account(site=settings.site, email=settings.email, token=settings.token, project=settings.project)


class JiraService:
    def __init__(
        self,
        account: Callable[[], api.Account | None],
        client_factory: Callable[[], httpx.Client] | None = None,
    ) -> None:
        self._account = account  # read at each call, so a change in the settings counts at once
        self._client_factory = client_factory or (lambda: httpx.Client())

    def status(self) -> JiraStatus:
        found = self._account()
        if found is None:
            return JiraStatus(configured=False, site="", project="")
        return JiraStatus(configured=True, site=found.site, project=found.project)

    def create_issue(self, title: str, body: str, project: str) -> JiraIssue:
        """Creates the approved issue in `project` (the settings' project when it is empty). Raises a
        Refusal with a `jira.*` code when Jira is not set up or refuses."""
        account = self._account()
        if account is None:
            raise Refusal(
                "Jira is not set up: the site, the email and the API token are needed", "jira.not_configured"
            )  # fmt: skip
        chosen = replace(account, project=project.strip() or account.project)
        with self._client_factory() as client:
            created = api.create(client, chosen, title, body)
        return JiraIssue(key=created.key, url=created.url)
