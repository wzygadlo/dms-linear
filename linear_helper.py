#!/usr/bin/env python3
"""Backend daemon and CLI helper for the DMS Linear Tickets plugin.

Zero external Python dependencies (Python 3.9+ standard library only).
Handles:
- Secure credential storage via system keyring (secret-tool) with a 0600 file fallback
- Linear GraphQL API authentication via Personal API Key or OAuth 2.0 PKCE
- Paginated fetching of viewer profile, assigned issues, and team workflow states
- Status aggregation by both canonical Linear workflow state type and exact state name
- Interactive issue status updates via Linear's issueUpdate mutation
- Line-delimited JSON stdin/stdout protocol for LinearDaemon.qml
"""

from __future__ import annotations

import argparse
import base64
from datetime import datetime
import hashlib
import html
import http.server
import json
import os
import pathlib
import secrets
import shutil
import stat
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

LINEAR_GRAPHQL_URL = "https://api.linear.app/graphql"
LINEAR_OAUTH_AUTHORIZE_URL = "https://linear.app/oauth/authorize"
LINEAR_OAUTH_TOKEN_URL = "https://api.linear.app/oauth/token"
LINEAR_OAUTH_REVOKE_URL = "https://api.linear.app/oauth/revoke"
USER_AGENT = "dms-linear/0.1.0"

KEYRING_SERVICE = "dms-linear"
KEYRING_ACCOUNT = "default"
DEFAULT_OAUTH_PORT = 18923
DEFAULT_OAUTH_SCOPES = "read,write"
OAUTH_TIMEOUT_SECONDS = 180
MAX_ISSUE_PAGES = 4
HTTP_TIMEOUT_SECONDS = 20

STATE_TYPE_ORDER = {
    "started": 0,
    "unstarted": 1,
    "triage": 2,
    "backlog": 3,
    "completed": 4,
    "canceled": 5,
}

CATEGORY_META = {
    "started": {"label": "In Progress", "shortLabel": "Active", "color": "#f2c94c"},
    "unstarted": {"label": "Pending / Todo", "shortLabel": "Pending", "color": "#5e6ad2"},
    "triage": {"label": "Triage", "shortLabel": "Triage", "color": "#f2994a"},
    "backlog": {"label": "Backlog", "shortLabel": "Backlog", "color": "#94a3b8"},
    "completed": {"label": "Done", "shortLabel": "Done", "color": "#26b5ce"},
    "canceled": {"label": "Canceled", "shortLabel": "Canceled", "color": "#64748b"},
}

VIEWER_ISSUES_PAGE_1_QUERY = """
query LinearAssignedIssues($cursor: String, $filter: IssueFilter) {
  organization {
    id
    name
    urlKey
  }
  viewer {
    id
    name
    displayName
    email
    assignedIssues(first: 50, after: $cursor, filter: $filter, includeArchived: false) {
      pageInfo {
        hasNextPage
        endCursor
      }
      nodes {
        id
        identifier
        title
        url
        branchName
        priority
        priorityLabel
        dueDate
        updatedAt
        createdAt
        state {
          id
          name
          type
          color
          position
        }
        team {
          id
          key
          name
        }
        project {
          id
          name
          color
        }
        cycle {
          id
          name
          number
        }
        labels(first: 5) {
          nodes {
            id
            name
            color
          }
        }
        parent {
          id
          identifier
        }
      }
    }
  }
}
"""

VIEWER_ISSUES_NEXT_PAGE_QUERY = """
query LinearAssignedIssuesNext($cursor: String, $filter: IssueFilter) {
  viewer {
    assignedIssues(first: 50, after: $cursor, filter: $filter, includeArchived: false) {
      pageInfo {
        hasNextPage
        endCursor
      }
      nodes {
        id
        identifier
        title
        url
        branchName
        priority
        priorityLabel
        dueDate
        updatedAt
        createdAt
        state {
          id
          name
          type
          color
          position
        }
        team {
          id
          key
          name
        }
        project {
          id
          name
          color
        }
        cycle {
          id
          name
          number
        }
        labels(first: 5) {
          nodes {
            id
            name
            color
          }
        }
        parent {
          id
          identifier
        }
      }
    }
  }
}
"""

TEAM_STATES_QUERY = """
query LinearTeamStates($teamIds: [ID!]!) {
  teams(first: 50, filter: { id: { in: $teamIds } }) {
    nodes {
      id
      key
      name
      states(first: 50) {
        nodes {
          id
          name
          type
          color
          position
        }
      }
    }
  }
}
"""

VIEWER_CHECK_QUERY = """
query LinearViewerCheck {
  organization {
    id
    name
    urlKey
  }
  viewer {
    id
    name
    displayName
    email
  }
}
"""

ISSUE_UPDATE_STATE_MUTATION = """
mutation LinearUpdateIssueState($id: String!, $stateId: String!) {
  issueUpdate(id: $id, input: { stateId: $stateId }) {
    success
    issue {
      id
      identifier
      updatedAt
      state {
        id
        name
        type
        color
        position
      }
    }
  }
}
"""


class LinearApiError(RuntimeError):
    """Raised when a Linear API or OAuth request fails."""

    def __init__(self, message: str, status_code: int | None = None, auth_error: bool = False):
        super().__init__(message)
        self.status_code = status_code
        self.auth_error = auth_error


def default_data_dir() -> pathlib.Path:
    xdg = os.environ.get("XDG_DATA_HOME")
    if xdg:
        return pathlib.Path(xdg) / "dms-linear"
    return pathlib.Path.home() / ".local" / "share" / "dms-linear"


def generate_pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def build_oauth_authorize_url(
    client_id: str,
    redirect_uri: str,
    state: str,
    code_challenge: str,
    scope: str = DEFAULT_OAUTH_SCOPES,
) -> str:
    params = urllib.parse.urlencode(
        {
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "scope": scope,
            "state": state,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
            "prompt": "consent",
        }
    )
    return f"{LINEAR_OAUTH_AUTHORIZE_URL}?{params}"


