"""Creates a Jira issue from a feature, in the built interface (decision 95).

The Jira settings are saved in the settings form (the token field is never shown back). The feature's menu
offers the Jira issue; its sheet shows the model's draft and the project key from the settings; nothing is sent
before the user presses create; the address of the new issue is shown. A stub model server answers the draft
(as check_issue.py does), and Jira's REST API is a mock transport: nothing reaches Atlassian.

Usage (from the repository root, after `npm --prefix frontend run build`):
    .venv/bin/python tools/ui-check/check_jira.py [OUT_DIR]

OUT_DIR (a temporary folder when not given) gets the home folder and the screenshots in OUT_DIR/shots. Exit code
0 when every check passes.
"""

from __future__ import annotations

import json
import sys
import tempfile
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

import httpx
from check_issue import DRAFT, TASK, StubModel
from webkit_driver import Report, Window, settle, start_core

from meitapo.app.jira import JiraService, account_of
from meitapo.settings import load_settings

SITE = "https://team.atlassian.net"
TOKEN = "ATATT-check-token-42"
TASK_TYPES = {"issueTypes": [{"id": "10001", "name": "Bug", "subtask": False}, {"id": "10003", "name": "Task", "subtask": False}]}


class FakeJira:
    """Jira's REST answers for one project; keeps every request it was sent."""

    def __init__(self) -> None:
        self.calls: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        if request.method == "GET":
            return httpx.Response(200, json=TASK_TYPES)
        return httpx.Response(201, json={"id": "10042", "key": "SHOP-1"})

    def posted(self) -> list[httpx.Request]:
        return [call for call in self.calls if call.method == "POST"]


def main(out: Path) -> int:
    report = Report()
    server = ThreadingHTTPServer(("127.0.0.1", 0), StubModel)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    jira = FakeJira()
    service = JiraService(
        account=lambda: account_of(load_settings(out / "settings.json").jira),
        client_factory=lambda: httpx.Client(transport=httpx.MockTransport(jira)),
    )
    shots = out / "shots"
    core = start_core(out, model_url=f"http://127.0.0.1:{server.server_address[1]}", jira=service)
    shop = core.home / "shop"
    shop.mkdir(parents=True, exist_ok=True)
    project = core.chats.new_project(str(shop), "Shop")
    feature = core.chats.new_feature(project.id, "Cart", "Show the items in the cart.")
    core.chats.tasks.add(feature.chat_id, TASK, False)
    window = Window()
    try:
        # --- the settings: the Jira form saves the site, the email, the token and the project key --
        window.open(core)
        window.ev("window.dispatchEvent(new KeyboardEvent('keydown', { key: ',', ctrlKey: true, bubbles: true }))")
        window.until("!!document.querySelector('button.item[data-s=integrations]')")
        window.ev("document.querySelector('button.item[data-s=integrations]').click()")
        window.until("!!document.querySelector('form.addrow input[placeholder=\"Account email\"]')")
        window.set_field("form.addrow input[placeholder=\"https://your-team.atlassian.net\"]", SITE)
        window.set_field("form.addrow input[placeholder=\"Account email\"]", "dev@example.org")
        window.set_field("form.addrow input[type=password]", TOKEN)
        window.set_field("form.addrow input[placeholder=\"Project key, e.g. SHOP\"]", "shop")
        window.snap(shots / "jira-settings-filled.png")
        window.click_text("form.addrow button", "Save")
        window.until("document.body.innerText.includes('token saved')")
        text = window.ev("document.body.innerText")
        report.check("the settings say the token is saved", "token saved" in text, "")
        report.check("the token is never shown back on the page", TOKEN not in text and "ATATT" not in text, "")
        report.check("the site the settings keep is shown", SITE in text, "")
        window.snap(shots / "jira-settings-saved.png")
        window.ev("window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))")
        window.until("!document.querySelector('button.item[data-s=integrations]')")

        # --- the feature's Jira issue: the draft, the project, then the approval ---------------------
        window.ev("document.querySelector('section.work header .round').click()")
        window.until("!!document.querySelector('[role=menuitem]')")
        report.check("the feature's menu offers the Jira issue", "Create Jira issue" in window.labels(), str(window.labels()))
        window.click_text("[role=menuitem]", "Create Jira issue")
        window.until("document.querySelector('#issue-title') && document.querySelector('#issue-title').value === 'Cart page'")
        report.check("the sheet is titled for Jira", "Jira issue" in window.ev("document.querySelector('.sheet').innerText"), "")
        project_value = window.ev("document.querySelector('#jira-project').value")
        report.check("the sheet takes the project key from the settings", project_value == "SHOP", str(project_value))
        hint = window.ev("[...document.querySelectorAll('.sheet .hint')].map((p) => p.textContent.trim()).join(' | ')")
        report.check("the sheet names the Jira site it will use", SITE in str(hint), str(hint))
        report.check("the body is the one the model wrote",
                     window.ev("document.querySelector('#issue-body').value") == DRAFT["body"])
        report.check("nothing is sent before the user presses create", jira.posted() == [], str(len(jira.calls)))
        window.snap(shots / "jira-draft.png")

        window.click_text(".sheet .footer .btn.primary", "Create issue")
        address = window.until(
            "document.querySelector('.sheet .made .url') && document.querySelector('.sheet .made .url').textContent.trim()"
        )
        report.check("the sheet shows the address of the Jira issue", address == f"{SITE}/browse/SHOP-1", str(address))
        posts = jira.posted()
        sent = json.loads(posts[0].content) if posts else {}
        fields = sent.get("fields", {})
        report.check(
            "Jira got the approved title, the project and the body as its description",
            len(posts) == 1 and fields.get("summary") == "Cart page" and fields.get("project") == {"key": "SHOP"}
            and fields.get("description", {}).get("content", [{}])[0].get("content", [{}])[0].get("text") == DRAFT["body"],
            str(sent)[:300],
        )
        report.check("the token went to Jira in basic auth only",
                     bool(posts) and posts[0].headers["Authorization"].startswith("Basic ") and TOKEN not in str(sent),
                     "")
        window.snap(shots / "jira-created.png")
        problems = window.problems()
        report.check("no content-policy or script errors in the window", problems == [], str(problems))
    finally:
        window.close()
        core.stop()
        server.shutdown()
        settle(0.2)
    print(f"files and screenshots: {out}", flush=True)
    return report.finish()


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(tempfile.mkdtemp(prefix="meitapo-ui-"))
    sys.exit(main(target))
