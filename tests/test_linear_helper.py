import base64
import hashlib
import io
import json
import os
import pathlib
import stat
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.parse
import urllib.request
from unittest import mock

import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
import linear_helper as lh


class TestCredentialStore(unittest.TestCase):
    def test_file_fallback_writes_0600_and_clears(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "nested" / "credentials.json"
            store = lh.CredentialStore(fallback_path=path, use_keyring=False)

            creds, backend = store.load()
            self.assertIsNone(creds)
            self.assertEqual(backend, "none")

            saved_backend = store.save({"authType": "api_key", "token": "lin_api_secret"})
            self.assertEqual(saved_backend, "file")
            self.assertTrue(path.exists())
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

            loaded, backend = store.load()
            self.assertEqual(backend, "file")
            self.assertEqual(loaded["token"], "lin_api_secret")

            store.clear()
            self.assertFalse(path.exists())
            loaded2, backend2 = store.load()
            self.assertIsNone(loaded2)
            self.assertEqual(backend2, "none")

    def test_keyring_preferred_and_removes_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "credentials.json"
            path.write_text('{"authType":"api_key","token":"old"}', encoding="utf-8")

            keyring_mem: dict[str, str] = {}

            def fake_run(cmd, input=None, capture_output=True, text=True, timeout=5, check=False):
                sub = cmd[1]
                if sub == "store":
                    keyring_mem["val"] = input or ""
                    return subprocess.CompletedProcess(cmd, 0, "", "")
                if sub == "lookup":
                    if "val" in keyring_mem:
                        return subprocess.CompletedProcess(cmd, 0, keyring_mem["val"], "")
                    return subprocess.CompletedProcess(cmd, 1, "", "")
                if sub == "clear":
                    keyring_mem.pop("val", None)
                    return subprocess.CompletedProcess(cmd, 0, "", "")
                return subprocess.CompletedProcess(cmd, 1, "", "")

            store = lh.CredentialStore(fallback_path=path, secret_tool_bin="/usr/bin/secret-tool", use_keyring=True)
            with mock.patch("subprocess.run", side_effect=fake_run):
                backend = store.save({"authType": "api_key", "token": "lin_api_keyring"})
                self.assertEqual(backend, "keyring")
                self.assertFalse(path.exists())

                loaded, loaded_backend = store.load()
                self.assertEqual(loaded_backend, "keyring")
                self.assertEqual(loaded["token"], "lin_api_keyring")

                store.clear()
                loaded_after, backend_after = store.load()
                self.assertIsNone(loaded_after)
                self.assertEqual(backend_after, "none")


class TestLinearClientAndSummary(unittest.TestCase):
    def _sample_issue_node(self, idx, ident, title, st_id, st_name, st_type, st_color, st_pos, priority=2, due="", updated="2026-12-30T10:00:00.000Z"):
        return {
            "id": f"issue-{idx}",
            "identifier": ident,
            "title": title,
            "url": f"https://linear.app/acme/issue/{ident}",
            "branchName": f"user/{ident.lower()}-slug",
            "priority": priority,
            "priorityLabel": "High",
            "dueDate": due,
            "updatedAt": updated,
            "createdAt": "2026-12-01T10:00:00.000Z",
            "state": {"id": st_id, "name": st_name, "type": st_type, "color": st_color, "position": st_pos},
            "team": {"id": "team-1", "key": "ENG", "name": "Engineering"},
            "project": {"id": "proj-1", "name": "Q4 Launch", "color": "#5e6ad2"},
            "cycle": None,
            "labels": {"nodes": [{"id": "lbl-1", "name": "Bug", "color": "#eb5757"}]},
            "parent": None,
        }

    def test_api_key_header_has_no_bearer_and_paginates(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = lh.CredentialStore(fallback_path=pathlib.Path(tmp) / "creds.json", use_keyring=False)
            store.save({"authType": "api_key", "token": "lin_api_abc123"})

            calls = []

            def fake_http(url, method, headers, body, timeout):
                calls.append((url, headers, json.loads(body.decode("utf-8"))))
                query = calls[-1][2]["query"]
                variables = calls[-1][2]["variables"]

                if "LinearAssignedIssues(" in query:
                    return 200, json.dumps({
                        "data": {
                            "organization": {"id": "org-1", "name": "Acme", "urlKey": "acme"},
                            "viewer": {
                                "id": "usr-1",
                                "name": "Alice Dev",
                                "displayName": "Alice",
                                "email": "alice@acme.io",
                                "assignedIssues": {
                                    "pageInfo": {"hasNextPage": True, "endCursor": "cur-1"},
                                    "nodes": [
                                        self._sample_issue_node(1, "ENG-10", "Fix auth", "st-prog", "In Progress", "started", "#f2c94c", 1.0, priority=1),
                                        self._sample_issue_node(2, "ENG-11", "Pending review", "st-pend", "Pending", "unstarted", "#5e6ad2", 1.0, priority=2),
                                    ],
                                },
                            },
                        }
                    }).encode("utf-8")

                if "LinearAssignedIssuesNext(" in query:
                    self.assertEqual(variables["cursor"], "cur-1")
                    return 200, json.dumps({
                        "data": {
                            "viewer": {
                                "assignedIssues": {
                                    "pageInfo": {"hasNextPage": False, "endCursor": None},
                                    "nodes": [
                                        self._sample_issue_node(3, "ENG-12", "Another pending", "st-pend", "Pending", "unstarted", "#5e6ad2", 1.0, priority=3),
                                        self._sample_issue_node(4, "ENG-13", "Later idea", "st-back", "Backlog", "backlog", "#bec2c8", 1.0, priority=0),
                                    ],
                                }
                            }
                        }
                    }).encode("utf-8")

                if "LinearTeamStates(" in query:
                    self.assertEqual(variables["teamIds"], ["team-1"])
                    return 200, json.dumps({
                        "data": {
                            "teams": {
                                "nodes": [{
                                    "id": "team-1",
                                    "key": "ENG",
                                    "name": "Engineering",
                                    "states": {
                                        "nodes": [
                                            {"id": "st-done", "name": "Done", "type": "completed", "color": "#26b5ce", "position": 1.0},
                                            {"id": "st-prog", "name": "In Progress", "type": "started", "color": "#f2c94c", "position": 1.0},
                                            {"id": "st-pend", "name": "Pending", "type": "unstarted", "color": "#5e6ad2", "position": 1.0},
                                            {"id": "st-back", "name": "Backlog", "type": "backlog", "color": "#bec2c8", "position": 1.0},
                                        ]
                                    },
                                }]
                            }
                        }
                    }).encode("utf-8")

                raise AssertionError(f"Unexpected query: {query}")

            client = lh.LinearClient(store, http_fn=fake_http)
            snap = client.fetch_snapshot(include_backlog=True, include_completed=False)

            self.assertEqual(len(calls), 3)
            # Personal API keys must NOT include Bearer prefix.
            self.assertEqual(calls[0][1]["Authorization"], "lin_api_abc123")
            self.assertEqual(snap["organization"]["name"], "Acme")
            self.assertEqual(snap["viewer"]["displayName"], "Alice")
            self.assertEqual(snap["totalCount"], 4)
            self.assertEqual(snap["openCount"], 4)
            self.assertEqual(snap["activeCount"], 3)
            self.assertEqual(snap["categoryCounts"]["started"], 1)
            self.assertEqual(snap["categoryCounts"]["unstarted"], 2)
            self.assertEqual(snap["categoryCounts"]["backlog"], 1)
            self.assertEqual([s["name"] for s in snap["statusCounts"]], ["In Progress", "Pending", "Backlog"])
            self.assertEqual([s["count"] for s in snap["statusCounts"]], [1, 2, 1])
            # Team states sorted in workflow order.
            self.assertEqual([s["name"] for s in snap["teamStates"]["team-1"]], ["In Progress", "Pending", "Backlog", "Done"])

    def test_oauth_uses_bearer_and_rotates_refresh_token_on_401(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = lh.CredentialStore(fallback_path=pathlib.Path(tmp) / "creds.json", use_keyring=False)
            store.save({
                "authType": "oauth",
                "token": "old_access",
                "refreshToken": "old_refresh",
                "clientId": "client-xyz",
                "expiresAt": int(time.time()) + 3600,
            })

            auth_headers = []

            def fake_http(url, method, headers, body, timeout):
                if url == lh.LINEAR_OAUTH_TOKEN_URL:
                    form = urllib.parse.parse_qs(body.decode("utf-8"))
                    self.assertEqual(form["grant_type"], ["refresh_token"])
                    self.assertEqual(form["refresh_token"], ["old_refresh"])
                    self.assertEqual(form["client_id"], ["client-xyz"])
                    return 200, json.dumps({
                        "access_token": "new_access",
                        "refresh_token": "new_refresh",
                        "expires_in": 86400,
                    }).encode("utf-8")

                auth_headers.append(headers["Authorization"])
                if headers["Authorization"] == "Bearer old_access":
                    return 401, b'{"errors":[{"message":"Authentication required"}]}'
                return 200, json.dumps({
                    "data": {
                        "organization": {"id": "o1", "name": "Org", "urlKey": "org"},
                        "viewer": {"id": "u1", "name": "Bob", "displayName": "Bob", "email": "bob@org.io"},
                    }
                }).encode("utf-8")

            client = lh.LinearClient(store, http_fn=fake_http)
            data = client.graphql(lh.VIEWER_CHECK_QUERY)
            self.assertEqual(data["viewer"]["displayName"], "Bob")
            self.assertEqual(auth_headers, ["Bearer old_access", "Bearer new_access"])

            saved, _ = store.load()
            self.assertEqual(saved["token"], "new_access")
            self.assertEqual(saved["refreshToken"], "new_refresh")


class TestOAuthPKCEFlow(unittest.TestCase):
    def test_pkce_challenge_matches_rfc7636_and_callback_server_exchanges_code(self):
        verifier, challenge = lh.generate_pkce_pair()
        expected = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")
        self.assertEqual(challenge, expected)

        with tempfile.TemporaryDirectory() as tmp:
            store = lh.CredentialStore(fallback_path=pathlib.Path(tmp) / "creds.json", use_keyring=False)
            exchanged = {}

            def fake_http(url, method, headers, body, timeout):
                self.assertEqual(url, lh.LINEAR_OAUTH_TOKEN_URL)
                form = urllib.parse.parse_qs(body.decode("utf-8"))
                exchanged.update({k: v[0] for k, v in form.items()})
                return 200, json.dumps({
                    "access_token": "lin_oa_token",
                    "refresh_token": "lin_or_refresh",
                    "expires_in": 3600,
                }).encode("utf-8")

            client = lh.LinearClient(store, http_fn=fake_http)

            def fake_open_browser(auth_url: str) -> None:
                parsed = urllib.parse.urlsplit(auth_url)
                qs = urllib.parse.parse_qs(parsed.query)
                self.assertEqual(qs["code_challenge_method"], ["S256"])
                self.assertEqual(qs["client_id"], ["my-client-id"])
                redirect_uri = qs["redirect_uri"][0]
                state = qs["state"][0]

                def hit_callback():
                    cb = f"{redirect_uri}?code=auth_code_999&state={urllib.parse.quote(state)}"
                    with urllib.request.urlopen(cb, timeout=5) as resp:
                        self.assertEqual(resp.status, 200)
                        self.assertIn(b"Signed in to Linear", resp.read())

                threading.Thread(target=hit_callback, daemon=True).start()

            flow = lh.OAuthFlowManager(open_browser_fn=fake_open_browser)
            creds = flow.run_flow(client=client, client_id="my-client-id", port=0, timeout=10)

            self.assertEqual(creds["authType"], "oauth")
            self.assertEqual(creds["token"], "lin_oa_token")
            self.assertEqual(creds["refreshToken"], "lin_or_refresh")
            self.assertEqual(exchanged["grant_type"], "authorization_code")
            self.assertEqual(exchanged["code"], "auth_code_999")
            self.assertTrue(len(exchanged["code_verifier"]) >= 43)

    def test_oauth_state_mismatch_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = lh.CredentialStore(fallback_path=pathlib.Path(tmp) / "creds.json", use_keyring=False)
            client = lh.LinearClient(store)

            def fake_open_browser(auth_url: str) -> None:
                qs = urllib.parse.parse_qs(urllib.parse.urlsplit(auth_url).query)
                redirect_uri = qs["redirect_uri"][0]

                def hit_bad_callback():
                    cb = f"{redirect_uri}?code=abc&state=wrong_state"
                    try:
                        urllib.request.urlopen(cb, timeout=5)
                    except urllib.error.HTTPError as exc:
                        try:
                            self.assertEqual(exc.code, 400)
                        finally:
                            exc.close()

                threading.Thread(target=hit_bad_callback, daemon=True).start()

            flow = lh.OAuthFlowManager(open_browser_fn=fake_open_browser)
            with self.assertRaises(lh.LinearApiError) as ctx:
                flow.run_flow(client=client, client_id="my-client-id", port=0, timeout=10)
            self.assertIn("state mismatch", str(ctx.exception).lower())


class TestDaemonProtocol(unittest.TestCase):
    def test_daemon_handles_set_api_key_status_update_and_logout(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = lh.CredentialStore(fallback_path=pathlib.Path(tmp) / "creds.json", use_keyring=False)
            emitted: list[dict] = []
            issue_state = {"id": "st-pend", "name": "Pending", "type": "unstarted", "color": "#5e6ad2", "position": 1.0}

            def fake_http(url, method, headers, body, timeout):
                req = json.loads(body.decode("utf-8"))
                q = req["query"]
                if "LinearViewerCheck" in q:
                    return 200, json.dumps({
                        "data": {
                            "organization": {"id": "o1", "name": "Acme", "urlKey": "acme"},
                            "viewer": {"id": "u1", "name": "Wojtek", "displayName": "Wojtek", "email": "w@acme.io"},
                        }
                    }).encode("utf-8")
                if "LinearAssignedIssues(" in q:
                    return 200, json.dumps({
                        "data": {
                            "organization": {"id": "o1", "name": "Acme", "urlKey": "acme"},
                            "viewer": {
                                "id": "u1",
                                "name": "Wojtek",
                                "displayName": "Wojtek",
                                "email": "w@acme.io",
                                "assignedIssues": {
                                    "pageInfo": {"hasNextPage": False, "endCursor": None},
                                    "nodes": [{
                                        "id": "iss-1",
                                        "identifier": "ENG-1",
                                        "title": "Ship DMS plugin",
                                        "url": "https://linear.app/acme/issue/ENG-1",
                                        "branchName": "wojtek/eng-1-ship-dms-plugin",
                                        "priority": 2,
                                        "priorityLabel": "High",
                                        "dueDate": "",
                                        "updatedAt": "2026-12-31T09:00:00.000Z",
                                        "createdAt": "2026-12-30T09:00:00.000Z",
                                        "state": dict(issue_state),
                                        "team": {"id": "t1", "key": "ENG", "name": "Engineering"},
                                        "project": None,
                                        "cycle": None,
                                        "labels": {"nodes": []},
                                        "parent": None,
                                    }],
                                },
                            },
                        }
                    }).encode("utf-8")
                if "LinearTeamStates(" in q:
                    return 200, json.dumps({
                        "data": {
                            "teams": {
                                "nodes": [{
                                    "id": "t1",
                                    "key": "ENG",
                                    "name": "Engineering",
                                    "states": {
                                        "nodes": [
                                            {"id": "st-pend", "name": "Pending", "type": "unstarted", "color": "#5e6ad2", "position": 1.0},
                                            {"id": "st-prog", "name": "In Progress", "type": "started", "color": "#f2c94c", "position": 1.0},
                                        ]
                                    },
                                }]
                            }
                        }
                    }).encode("utf-8")
                if "LinearUpdateIssueState" in q:
                    issue_state.update({"id": "st-prog", "name": "In Progress", "type": "started", "color": "#f2c94c", "position": 1.0})
                    return 200, json.dumps({
                        "data": {
                            "issueUpdate": {
                                "success": True,
                                "issue": {
                                    "id": "iss-1",
                                    "identifier": "ENG-1",
                                    "updatedAt": "2026-12-31T10:00:00.000Z",
                                    "state": dict(issue_state),
                                },
                            }
                        }
                    }).encode("utf-8")
                raise AssertionError(f"Unexpected query: {q}")

            client = lh.LinearClient(store, http_fn=fake_http)
            daemon = lh.LinearDaemon(store=store, client=client, emit_fn=emitted.append)

            daemon._handle_set_api_key("lin_api_test")
            self.assertTrue(emitted[-1]["authenticated"])
            self.assertEqual(emitted[-1]["categoryCounts"]["unstarted"], 1)
            self.assertEqual(emitted[-1]["categoryCounts"]["started"], 0)

            daemon._handle_update_status("iss-1", "st-prog")
            self.assertEqual(emitted[-1]["categoryCounts"]["started"], 1)
            self.assertEqual(emitted[-1]["categoryCounts"]["unstarted"], 0)

            daemon._handle_logout()
            self.assertFalse(emitted[-1]["authenticated"])
            self.assertEqual(emitted[-1]["totalCount"], 0)

    def test_sort_modes_and_new_issue_notification_detection(self):
        issues = [
            {
                "id": "1",
                "identifier": "ENG-1",
                "priority": 3,
                "dueDate": "2027-01-10",
                "updatedAt": "2026-12-20T10:00:00.000Z",
                "state": {"type": "backlog", "position": 1.0, "name": "Backlog", "color": "#999"},
            },
            {
                "id": "2",
                "identifier": "ENG-2",
                "priority": 1,
                "dueDate": "",
                "updatedAt": "2026-12-30T10:00:00.000Z",
                "state": {"type": "unstarted", "position": 1.0, "name": "Todo", "color": "#5e6ad2"},
            },
            {
                "id": "3",
                "identifier": "ENG-3",
                "priority": 0,
                "dueDate": "2027-01-02",
                "updatedAt": "2026-12-31T08:00:00.000Z",
                "state": {"type": "started", "position": 1.0, "name": "In Progress", "color": "#f2c94c"},
            },
        ]
        self.assertEqual([i["identifier"] for i in lh.sort_issues(issues, "priority")], ["ENG-2", "ENG-1", "ENG-3"])
        self.assertEqual([i["identifier"] for i in lh.sort_issues(issues, "status")], ["ENG-3", "ENG-2", "ENG-1"])
        self.assertEqual([i["identifier"] for i in lh.sort_issues(issues, "updated")], ["ENG-3", "ENG-2", "ENG-1"])
        self.assertEqual([i["identifier"] for i in lh.sort_issues(issues, "due")], ["ENG-3", "ENG-1", "ENG-2"])

    def test_status_update_rolls_back_on_api_error_and_notifies_new_issues(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = lh.CredentialStore(fallback_path=pathlib.Path(tmp) / "creds.json", use_keyring=False)
            store.save({"authType": "api_key", "token": "lin_api_test"})
            emitted: list[dict] = []
            nodes = [
                {
                    "id": "iss-1",
                    "identifier": "ENG-1",
                    "title": "Existing",
                    "url": "https://linear.app/acme/issue/ENG-1",
                    "branchName": "eng-1",
                    "priority": 2,
                    "priorityLabel": "High",
                    "dueDate": "",
                    "updatedAt": "2026-12-31T09:00:00.000Z",
                    "createdAt": "2026-12-30T09:00:00.000Z",
                    "state": {"id": "st-pend", "name": "Pending", "type": "unstarted", "color": "#5e6ad2", "position": 1.0},
                    "team": {"id": "t1", "key": "ENG", "name": "Engineering"},
                    "project": None,
                    "cycle": None,
                    "labels": {"nodes": []},
                    "parent": None,
                }
            ]

            def fake_http(url, method, headers, body, timeout):
                q = json.loads(body.decode("utf-8"))["query"]
                if "LinearAssignedIssues(" in q:
                    return 200, json.dumps({
                        "data": {
                            "organization": {"id": "o1", "name": "Acme", "urlKey": "acme"},
                            "viewer": {
                                "id": "u1",
                                "name": "Wojtek",
                                "displayName": "Wojtek",
                                "email": "w@acme.io",
                                "assignedIssues": {
                                    "pageInfo": {"hasNextPage": False, "endCursor": None},
                                    "nodes": list(nodes),
                                },
                            },
                        }
                    }).encode("utf-8")
                if "LinearTeamStates(" in q:
                    return 200, json.dumps({
                        "data": {
                            "teams": {
                                "nodes": [{
                                    "id": "t1",
                                    "key": "ENG",
                                    "name": "Engineering",
                                    "states": {
                                        "nodes": [
                                            {"id": "st-pend", "name": "Pending", "type": "unstarted", "color": "#5e6ad2", "position": 1.0},
                                            {"id": "st-prog", "name": "In Progress", "type": "started", "color": "#f2c94c", "position": 1.0},
                                        ]
                                    },
                                }]
                            }
                        }
                    }).encode("utf-8")
                if "LinearUpdateIssueState" in q:
                    return 500, b'{"errors":[{"message":"Server error"}]}'
                raise AssertionError(f"Unexpected query: {q}")

            client = lh.LinearClient(store, http_fn=fake_http)
            daemon = lh.LinearDaemon(store=store, client=client, emit_fn=emitted.append)

            # Initial sync: no newIssues notifications.
            daemon.sync_now()
            self.assertEqual(emitted[-1]["newIssues"], [])
            self.assertEqual(emitted[-1]["categoryCounts"]["unstarted"], 1)

            # Failed status update rolls back optimistic state cleanly.
            daemon._handle_update_status("iss-1", "st-prog")
            self.assertEqual(emitted[-1]["issues"][0]["state"]["id"], "st-pend")
            self.assertEqual(emitted[-1]["categoryCounts"]["unstarted"], 1)
            self.assertIn("Server error", emitted[-1]["actionError"])

            # Subsequent sync with a newly assigned ticket emits newIssues.
            nodes.append({
                "id": "iss-2",
                "identifier": "ENG-2",
                "title": "New urgent ticket",
                "url": "https://linear.app/acme/issue/ENG-2",
                "branchName": "eng-2",
                "priority": 1,
                "priorityLabel": "Urgent",
                "dueDate": "",
                "updatedAt": "2026-12-31T10:00:00.000Z",
                "createdAt": "2026-12-31T10:00:00.000Z",
                "state": {"id": "st-pend", "name": "Pending", "type": "unstarted", "color": "#5e6ad2", "position": 1.0},
                "team": {"id": "t1", "key": "ENG", "name": "Engineering"},
                "project": None,
                "cycle": None,
                "labels": {"nodes": []},
                "parent": None,
            })
            daemon.sync_now()
            self.assertEqual(len(emitted[-1]["newIssues"]), 1)
            self.assertEqual(emitted[-1]["newIssues"][0]["identifier"], "ENG-2")

            # Toggling includeBacklog resets _known_issue_ids so existing backlog tickets don't notify.
            nodes.append({
                "id": "iss-3",
                "identifier": "ENG-3",
                "title": "Old backlog ticket",
                "url": "https://linear.app/acme/issue/ENG-3",
                "branchName": "eng-3",
                "priority": 4,
                "priorityLabel": "Low",
                "dueDate": "",
                "updatedAt": "2026-12-01T10:00:00.000Z",
                "createdAt": "2026-12-01T10:00:00.000Z",
                "state": {"id": "st-back", "name": "Backlog", "type": "backlog", "color": "", "position": 1.0},
                "team": {"id": "t1", "key": "ENG", "name": "Engineering"},
                "project": None,
                "cycle": None,
                "labels": {"nodes": []},
                "parent": None,
            })
            daemon.config["includeBacklog"] = False
            with mock.patch.object(daemon, "sync_now"):
                daemon.handle_command({"op": "config", "includeBacklog": True})
            self.assertIsNone(daemon._known_issue_ids)
            daemon.sync_now()
            self.assertEqual(emitted[-1]["newIssues"], [])
            # Missing Linear color stays empty so QML falls back to Theme tokens.
            backlog_issue = [i for i in emitted[-1]["issues"] if i["id"] == "iss-3"][0]
            self.assertEqual(backlog_issue["state"]["color"], "")

    def test_daemon_subprocess_stdio_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ)
            env["XDG_DATA_HOME"] = tmp
            # Ensure daemon starts cleanly with no credentials and responds to quit.
            script = str(pathlib.Path(__file__).resolve().parent.parent / "linear_helper.py")
            with subprocess.Popen(
                [sys.executable, script, "--daemon"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                env=env,
            ) as proc:
                assert proc.stdin is not None and proc.stdout is not None
                first_line = proc.stdout.readline()
                state = json.loads(first_line)
                self.assertIn("authenticated", state)
                self.assertIn("categoryCounts", state)
                proc.stdin.write(json.dumps({"op": "config", "refreshInterval": 90}) + "\n")
                proc.stdin.write(json.dumps({"op": "quit"}) + "\n")
                proc.stdin.flush()
                rc = proc.wait(timeout=5)
                self.assertEqual(rc, 0)


if __name__ == "__main__":
    unittest.main()