class CredentialStore:
    """Stores Linear credentials in system keyring (secret-tool) or a 0600 file."""

    def __init__(
        self,
        fallback_path: pathlib.Path | None = None,
        secret_tool_bin: str | None = None,
        use_keyring: bool = True,
    ):
        self.fallback_path = fallback_path or (default_data_dir() / "credentials.json")
        self.secret_tool_bin = secret_tool_bin if secret_tool_bin is not None else shutil.which("secret-tool")
        self.use_keyring = use_keyring and bool(self.secret_tool_bin)

    def _run_secret_tool(
        self,
        args: list[str],
        stdin_text: str | None = None,
    ) -> subprocess.CompletedProcess[str] | None:
        if not self.use_keyring or not self.secret_tool_bin:
            return None
        try:
            return subprocess.run(
                [self.secret_tool_bin, *args],
                input=stdin_text,
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return None

    def load(self) -> tuple[dict[str, Any] | None, str]:
        """Returns (credentials_dict_or_None, backend_name)."""
        if self.use_keyring:
            res = self._run_secret_tool(
                ["lookup", "service", KEYRING_SERVICE, "account", KEYRING_ACCOUNT]
            )
            if res is not None and res.returncode == 0 and res.stdout.strip():
                try:
                    data = json.loads(res.stdout)
                    if isinstance(data, dict) and data.get("token"):
                        return data, "keyring"
                except json.JSONDecodeError:
                    pass

        if self.fallback_path.exists():
            try:
                raw = self.fallback_path.read_text(encoding="utf-8")
                data = json.loads(raw)
                if isinstance(data, dict) and data.get("token"):
                    return data, "file"
            except (OSError, json.JSONDecodeError):
                pass

        return None, "none"

    def save(self, creds: dict[str, Any]) -> str:
        """Persists credentials and returns the backend name ('keyring' or 'file')."""
        payload = json.dumps(creds, separators=(",", ":"))
        if self.use_keyring:
            res = self._run_secret_tool(
                [
                    "store",
                    "--label",
                    "DMS Linear Tickets",
                    "service",
                    KEYRING_SERVICE,
                    "account",
                    KEYRING_ACCOUNT,
                ],
                stdin_text=payload,
            )
            if res is not None and res.returncode == 0:
                self._remove_fallback_file()
                return "keyring"

        self._write_fallback_file(payload)
        return "file"

    def clear(self) -> None:
        if self.use_keyring:
            self._run_secret_tool(
                ["clear", "service", KEYRING_SERVICE, "account", KEYRING_ACCOUNT]
            )
        self._remove_fallback_file()

    def _write_fallback_file(self, payload: str) -> None:
        parent = self.fallback_path.parent
        parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(parent, stat.S_IRWXU)
        except OSError:
            pass
        tmp_path = parent / f".credentials.{os.getpid()}.{secrets.token_hex(6)}.tmp"
        fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload)
            os.chmod(tmp_path, 0o600)
            os.replace(tmp_path, self.fallback_path)
            os.chmod(self.fallback_path, 0o600)
        except Exception:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise

    def _remove_fallback_file(self) -> None:
        try:
            self.fallback_path.unlink(missing_ok=True)
        except OSError:
            pass


def _default_http_request(
    url: str,
    method: str,
    headers: dict[str, str],
    body: bytes | None,
    timeout: int = HTTP_TIMEOUT_SECONDS,
) -> tuple[int, bytes]:
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        data = exc.read() if exc.fp else b""
        return exc.code, data
    except urllib.error.URLError as exc:
        raise LinearApiError(f"Network error contacting Linear: {exc.reason}") from exc
    except TimeoutError as exc:
        raise LinearApiError("Timed out contacting Linear API") from exc


def normalize_issue(node: dict[str, Any]) -> dict[str, Any]:
    state = node.get("state") or {}
    team = node.get("team") or {}
    project = node.get("project") or {}
    cycle = node.get("cycle") or {}
    parent = node.get("parent") or {}
    labels_nodes = ((node.get("labels") or {}).get("nodes")) or []

    state_type = state.get("type") or "unstarted"
    fallback_color = CATEGORY_META.get(state_type, {}).get("color", "#94a3b8")

    return {
        "id": node.get("id") or "",
        "identifier": node.get("identifier") or "",
        "title": node.get("title") or "",
        "url": node.get("url") or "",
        "branchName": node.get("branchName") or "",
        "priority": int(node.get("priority") or 0),
        "priorityLabel": node.get("priorityLabel") or "No priority",
        "dueDate": node.get("dueDate") or "",
        "updatedAt": node.get("updatedAt") or "",
        "createdAt": node.get("createdAt") or "",
        "state": {
            "id": state.get("id") or "",
            "name": state.get("name") or "Unknown",
            "type": state_type,
            "color": state.get("color") or fallback_color,
            "position": float(state.get("position") or 0.0),
        },
        "team": {
            "id": team.get("id") or "",
            "key": team.get("key") or "",
            "name": team.get("name") or "",
        },
        "project": (
            {
                "id": project.get("id") or "",
                "name": project.get("name") or "",
                "color": project.get("color") or "",
            }
            if project.get("id")
            else None
        ),
        "cycle": (
            {
                "id": cycle.get("id") or "",
                "name": cycle.get("name") or (f"Cycle {cycle.get('number')}" if cycle.get("number") else ""),
                "number": cycle.get("number"),
            }
            if cycle.get("id")
            else None
        ),
        "parentIdentifier": parent.get("identifier") or "",
        "labels": [
            {
                "id": lbl.get("id") or "",
                "name": lbl.get("name") or "",
                "color": lbl.get("color") or "#94a3b8",
            }
            for lbl in labels_nodes
            if lbl.get("name")
        ],
    }


def _iso_timestamp(value: str) -> float:
    if not value:
        return 0.0
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def _priority_sort_key(priority: int) -> int:
    # Linear priority: 1=Urgent, 2=High, 3=Medium, 4=Low, 0=No priority (sort last).
    return priority if priority > 0 else 5


