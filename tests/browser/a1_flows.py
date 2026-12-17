#!/usr/bin/env python3
"""A1 browser checks for an already running DeeCTF instance.

Example:
  python tests/browser/a1_flows.py --base https://localhost \
    --admin-cookie /tmp/admin.json --player-cookie /tmp/player.json \
    --exe /usr/bin/chromium

Each cookie file holds one Playwright cookie dict (name/value and url, or
domain/path). No credentials are embedded or printed. Uses installed Playwright;
does not install dependencies or launch a server.

Default: browsing only. --allow-writes enables one wrong-flag submission (which
persists an attempt) and creates/revokes a temporary author link if needed.
--start-instances separately enables Fetch/Extend/Stop for one unused container
challenge; existing instances are never stopped. No uploads/imports/solve.py
builds are performed. Existing staged submissions exercise the Files viewer.
"""

import argparse
import json
import re
import sys
import uuid
from pathlib import Path
from urllib.parse import urljoin, urlsplit


class Skip(Exception):
    pass


def safe_message(message):
    # Author tokens can appear in Playwright navigation exceptions.
    message = re.sub(r"/submit/[^\s/?#\"']+", "/submit/<redacted>", str(message))
    return " ".join(message.split())[:600]


def load_cookie(path):
    cookie = json.loads(Path(path).read_text())
    if not isinstance(cookie, dict) or not {"name", "value"} <= cookie.keys():
        raise ValueError("Cookie file must contain a Playwright cookie dict")
    if "url" not in cookie and not {"domain", "path"} <= cookie.keys():
        raise ValueError("Cookie dict needs url or domain/path")
    return cookie


def write_allowed(method, path, root, allow_writes=False, start_instances=False):
    if method in {"GET", "HEAD", "OPTIONS"}:
        return True
    if method != "POST":
        return False
    allowed = set()
    if allow_writes:
        allowed.update(
            {"/api/v1/challenges/attempt", "/admin/challenges/bulk/author-link"}
        )
    if start_instances:
        allowed.update(
            {"/api/v1/containers/" + action for action in ("request", "renew", "stop")}
        )
    return path in {root + suffix for suffix in allowed}