def sort_issues(issues: list[dict[str, Any]], sort_mode: str = "priority") -> list[dict[str, Any]]:
    if sort_mode == "updated":
        return sorted(
            issues,
            key=lambda i: (_iso_timestamp(i.get("updatedAt") or ""), i.get("identifier") or ""),
            reverse=True,
        )
    if sort_mode == "due":
        return sorted(
            issues,
            key=lambda i: (
                0 if i.get("dueDate") else 1,
                i.get("dueDate") or "9999-12-31",
                _priority_sort_key(int(i.get("priority") or 0)),
            ),
        )
    if sort_mode == "status":
        return sorted(
            issues,
            key=lambda i: (
                STATE_TYPE_ORDER.get((i.get("state") or {}).get("type", ""), 99),
                float((i.get("state") or {}).get("position") or 0.0),
                _priority_sort_key(int(i.get("priority") or 0)),
                i.get("identifier") or "",
            ),
        )
    # Default: priority (Urgent -> High -> Medium -> Low -> None), then active status, then recently updated.
    return sorted(
        issues,
        key=lambda i: (
            _priority_sort_key(int(i.get("priority") or 0)),
            STATE_TYPE_ORDER.get((i.get("state") or {}).get("type", ""), 99),
            -_iso_timestamp(i.get("updatedAt") or ""),
        ),
    )


def summarize_issues(issues: list[dict[str, Any]]) -> dict[str, Any]:
    category_counts = {key: 0 for key in STATE_TYPE_ORDER}
    category_colors = {key: "" for key in STATE_TYPE_ORDER}
    seen_category_color: set[str] = set()
    by_name: dict[str, dict[str, Any]] = {}

    for issue in issues:
        state = issue.get("state") or {}
        st_type = state.get("type") or "unstarted"
        st_name = state.get("name") or "Unknown"
        st_color = state.get("color") or ""
        st_pos = float(state.get("position") or 0.0)

        if st_type in category_counts:
            category_counts[st_type] += 1
            if st_type not in seen_category_color and state.get("color"):
                category_colors[st_type] = state["color"]
                seen_category_color.add(st_type)

        entry = by_name.get(st_name)
        if entry is None:
            by_name[st_name] = {
                "name": st_name,
                "type": st_type,
                "color": st_color,
                "position": st_pos,
                "count": 1,
            }
        else:
            entry["count"] += 1
            entry["position"] = min(entry["position"], st_pos)

    status_counts = sorted(
        by_name.values(),
        key=lambda s: (
            STATE_TYPE_ORDER.get(s["type"], 99),
            s["position"],
            s["name"].lower(),
        ),
    )

    active_count = category_counts["started"] + category_counts["unstarted"] + category_counts["triage"]
    open_count = active_count + category_counts["backlog"]

    return {
        "totalCount": len(issues),
        "openCount": open_count,
        "activeCount": active_count,
        "categoryCounts": category_counts,
        "categoryColors": category_colors,
        "statusCounts": status_counts,
    }