class Checks:
    def __init__(self, args, expect):
        self.args, self.expect = args, expect
        self.base = args.base.rstrip("/")
        self.root = urlsplit(self.base).path.rstrip("/")
        self.failures = 0
        self.author_label = None

    def report(self, status, name, reason):
        self.failures += status == "FAIL"
        print(f"{status} {name}: {safe_message(reason)}", flush=True)

    def run(self, name, context, operation):
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(safe_message(error)))
        status, reason = "PASS", "loaded; no page errors"
        try:
            reason = operation(page) or reason
        except Skip as error:
            status, reason = "SKIP", str(error)
        except Exception as error:
            status, reason = "FAIL", str(error)
        finally:
            # Let deferred scripts and UI callbacks surface their errors; SSE
            # and instance polling make networkidle unsuitable here.
            if not page.is_closed():
                page.wait_for_timeout(300)
            if errors:
                status, reason = "FAIL", "page errors: " + "; ".join(errors)
            page.close()
        self.report(status, name, reason)

    def url(self, path):
        return self.base + path

    def visit(self, page, path):
        response = page.goto(self.url(path), wait_until="load")
        assert response and response.status == 200, "Expected page HTTP 200"
        assert urlsplit(page.url).path.rstrip("/") == self.root + path.rstrip("/"), (
            "Unexpected redirect (check cookie, setup, team, or 2FA)"
        )
        # Dismiss onboarding using its actual UI, without changing server state.
        page.wait_for_timeout(300)
        for selector in (
            ".dee-tour[open] [data-action=skip]",
            '.dee-admin-tour[open] button:has-text("Skip")',
        ):
            button = page.locator(selector)
            if button.is_visible():
                button.click()

    def visible(self, page, selector):
        self.expect(page.locator(selector)).to_be_visible()

    def tracks(self, page):
        self.visit(page, "/admin/tracks")
        self.expect(
            page.get_by_role("heading", name="Tracks", exact=True)
        ).to_be_visible()
        self.visible(page, "table tbody")
        form = page.locator("form:has(input[name=action][value=add])")
        self.expect(form.locator("input[name=name]")).to_be_visible()
        self.expect(form.get_by_role("button", name="Add track")).to_be_enabled()
        form.locator("input[name=name]").fill("A1 form check (not saved)")
        return "track list and create form work without saving"

    def bulk(self, page):
        self.visit(page, "/admin/challenges/bulk")
        self.visible(page, "#bu-drop")
        self.expect(page.locator("#bu-file")).to_have_attribute("type", "file")
        self.expect(page.locator("#bu-form")).to_have_count(1)
        self.visible(page, "#bu-new")
        self.visible(page, "#limits")
        assert page.locator("#limits input[type=number]").count() > 0, (
            "Missing limit inputs"
        )
        self.visible(page, "#form-options")
        with page.expect_file_chooser():
            page.locator("#bu-drop").click()
        return "upload chooser, challenge form, form options and limits present"

    def files(self, page):
        self.visit(page, "/admin/challenges/bulk")
        reviews = page.locator(".bu-review")
        if not reviews.count():
            raise Skip(
                "no staged author submission; Files viewer requires a staged folder"
            )
        reviews.first.click()  # GET rows only; does not import.
        self.visible(page, "#bu-results")
        page.locator("#bu-rows").get_by_role(
            "link", name="Files", exact=True
        ).first.click()
        self.visible(page, "#bu-viewer")
        files = page.locator("#bu-viewer-list button")
        if files.count():
            with page.expect_response(
                lambda r: urlsplit(r.url).path.endswith("/file")
            ) as read:
                files.first.click()
            assert read.value.status == 200, "File viewer request failed"
            self.expect(page.locator("#bu-viewer-text")).not_to_have_text("Loading…")
            self.expect(page.locator("#bu-viewer-text")).not_to_have_text(
                "Could not read the file."
            )
        else:
            self.expect(page.locator("#bu-viewer-name")).to_have_text("Empty folder.")
        page.locator("#bu-viewer-close").click()
        self.expect(page.locator("#bu-viewer")).to_be_hidden()
        return "staged challenge Files viewer opens, reads and closes"

    def sample(self, page, filename):
        self.visit(page, "/admin/challenges/bulk")
        path = "/deectf/samples/" + filename
        link = page.locator(f'a[href$="{path}"]').first
        self.expect(link).to_be_visible()
        target = urljoin(page.url, link.get_attribute("href"))
        assert urlsplit(target).netloc == urlsplit(self.base).netloc, (
            "Sample link leaves configured host"
        )
        response = page.context.request.get(target, max_redirects=0)
        try:
            assert response.status == 200, f"Download returned HTTP {response.status}"
            assert "attachment" in response.headers.get("content-disposition", ""), (
                "Not a download response"
            )
            assert response.body(), "Empty download"
        finally:
            response.dispose()
        return "sample link returns HTTP 200 and nonempty attachment"

    def author(self, page):
        self.visit(page, "/admin/challenges/bulk")
        links = page.locator('input[aria-label="Author submission link"]')
        if not links.count():
            if not self.args.allow_writes:
                raise Skip(
                    "no author link; --allow-writes enables temporary link creation"
                )
            self.author_label = "A1 browser check " + uuid.uuid4().hex
            page.locator("#bu-author").fill(self.author_label)
            with page.expect_navigation(wait_until="load"):
                page.locator("button[name=action][value=add]").click()
            row = page.locator(".dee-toolbar").filter(
                has=page.get_by_text(self.author_label, exact=True)
            )
            links = row.locator('input[aria-label="Author submission link"]')
            self.expect(links).to_have_count(1)
        target = urlsplit(links.first.input_value())
        # Use --base's origin, including when the server advertises another host.
        assert target.path.startswith(self.root + "/submit/"), (
            "Unexpected author link path"
        )
        self.visit(page, target.path[len(self.root) :])
        self.visible(page, "#f")
        self.visible(page, "#f input[name=name]")
        page.locator("[data-mode=many]").click()
        self.visible(page, "#many")
        self.visible(page, "#many input[type=file]")
        self.expect(page.locator("#f")).to_be_hidden()
        page.locator("[data-mode=one]").click()
        self.visible(page, "#f")
        page.locator("#f input[name=kind][value=container]").check(force=True)
        self.expect(page.locator("#f input[name=source]")).to_have_attribute(
            "required", ""
        )
        return "author form, upload tab and container-required fields work"

    def cleanup_author(self, page):
        self.visit(page, "/admin/challenges/bulk")
        row = page.locator(".dee-toolbar").filter(
            has=page.get_by_text(self.author_label, exact=True)
        )
        if not row.count():
            return "temporary author link was not created; nothing to revoke"
        page.once("dialog", lambda dialog: dialog.accept())
        with page.expect_navigation(wait_until="load"):
            row.locator("button[name=action][value=revoke]").click()
        self.expect(page.get_by_text(self.author_label, exact=True)).to_have_count(0)
        return "temporary author link revoked"

    def instances(self, page):
        self.visit(page, "/admin/containers/dashboard")
        self.visible(page, "#instance-search")
        self.visible(page, "#instance-status")
        self.visible(page, "#select-all")
        page.locator('[data-target="#dashboardHelp"]').click()
        self.visible(page, "#dashboardHelp")
        page.keyboard.press("Escape")
        self.expect(page.locator("#dashboardHelp")).to_be_hidden()
        page.locator("#instance-status").select_option("running")
        with page.expect_navigation(wait_until="load"):
            page.locator("form[method=GET] button[type=submit]").click()
        self.expect(page.locator("#instance-status")).to_have_value("running")
        self.visible(page, "table tbody")
        return "instances list, help and GET status filter work"

    def board_data(self, page):
        with page.expect_response(
            lambda r: urlsplit(r.url).path == self.root + "/api/v1/challenges"
        ) as loaded:
            self.visit(page, "/challenges")
        response = loaded.value
        assert response.status == 200, "Challenge list request failed"
        data = response.json()
        assert data.get("success") and isinstance(data.get("data"), list), (
            "Invalid challenge list response"
        )
        self.expect(
            page.get_by_role("heading", name="Challenges", exact=True)
        ).to_be_visible()
        if data["data"]:
            self.expect(page.locator(".challenge-button").first).to_be_visible()
        return data["data"]

    def board(self, page):
        rows = self.board_data(page)
        return f"challenge board loaded with {len(rows)} visible challenge(s)"

    def open_challenge(self, page, challenge):
        with page.expect_response(
            lambda r: (
                urlsplit(r.url).path
                == self.root + f"/api/v1/challenges/{challenge['id']}"
            )
        ) as loaded:
            page.locator(f'.challenge-button[value="{challenge["id"]}"]').click()
        assert loaded.value.status == 200, "Challenge detail request failed"
        self.visible(page, "#challenge-window")
        self.visible(page, "#challenge-input")
        return loaded.value.json()["data"]

    def container(self, page):
        rows = self.board_data(page)
        rows = [
            row
            for row in rows
            if row["type"] == "container" and not row.get("solved_by_me")
        ]
        if not rows:
            raise Skip("no unsolved container challenge visible to this player")
        challenge = rows[0]
        with page.expect_response(
            lambda r: urlsplit(r.url).path.endswith(
                f"/containers/info/{challenge['id']}"
            )
        ) as loaded:
            self.open_challenge(page, challenge)
        assert loaded.value.status == 200, "Container status request failed"
        status = loaded.value.json()
        assert not status.get("error"), "Container status API reported an error"
        if status.get("status") not in {"not_found", "stopped", "expired"}:
            self.visible(page, "#extend-chal")
            self.visible(page, "#terminate-chal")
            raise Skip(
                "player already has an instance; Fetch is hidden and existing instance is left alone"
            )
        self.visible(page, "#create-chal")
        self.expect(page.locator("#create-chal")).to_contain_text("Fetch Instance")
        if not self.args.start_instances:
            return "Fetch Instance visible; creation disabled (use --start-instances)"

        def action(selector, endpoint):
            with page.expect_response(
                lambda r: (
                    urlsplit(r.url).path == self.root + "/api/v1/containers/" + endpoint
                    and r.request.method == "POST"
                )
            ) as result:
                page.locator(selector).click()
            assert result.value.status == 200, f"Instance {endpoint} request failed"
            payload = result.value.json()
            assert not payload.get("error"), f"Instance {endpoint} reported an error"
            return payload

        # Cleanup also runs if provisioning/renewal fails after a successful start.
        started = False
        try:
            created = action("#create-chal", "request")
            if created.get("status") == "existing":
                raise Skip("an instance was started concurrently; left untouched")
            assert created.get("status") == "created", (
                "Unexpected instance creation status"
            )
            started = True
            page.wait_for_function(
                "() => { const e = document.querySelector('#deployment-info'); return e && /Expires in/.test(e.textContent); }",
                timeout=60000,
            )
            self.visible(page, "#extend-chal")
            action("#extend-chal", "renew")
        finally:
            if started:
                self.visible(page, "#terminate-chal")
                page.locator("#terminate-chal").click()  # Inline confirmation.
                action("#terminate-chal", "stop")
                self.visible(page, "#create-chal")
        return "Fetch, running status, Extend and Stop succeeded"

    def wrong_flag(self, page):
        if not self.args.allow_writes:
            raise Skip(
                "wrong flags persist attempts; enable --allow-writes to submit one"
            )
        rows = self.board_data(page)
        candidates = [
            row
            for row in rows
            if row["type"] in {"standard", "dynamic"} and not row.get("solved_by_me")
        ]
        if not candidates:
            raise Skip(
                "no unsolved standard/dynamic challenge; avoids requiring a container"
            )
        detail = self.open_challenge(page, candidates[0])
        if detail.get("max_attempts"):
            raise Skip("challenge has a limited attempt budget")
        page.locator("#challenge-input").fill(
            "a1-intentionally-wrong-" + uuid.uuid4().hex
        )
        with page.expect_response(
            lambda r: (
                urlsplit(r.url).path == self.root + "/api/v1/challenges/attempt"
                and r.request.method == "POST"
            )
        ) as attempt:
            page.locator("#challenge-submit").click()
        assert attempt.value.status == 200, "Flag attempt request failed"
        assert attempt.value.json().get("data", {}).get("status") == "incorrect", (
            "Expected incorrect flag result"
        )
        self.expect(
            page.locator("#challenge-window .notification-row .alert-danger")
        ).to_contain_text(re.compile("incorrect|wrong", re.I))
        return "one wrong flag produced an incorrect result and visible message"

    def scoreboard(self, page):
        with page.expect_response(
            lambda r: urlsplit(r.url).path == self.root + "/api/v1/scoreboard"
        ) as loaded:
            self.visit(page, "/scoreboard")
        assert loaded.value.status == 200 and loaded.value.json().get("success"), (
            "Scoreboard API failed"
        )
        self.visible(page, "#scoreboard")
        self.expect(
            page.get_by_role("heading", name="Scoreboard", exact=True)
        ).to_be_visible()
        if loaded.value.json().get("data"):
            self.visible(page, "#scoreboard table")
        else:
            self.expect(
                page.get_by_text("Scoreboard is empty", exact=True)
            ).to_be_visible()
        return "standings or empty state rendered from scoreboard API"

    def team(self, page):
        self.visit(page, "/")
        if page.evaluate("window.init && window.init.userMode") != "teams":
            raise Skip("instance is in users mode; team page is disabled")
        self.visit(page, "/team")
        if page.locator("#team-info-form").count():
            page.locator(".edit-team").click()
            self.visible(page, "#team-info-form")
            page.locator("#team-edit-modal [data-bs-dismiss=modal]").first.click()
            self.expect(page.locator("#team-edit-modal")).to_be_hidden()
            return "team page and edit dialog open/close without saving"
        self.expect(
            page.get_by_role("link", name="Join Team", exact=True)
        ).to_be_visible()
        self.expect(
            page.get_by_role("link", name="Create Team", exact=True)
        ).to_be_visible()
        return "team enrollment page has join/create actions"


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--base",
        required=True,
        help="Running instance URL, including an optional path prefix",
    )
    parser.add_argument(
        "--admin-cookie",
        required=True,
        help="JSON file holding one admin Playwright cookie dict",
    )
    parser.add_argument(
        "--player-cookie",
        required=True,
        help="JSON file holding one player Playwright cookie dict",
    )
    parser.add_argument(
        "--exe", required=True, help="Installed Chromium executable path"
    )
    parser.add_argument(
        "--allow-writes",
        action="store_true",
        help="Submit one wrong flag; create/revoke a temporary author link if needed",
    )
    parser.add_argument(
        "--start-instances",
        action="store_true",
        help="Start, extend, then stop one new instance (independent of --allow-writes)",
    )
    parser.add_argument(
        "--timeout-ms",
        type=int,
        default=15000,
        help="Page/action timeout (default: 15000 ms)",
    )
    args = parser.parse_args(argv)
    base = urlsplit(args.base)
    if (
        base.scheme not in {"http", "https"}
        or not base.netloc
        or base.query
        or base.fragment
        or base.username
        or args.timeout_ms <= 0
    ):
        parser.error(
            "--base must be an HTTP(S) URL without credentials/query/fragment; timeout must be positive"
        )
    try:
        from playwright.sync_api import expect, sync_playwright

        cookies = [load_cookie(args.admin_cookie), load_cookie(args.player_cookie)]
        expect.set_options(timeout=args.timeout_ms)
        checks = Checks(args, expect)
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                executable_path=args.exe, headless=True
            )
            try:
                contexts = []
                for cookie in cookies:
                    context = browser.new_context(
                        ignore_https_errors=True, locale="en-US"
                    )
                    context.set_default_timeout(args.timeout_ms)
                    context.set_default_navigation_timeout(args.timeout_ms)
                    context.add_cookies([cookie])

                    def guard(route):
                        request = route.request
                        if write_allowed(
                            request.method,
                            urlsplit(request.url).path,
                            checks.root,
                            args.allow_writes,
                            args.start_instances,
                        ):
                            route.continue_()
                        else:
                            checks.report(
                                "FAIL",
                                "write guard",
                                "blocked unexpected " + request.method + " request",
                            )
                            route.abort()

                    context.route("**/*", guard)
                    contexts.append(context)
                admin, player = contexts
                for name, operation in (
                    ("admin tracks", checks.tracks),
                    ("admin bulk upload", checks.bulk),
                    ("bulk Files viewer", checks.files),
                ):
                    checks.run(name, admin, operation)
                for filename in (
                    "sample-challenges.zip",
                    "challenge-template.zip",
                    "sample-challenge.yml",
                    "challenge-format.yml",
                ):
                    checks.run(
                        "download " + filename,
                        admin,
                        lambda page, filename=filename: checks.sample(page, filename),
                    )
                checks.run("author submission", admin, checks.author)
                if checks.author_label:
                    checks.run("author link cleanup", admin, checks.cleanup_author)
                checks.run("admin instances", admin, checks.instances)
                for name, operation in (
                    ("player challenges", checks.board),
                    ("container challenge", checks.container),
                    ("wrong flag", checks.wrong_flag),
                    ("scoreboard", checks.scoreboard),
                    ("team", checks.team),
                ):
                    checks.run(name, player, operation)
            finally:
                browser.close()
        return int(bool(checks.failures))
    except Exception as error:
        print("FAIL browser setup: " + safe_message(error), flush=True)
        return 1


if __name__ == "__main__":
    sys.exit(main())