def sort_team_states(states: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(
        states,
        key=lambda s: (
            STATE_TYPE_ORDER.get(s.get("type") or "", 99),
            float(s.get("position") or 0.0),
            (s.get("name") or "").lower(),
        ),
    )


class LinearClient:
    """Linear GraphQL & OAuth HTTP client with automatic refresh token rotation."""

    def __init__(
        self,
        store: CredentialStore,
        http_fn: Callable[[str, str, dict[str, str], bytes | None, int], tuple[int, bytes]] = _default_http_request,
    ):
        self.store = store
        self.http_fn = http_fn

    def _auth_header(self, creds: dict[str, Any]) -> str:
        token = str(creds.get("token") or "").strip()
        if not token:
            raise LinearApiError("Not signed in to Linear", auth_error=True)
        if creds.get("authType") == "oauth":
            return f"Bearer {token}"
        # Personal API keys must NOT have a Bearer prefix.
        return token

    def refresh_oauth_token(self, creds: dict[str, Any]) -> dict[str, Any]:
        refresh_token = str(creds.get("refreshToken") or "").strip()
        client_id = str(creds.get("clientId") or "").strip()
        if not refresh_token or not client_id:
            raise LinearApiError("OAuth session expired. Please sign in again.", status_code=401, auth_error=True)

        form = urllib.parse.urlencode(
            {
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
                "client_id": client_id,
            }
        ).encode("utf-8")
        status, body = self.http_fn(
            LINEAR_OAUTH_TOKEN_URL,
            "POST",
            {
                "Content-Type": "application/x-www-form-urlencoded",
                "Accept": "application/json",
                "User-Agent": USER_AGENT,
            },
            form,
            HTTP_TIMEOUT_SECONDS,
        )
        parsed = self._parse_json(body, status)
        if status >= 400 or not parsed.get("access_token"):
            err_msg = parsed.get("error_description") or parsed.get("error") or f"OAuth refresh failed (HTTP {status})"
            raise LinearApiError(str(err_msg), status_code=status, auth_error=True)

        expires_in = int(parsed.get("expires_in") or 0)
        new_creds = {
            "authType": "oauth",
            "token": parsed["access_token"],
            "refreshToken": parsed.get("refresh_token") or refresh_token,
            "clientId": client_id,
            "expiresAt": int(time.time()) + expires_in if expires_in > 0 else 0,
        }
        self.store.save(new_creds)
        return new_creds

    def exchange_oauth_code(
        self,
        client_id: str,
        code: str,
        redirect_uri: str,
        code_verifier: str,
    ) -> dict[str, Any]:
        form = urllib.parse.urlencode(
            {
                "grant_type": "authorization_code",
                "client_id": client_id,
                "code": code,
                "redirect_uri": redirect_uri,
                "code_verifier": code_verifier,
            }
        ).encode("utf-8")
        status, body = self.http_fn(
            LINEAR_OAUTH_TOKEN_URL,
            "POST",
            {
                "Content-Type": "application/x-www-form-urlencoded",
                "Accept": "application/json",
                "User-Agent": USER_AGENT,
            },
            form,
            HTTP_TIMEOUT_SECONDS,
        )
        parsed = self._parse_json(body, status)
        if status >= 400 or not parsed.get("access_token"):
            err_msg = parsed.get("error_description") or parsed.get("error") or f"OAuth token exchange failed (HTTP {status})"
            raise LinearApiError(str(err_msg), status_code=status, auth_error=True)

        expires_in = int(parsed.get("expires_in") or 0)
        return {
            "authType": "oauth",
            "token": parsed["access_token"],
            "refreshToken": parsed.get("refresh_token") or "",
            "clientId": client_id,
            "expiresAt": int(time.time()) + expires_in if expires_in > 0 else 0,
        }

    def revoke_oauth_token(self, creds: dict[str, Any]) -> None:
        if creds.get("authType") != "oauth":
            return
        token = str(creds.get("token") or "").strip()
        client_id = str(creds.get("clientId") or "").strip()
        if not token:
            return
        payload: dict[str, str] = {"token": token, "token_type_hint": "access_token"}
        if client_id:
            payload["client_id"] = client_id
        try:
            self.http_fn(
                LINEAR_OAUTH_REVOKE_URL,
                "POST",
                {
                    "Content-Type": "application/x-www-form-urlencoded",
                    "User-Agent": USER_AGENT,
                },
                urllib.parse.urlencode(payload).encode("utf-8"),
                10,
            )
        except LinearApiError:
            pass

    @staticmethod
    def _parse_json(body: bytes, status: int) -> dict[str, Any]:
        if not body:
            return {}
        try:
            data = json.loads(body.decode("utf-8"))
            return data if isinstance(data, dict) else {}
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise LinearApiError(f"Invalid JSON response from Linear (HTTP {status})", status_code=status) from exc

    def graphql(
        self,
        query: str,
        variables: dict[str, Any] | None = None,
        creds_override: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        creds = creds_override
        if creds is None:
            creds, _ = self.store.load()
        if not creds:
            raise LinearApiError("Not signed in to Linear", status_code=401, auth_error=True)

        # Proactive refresh if OAuth token is near expiry.
        if (
            creds_override is None
            and creds.get("authType") == "oauth"
            and creds.get("refreshToken")
            and int(creds.get("expiresAt") or 0) > 0
            and time.time() >= int(creds["expiresAt"]) - 300
        ):
            creds = self.refresh_oauth_token(creds)

        def execute(active_creds: dict[str, Any]) -> tuple[int, dict[str, Any]]:
            body = json.dumps({"query": query, "variables": variables or {}}).encode("utf-8")
            status, raw = self.http_fn(
                LINEAR_GRAPHQL_URL,
                "POST",
                {
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                    "Authorization": self._auth_header(active_creds),
                    "User-Agent": USER_AGENT,
                },
                body,
                HTTP_TIMEOUT_SECONDS,
            )
            return status, self._parse_json(raw, status)

        status, parsed = execute(creds)
        if status == 401 and creds_override is None and creds.get("authType") == "oauth" and creds.get("refreshToken"):
            creds = self.refresh_oauth_token(creds)
            status, parsed = execute(creds)

        if status == 401:
            raise LinearApiError("Authentication failed. Check your API key or sign in again.", status_code=401, auth_error=True)

        if status == 429:
            raise LinearApiError("Linear API rate limit reached. Retrying shortly.", status_code=429)

        errors = parsed.get("errors")
        if errors and isinstance(errors, list):
            first_msg = errors[0].get("message") if isinstance(errors[0], dict) else str(errors[0])
            is_auth = "authentication" in str(first_msg).lower() or status == 401
            raise LinearApiError(f"Linear GraphQL error: {first_msg}", status_code=status, auth_error=is_auth)

        if status >= 400:
            raise LinearApiError(f"Linear API returned HTTP {status}", status_code=status)

        data = parsed.get("data")
        if not isinstance(data, dict):
            raise LinearApiError("Unexpected empty response from Linear API", status_code=status)
        return data

    def verify_credentials(self, creds: dict[str, Any]) -> dict[str, Any]:
        data = self.graphql(VIEWER_CHECK_QUERY, creds_override=creds)
        viewer = data.get("viewer") or {}
        org = data.get("organization") or {}
        if not viewer.get("id"):
            raise LinearApiError("Could not read viewer profile from Linear", auth_error=True)
        return {
            "viewer": {
                "id": viewer.get("id") or "",
                "name": viewer.get("name") or "",
                "displayName": viewer.get("displayName") or viewer.get("name") or "",
                "email": viewer.get("email") or "",
            },
            "organization": {
                "id": org.get("id") or "",
                "name": org.get("name") or "",
                "urlKey": org.get("urlKey") or "",
            },
        }

    def fetch_snapshot(
        self,
        include_backlog: bool = True,
        include_completed: bool = False,
        include_canceled: bool = False,
        sort_mode: str = "priority",
    ) -> dict[str, Any]:
        state_types = ["started", "unstarted", "triage"]
        if include_backlog:
            state_types.append("backlog")
        if include_completed:
            state_types.append("completed")
        if include_canceled:
            state_types.append("canceled")

        issue_filter = {"state": {"type": {"in": state_types}}}

        issues: list[dict[str, Any]] = []
        viewer_info: dict[str, Any] = {}
        org_info: dict[str, Any] = {}
        cursor: str | None = None

        for page_idx in range(MAX_ISSUE_PAGES):
            query = VIEWER_ISSUES_PAGE_1_QUERY if page_idx == 0 else VIEWER_ISSUES_NEXT_PAGE_QUERY
            data = self.graphql(query, {"cursor": cursor, "filter": issue_filter})

            if page_idx == 0:
                org = data.get("organization") or {}
                org_info = {
                    "id": org.get("id") or "",
                    "name": org.get("name") or "",
                    "urlKey": org.get("urlKey") or "",
                }
                viewer = data.get("viewer") or {}
                viewer_info = {
                    "id": viewer.get("id") or "",
                    "name": viewer.get("name") or "",
                    "displayName": viewer.get("displayName") or viewer.get("name") or "",
                    "email": viewer.get("email") or "",
                }
            else:
                viewer = data.get("viewer") or {}

            assigned = viewer.get("assignedIssues") or {}
            nodes = assigned.get("nodes") or []
            for node in nodes:
                if isinstance(node, dict):
                    issues.append(normalize_issue(node))

            page_info = assigned.get("pageInfo") or {}
            if not page_info.get("hasNextPage") or not page_info.get("endCursor"):
                break
            cursor = str(page_info["endCursor"])

        team_ids = sorted({i["team"]["id"] for i in issues if i.get("team", {}).get("id")})
        team_states: dict[str, list[dict[str, Any]]] = {}
        if team_ids:
            try:
                states_data = self.graphql(TEAM_STATES_QUERY, {"teamIds": team_ids})
                for team_node in (states_data.get("teams") or {}).get("nodes") or []:
                    tid = team_node.get("id")
                    if not tid:
                        continue
                    raw_states = ((team_node.get("states") or {}).get("nodes")) or []
                    team_states[tid] = sort_team_states(
                        [
                            {
                                "id": st.get("id") or "",
                                "name": st.get("name") or "",
                                "type": st.get("type") or "unstarted",
                                "color": st.get("color") or CATEGORY_META.get(st.get("type") or "", {}).get("color", "#94a3b8"),
                                "position": float(st.get("position") or 0.0),
                            }
                            for st in raw_states
                            if st.get("id")
                        ]
                    )
            except LinearApiError:
                # Non-fatal: still return the fetched tickets even if team states query fails.
                pass

        sorted_issues = sort_issues(issues, sort_mode=sort_mode)
        summary = summarize_issues(sorted_issues)
        return {
            "viewer": viewer_info,
            "organization": org_info,
            "issues": sorted_issues,
            "teamStates": team_states,
            **summary,
        }

    def update_issue_state(self, issue_id: str, state_id: str) -> dict[str, Any]:
        data = self.graphql(
            ISSUE_UPDATE_STATE_MUTATION,
            {"id": issue_id, "stateId": state_id},
        )
        result = data.get("issueUpdate") or {}
        if not result.get("success"):
            raise LinearApiError("Linear rejected the status update")
        return result.get("issue") or {}


def _render_oauth_html(title: str, message: str, ok: bool) -> bytes:
    accent = "#5e6ad2" if ok else "#e5484d"
    badge = "Connected" if ok else "Error"
    doc = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>{html.escape(title)}</title>
<style>
  body {{ font-family: system-ui, -apple-system, sans-serif; background: #111216; color: #eceef2;
         display: grid; place-items: center; min-height: 100vh; margin: 0; }}
  .card {{ background: #1a1c23; border: 1px solid #2c303d; border-radius: 14px; padding: 28px 32px;
           max-width: 440px; text-align: center; box-shadow: 0 12px 40px rgba(0,0,0,0.4); }}
  .badge {{ display: inline-block; background: {accent}; color: #fff; font-size: 12px; font-weight: 600;
            padding: 4px 10px; border-radius: 999px; margin-bottom: 12px; }}
  h1 {{ font-size: 20px; margin: 0 0 10px; }}
  p {{ color: #a7b0c2; font-size: 14px; line-height: 1.5; margin: 0; }}
</style>
</head>
<body>
  <div class="card">
    <div class="badge">{badge}</div>
    <h1>{html.escape(title)}</h1>
    <p>{html.escape(message)}</p>
  </div>
</body>
</html>
"""
    return doc.encode("utf-8")


class OAuthFlowManager:
    """Runs a cancellable localhost OAuth 2.0 PKCE callback server."""

    def __init__(self, open_browser_fn: Callable[[str], None] | None = None):
        self._lock = threading.Lock()
        self._server: http.server.ThreadingHTTPServer | None = None
        self._cancel_event: threading.Event | None = None
        self._open_browser_fn = open_browser_fn or self._default_open_browser

    @staticmethod
    def _default_open_browser(url: str) -> None:
        xdg_open = shutil.which("xdg-open")
        gio = shutil.which("gio")
        if xdg_open:
            cmd = [xdg_open, url]
        elif gio:
            cmd = [gio, "open", url]
        else:
            raise LinearApiError("Could not find xdg-open or gio to launch your browser")
        subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )

    def cancel(self) -> None:
        with self._lock:
            if self._cancel_event is not None:
                self._cancel_event.set()
            srv = self._server
        if srv is not None:
            try:
                srv.shutdown()
            except OSError:
                pass

    def run_flow(
        self,
        client: LinearClient,
        client_id: str,
        port: int = DEFAULT_OAUTH_PORT,
        timeout: int = OAUTH_TIMEOUT_SECONDS,
        on_url_ready: Callable[[str], None] | None = None,
    ) -> dict[str, Any]:
        self.cancel()

        verifier, challenge = generate_pkce_pair()
        expected_state = secrets.token_urlsafe(32)
        result_box: dict[str, Any] = {}
        done_event = threading.Event()
        cancel_event = threading.Event()

        class CallbackHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def do_GET(self) -> None:  # noqa: N802
                parsed = urllib.parse.urlsplit(self.path)
                if parsed.path not in ("/callback", "/"):
                    self.send_response(404)
                    self.end_headers()
                    return

                qs = urllib.parse.parse_qs(parsed.query)
                error = (qs.get("error") or [""])[0]
                error_desc = (qs.get("error_description") or [""])[0]
                returned_state = (qs.get("state") or [""])[0]
                code = (qs.get("code") or [""])[0]

                if error:
                    msg = error_desc or error
                    result_box["error"] = f"Linear authorization declined: {msg}"
                    body = _render_oauth_html("Authorization Failed", msg, ok=False)
                    self._send_html(400, body)
                    done_event.set()
                    return

                if not returned_state or not secrets.compare_digest(returned_state, expected_state):
                    result_box["error"] = "OAuth state mismatch (possible CSRF). Please retry."
                    body = _render_oauth_html("Security Check Failed", "State parameter did not match.", ok=False)
                    self._send_html(400, body)
                    done_event.set()
                    return

                if not code:
                    result_box["error"] = "Linear callback did not include an authorization code."
                    body = _render_oauth_html("Missing Code", "No authorization code was returned.", ok=False)
                    self._send_html(400, body)
                    done_event.set()
                    return

                result_box["code"] = code
                body = _render_oauth_html(
                    "Signed in to Linear",
                    "DMS Linear Tickets received your authorization. You can close this browser tab.",
                    ok=True,
                )
                self._send_html(200, body)
                done_event.set()

            def _send_html(self, status_code: int, body: bytes) -> None:
                self.send_response(status_code)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)

        class ReusableHTTPServer(http.server.ThreadingHTTPServer):
            allow_reuse_address = True

        try:
            server = ReusableHTTPServer(("127.0.0.1", port), CallbackHandler)
        except OSError as exc:
            raise LinearApiError(f"Could not bind OAuth callback port {port}: {exc}") from exc

        actual_port = server.server_address[1]
        redirect_uri = f"http://127.0.0.1:{actual_port}/callback"
        authorize_url = build_oauth_authorize_url(
            client_id=client_id,
            redirect_uri=redirect_uri,
            state=expected_state,
            code_challenge=challenge,
        )

        with self._lock:
            self._server = server
            self._cancel_event = cancel_event

        serve_thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.2}, daemon=True)
        serve_thread.start()

        try:
            if on_url_ready is not None:
                on_url_ready(authorize_url)
            self._open_browser_fn(authorize_url)

            deadline = time.monotonic() + timeout
            while not done_event.is_set() and not cancel_event.is_set():
                if time.monotonic() >= deadline:
                    raise LinearApiError("OAuth login timed out waiting for browser authorization.")
                done_event.wait(0.2)

            if cancel_event.is_set() and not done_event.is_set():
                raise LinearApiError("OAuth login cancelled.")

            if "error" in result_box:
                raise LinearApiError(result_box["error"], auth_error=True)

            code = result_box.get("code")
            if not code:
                raise LinearApiError("OAuth login did not complete.", auth_error=True)

            return client.exchange_oauth_code(
                client_id=client_id,
                code=code,
                redirect_uri=redirect_uri,
                code_verifier=verifier,
            )
        finally:
            try:
                server.shutdown()
                server.server_close()
            except OSError:
                pass
            with self._lock:
                if self._server is server:
                    self._server = None
                    self._cancel_event = None


class LinearDaemon:
    """Line-delimited JSON stdin/stdout daemon controlled by LinearDaemon.qml."""

    def __init__(
        self,
        store: CredentialStore | None = None,
        client: LinearClient | None = None,
        oauth: OAuthFlowManager | None = None,
        emit_fn: Callable[[dict[str, Any]], None] | None = None,
    ):
        self.store = store or CredentialStore()
        self.client = client or LinearClient(self.store)
        # In daemon mode, LinearDaemon.qml opens state.oauthUrl via Qt.openUrlExternally.
        self.oauth = oauth or OAuthFlowManager(open_browser_fn=lambda _url: None)
        self._emit_fn = emit_fn or self._stdout_emit
        self._emit_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._sync_lock = threading.Lock()
        self._resync_requested = False

        self.config: dict[str, Any] = {
            "refreshInterval": 120,
            "includeBacklog": True,
            "includeCompleted": False,
            "includeCanceled": False,
            "sortMode": "priority",
            "oauthClientId": "",
            "oauthPort": DEFAULT_OAUTH_PORT,
        }
        self._known_issue_ids: set[str] | None = None
        self._state: dict[str, Any] = self._initial_state()

    def _initial_state(self) -> dict[str, Any]:
        creds, backend = self.store.load()
        return {
            "authenticated": bool(creds),
            "authType": (creds or {}).get("authType") or "",
            "storageBackend": backend,
            "loading": False,
            "oauthPending": False,
            "oauthUrl": "",
            "error": "",
            "lastSynced": 0,
            "viewer": None,
            "organization": None,
            "issues": [],
            "teamStates": {},
            "totalCount": 0,
            "openCount": 0,
            "activeCount": 0,
            "categoryCounts": {key: 0 for key in STATE_TYPE_ORDER},
            "categoryColors": {key: "" for key in STATE_TYPE_ORDER},
            "statusCounts": [],
            "newIssues": [],
            "actionMessage": "",
            "actionError": "",
        }

    @staticmethod
    def _stdout_emit(payload: dict[str, Any]) -> None:
        sys.stdout.write(json.dumps(payload, separators=(",", ":")) + "\n")
        sys.stdout.flush()

    def emit_state(self, clear_transient: bool = False) -> None:
        with self._state_lock:
            snapshot = json.loads(json.dumps(self._state))
            if clear_transient:
                self._state["newIssues"] = []
                self._state["actionMessage"] = ""
                self._state["actionError"] = ""
        with self._emit_lock:
            self._emit_fn(snapshot)

    def sync_now(self) -> None:
        if not self._sync_lock.acquire(blocking=False):
            with self._state_lock:
                self._resync_requested = True
            return
        try:
            while True:
                with self._state_lock:
                    self._resync_requested = False
                self._sync_once()
                with self._state_lock:
                    if not self._resync_requested or self._stop_event.is_set():
                        break
        finally:
            self._sync_lock.release()

    def _sync_once(self) -> None:
        try:
            creds, backend = self.store.load()
            if not creds:
                with self._state_lock:
                    self._state.update(
                        {
                            "authenticated": False,
                            "authType": "",
                            "storageBackend": backend,
                            "loading": False,
                            "viewer": None,
                            "organization": None,
                            "issues": [],
                            "teamStates": {},
                            "totalCount": 0,
                            "openCount": 0,
                            "activeCount": 0,
                            "categoryCounts": {key: 0 for key in STATE_TYPE_ORDER},
                            "statusCounts": [],
                            "newIssues": [],
                        }
                    )
                self._known_issue_ids = None
                self.emit_state(clear_transient=True)
                return

            with self._state_lock:
                self._state["loading"] = True
                self._state["storageBackend"] = backend
                self._state["authType"] = creds.get("authType") or ""
                self._state["authenticated"] = True
                cfg = dict(self.config)
            self.emit_state()

            snap = self.client.fetch_snapshot(
                include_backlog=bool(cfg.get("includeBacklog", True)),
                include_completed=bool(cfg.get("includeCompleted", False)),
                include_canceled=bool(cfg.get("includeCanceled", False)),
                sort_mode=str(cfg.get("sortMode") or "priority"),
            )

            current_ids = {i["id"] for i in snap["issues"] if i.get("id")}
            newly_assigned: list[dict[str, str]] = []
            if self._known_issue_ids is not None:
                added_ids = current_ids - self._known_issue_ids
                for issue in snap["issues"]:
                    if issue.get("id") in added_ids and (issue.get("state") or {}).get("type") not in ("completed", "canceled"):
                        newly_assigned.append(
                            {
                                "id": issue["id"],
                                "identifier": issue["identifier"],
                                "title": issue["title"],
                                "url": issue["url"],
                            }
                        )
            self._known_issue_ids = current_ids

            _, refreshed_backend = self.store.load()
            with self._state_lock:
                self._state.update(snap)
                self._state["authenticated"] = True
                self._state["storageBackend"] = refreshed_backend
                self._state["loading"] = False
                self._state["error"] = ""
                self._state["lastSynced"] = int(time.time())
                self._state["newIssues"] = newly_assigned
            self.emit_state(clear_transient=True)

        except LinearApiError as exc:
            with self._state_lock:
                self._state["loading"] = False
                self._state["error"] = str(exc)
                if exc.auth_error:
                    self._state["authenticated"] = False
            self.emit_state(clear_transient=True)
        except Exception as exc:  # pragma: no cover - defensive guard
            with self._state_lock:
                self._state["loading"] = False
                self._state["error"] = f"Unexpected error: {exc}"
            self.emit_state(clear_transient=True)

    def _handle_set_api_key(self, api_key: str) -> None:
        cleaned = api_key.strip()
        if not cleaned:
            with self._state_lock:
                self._state["actionError"] = "API key cannot be empty."
            self.emit_state(clear_transient=True)
            return

        with self._state_lock:
            self._state["loading"] = True
            self._state["error"] = ""
            self._state["actionError"] = ""
        self.emit_state()

        candidate = {"authType": "api_key", "token": cleaned}
        try:
            profile = self.client.verify_credentials(candidate)
            backend = self.store.save(candidate)
            with self._state_lock:
                self._state["authenticated"] = True
                self._state["authType"] = "api_key"
                self._state["storageBackend"] = backend
                self._state["viewer"] = profile["viewer"]
                self._state["organization"] = profile["organization"]
                self._state["actionMessage"] = f"Signed in as {profile['viewer']['displayName']}"
                self._state["error"] = ""
            self._known_issue_ids = None
            self.emit_state(clear_transient=True)
            self.sync_now()
        except LinearApiError as exc:
            with self._state_lock:
                self._state["loading"] = False
                self._state["actionError"] = str(exc)
                self._state["error"] = str(exc)
            self.emit_state(clear_transient=True)

    def _handle_oauth_login(self, client_id: str, port: int) -> None:
        cid = client_id.strip()
        if not cid:
            with self._state_lock:
                self._state["actionError"] = "Enter your Linear OAuth Client ID first."
            self.emit_state(clear_transient=True)
            return

        with self._state_lock:
            self._state["oauthPending"] = True
            self._state["oauthUrl"] = ""
            self._state["error"] = ""
            self._state["actionError"] = ""
        self.emit_state()

        def on_url(url: str) -> None:
            with self._state_lock:
                self._state["oauthUrl"] = url
            self.emit_state()

        try:
            creds = self.oauth.run_flow(
                client=self.client,
                client_id=cid,
                port=port,
                on_url_ready=on_url,
            )
            profile = self.client.verify_credentials(creds)
            backend = self.store.save(creds)
            with self._state_lock:
                self._state["oauthPending"] = False
                self._state["oauthUrl"] = ""
                self._state["authenticated"] = True
                self._state["authType"] = "oauth"
                self._state["storageBackend"] = backend
                self._state["viewer"] = profile["viewer"]
                self._state["organization"] = profile["organization"]
                self._state["actionMessage"] = f"Signed in as {profile['viewer']['displayName']}"
                self._state["error"] = ""
            self._known_issue_ids = None
            self.emit_state(clear_transient=True)
            self.sync_now()
        except LinearApiError as exc:
            with self._state_lock:
                self._state["oauthPending"] = False
                self._state["oauthUrl"] = ""
                self._state["actionError"] = str(exc)
            self.emit_state(clear_transient=True)

    def _handle_logout(self) -> None:
        self.oauth.cancel()
        creds, _ = self.store.load()
        if creds:
            self.client.revoke_oauth_token(creds)
        self.store.clear()
        self._known_issue_ids = None
        with self._state_lock:
            self._state = self._initial_state()
            self._state["actionMessage"] = "Signed out of Linear."
        self.emit_state(clear_transient=True)

    def _handle_update_status(self, issue_id: str, state_id: str) -> None:
        if not issue_id or not state_id:
            return

        # Optimistic local update for snappy UI responsiveness.
        with self._state_lock:
            previous_issues = json.loads(json.dumps(self._state.get("issues") or []))
            target_state = None
            for issue in self._state.get("issues") or []:
                if issue.get("id") == issue_id:
                    tid = (issue.get("team") or {}).get("id") or ""
                    for st in (self._state.get("teamStates") or {}).get(tid) or []:
                        if st.get("id") == state_id:
                            target_state = dict(st)
                            break
                    if target_state:
                        issue["state"] = target_state
                    break
            if target_state:
                sort_mode = str(self.config.get("sortMode") or "priority")
                self._state["issues"] = sort_issues(self._state["issues"], sort_mode=sort_mode)
                self._state.update(summarize_issues(self._state["issues"]))
        self.emit_state()

        try:
            updated = self.client.update_issue_state(issue_id, state_id)
            st_name = ((updated.get("state") or {}).get("name")) or (target_state["name"] if target_state else "updated")
            ident = updated.get("identifier") or ""
            with self._state_lock:
                self._state["actionMessage"] = f"{ident} moved to {st_name}".strip()
            self.emit_state(clear_transient=True)
            self.sync_now()
        except LinearApiError as exc:
            with self._state_lock:
                self._state["issues"] = previous_issues
                self._state.update(summarize_issues(previous_issues))
                self._state["actionError"] = str(exc)
            self.emit_state(clear_transient=True)

    def handle_command(self, cmd: dict[str, Any]) -> None:
        op = str(cmd.get("op") or "").strip()
        if op == "config":
            needs_sync = False
            with self._state_lock:
                for key in ("refreshInterval", "includeBacklog", "includeCompleted", "includeCanceled", "sortMode", "oauthClientId", "oauthPort"):
                    if key in cmd:
                        old_val = self.config.get(key)
                        new_val = cmd[key]
                        if key in ("refreshInterval", "oauthPort"):
                            try:
                                new_val = int(new_val)
                            except (TypeError, ValueError):
                                continue
                        if old_val != new_val:
                            self.config[key] = new_val
                            if key in ("includeBacklog", "includeCompleted", "includeCanceled", "sortMode"):
                                needs_sync = True
                if self._state.get("issues") and "sortMode" in cmd:
                    self._state["issues"] = sort_issues(self._state["issues"], sort_mode=str(self.config["sortMode"]))
            self._wake_event.set()
            if needs_sync:
                threading.Thread(target=self.sync_now, daemon=True).start()
            else:
                self.emit_state()
            return

        if op == "refresh":
            threading.Thread(target=self.sync_now, daemon=True).start()
            return

        if op == "set_api_key":
            threading.Thread(
                target=self._handle_set_api_key,
                args=(str(cmd.get("apiKey") or ""),),
                daemon=True,
            ).start()
            return

        if op == "oauth_login":
            cid = str(cmd.get("clientId") or self.config.get("oauthClientId") or "")
            try:
                port = int(cmd.get("port") or self.config.get("oauthPort") or DEFAULT_OAUTH_PORT)
            except (TypeError, ValueError):
                port = DEFAULT_OAUTH_PORT
            threading.Thread(
                target=self._handle_oauth_login,
                args=(cid, port),
                daemon=True,
            ).start()
            return

        if op == "oauth_cancel":
            self.oauth.cancel()
            with self._state_lock:
                self._state["oauthPending"] = False
                self._state["oauthUrl"] = ""
            self.emit_state()
            return

        if op == "logout":
            threading.Thread(target=self._handle_logout, daemon=True).start()
            return

        if op == "update_status":
            threading.Thread(
                target=self._handle_update_status,
                args=(str(cmd.get("issueId") or ""), str(cmd.get("stateId") or "")),
                daemon=True,
            ).start()
            return

        if op == "quit":
            self._stop_event.set()
            self._wake_event.set()
            self.oauth.cancel()

    def _poll_loop(self) -> None:
        while not self._stop_event.is_set():
            with self._state_lock:
                interval = max(30, int(self.config.get("refreshInterval") or 120))
            self._wake_event.wait(timeout=interval)
            self._wake_event.clear()
            if self._stop_event.is_set():
                break
            creds, _ = self.store.load()
            if creds:
                last_synced = int(self._state.get("lastSynced") or 0)
                if time.time() - last_synced >= interval - 1:
                    self.sync_now()

    def run(self, stdin_stream: Any = None) -> int:
        stream = stdin_stream if stdin_stream is not None else sys.stdin
        self.emit_state()
        creds, _ = self.store.load()
        if creds:
            threading.Thread(target=self.sync_now, daemon=True).start()

        poller = threading.Thread(target=self._poll_loop, daemon=True)
        poller.start()

        try:
            for raw_line in stream:
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    cmd = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(cmd, dict):
                    self.handle_command(cmd)
                if self._stop_event.is_set():
                    break
        finally:
            self._stop_event.set()
            self._wake_event.set()
            self.oauth.cancel()
        return 0


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="DMS Linear Tickets backend helper")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--check", action="store_true", help="Verify runtime requirements")
    group.add_argument("--daemon", action="store_true", help="Run JSON-lines daemon over stdin/stdout")
    group.add_argument("--status", action="store_true", help="Print current Linear tickets summary as JSON")
    group.add_argument("--set-api-key", metavar="KEY", help="Verify and store a Linear Personal API Key")
    group.add_argument("--oauth-login", metavar="CLIENT_ID", help="Run OAuth 2.0 PKCE browser login")
    group.add_argument("--logout", action="store_true", help="Revoke OAuth token (if any) and clear stored credentials")
    parser.add_argument("--port", type=int, default=DEFAULT_OAUTH_PORT, help="Localhost port for OAuth callback")
    parser.add_argument("--include-completed", action="store_true", help="Include completed tickets in --status")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    if args.check:
        if sys.version_info < (3, 9):
            sys.stderr.write("Python 3.9+ is required\n")
            return 1
        return 0

    store = CredentialStore()
    client = LinearClient(store)

    if args.daemon:
        return LinearDaemon(store=store, client=client).run()

    if args.set_api_key:
        candidate = {"authType": "api_key", "token": args.set_api_key.strip()}
        try:
            profile = client.verify_credentials(candidate)
            backend = store.save(candidate)
            print(json.dumps({"ok": True, "backend": backend, **profile}, indent=2))
            return 0
        except LinearApiError as exc:
            sys.stderr.write(f"Error: {exc}\n")
            return 1

    if args.oauth_login:
        oauth = OAuthFlowManager()
        try:
            creds = oauth.run_flow(client=client, client_id=args.oauth_login.strip(), port=args.port)
            profile = client.verify_credentials(creds)
            backend = store.save(creds)
            print(json.dumps({"ok": True, "backend": backend, **profile}, indent=2))
            return 0
        except LinearApiError as exc:
            sys.stderr.write(f"Error: {exc}\n")
            return 1

    if args.logout:
        creds, _ = store.load()
        if creds:
            client.revoke_oauth_token(creds)
        store.clear()
        print(json.dumps({"ok": True, "signedOut": True}))
        return 0

    if args.status:
        try:
            snap = client.fetch_snapshot(include_completed=args.include_completed)
            print(json.dumps(snap, indent=2))
            return 0
        except LinearApiError as exc:
            sys.stderr.write(f"Error: {exc}\n")
            return 1

    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
