# Linear Tickets for DMS

A [Dux Modular Shell (DMS)](https://duxlabs.dev/) composite plugin (`daemon` + `dankbar-widget` + `ipc`) that signs in to [Linear](https://linear.app/), displays live assigned ticket counts by status in DankBar, and provides an interactive popout to filter, open, and transition tickets.

![Linear Tickets in DankBar](screenshot.png)

## Features

- **Dual Authentication** (stored in your system keyring via `secret-tool`, with a `0600` fallback file at `~/.local/share/dms-linear/credentials.json` — never stored in `plugin_settings.json`):
  - **Personal API Key** — fastest setup; paste a key from Linear *Settings → Account → Security & Access*.
  - **OAuth 2.0 PKCE Browser Login** — browser sign-in via a local loopback callback (`http://127.0.0.1:18923/callback`) with automatic refresh token rotation and revocation on logout.
- **Top Bar Status Count Badges**:
  - Configurable per-status colored badges in DankBar: **In Progress** (`started`), **Pending / Todo** (`unstarted`), **Triage** (`triage`), **Backlog** (`backlog`), and optional **Done** (`completed`).
  - Also supports exact Linear workflow state names, single total count, or icon-only mode.
  - Works in both horizontal and vertical bars.
- **Interactive Popout**:
  - Status summary filter chips showing counts for every Linear status with Linear's workflow state colors.
  - Instant search by ticket identifier, title, team, project, or label.
  - Inline workflow status switcher to transition a ticket's status directly from the bar.
  - One-click actions: open ticket in Linear, copy ticket ID (`ENG-123`), copy Linear git branch name.
  - Desktop notifications via `dms notify` when new tickets are assigned to you.
- **Mouse & IPC Controls**:
  - **Left click**: open/close popout
  - **Right click**: sync now
  - **Middle click**: open Linear workspace in browser
  - **IPC**: `dms ipc call linear open`, `dms ipc call linear refresh`, `dms ipc call linear status`

## Requirements

- **DMS** `>= 2.0.0` (uses built-in `dms cl copy` for clipboard and `dms notify` for notifications)
- **Python 3.9+** (standard library only, no pip packages required)
- **`secret-tool`** (`libsecret`) for system keyring storage (falls back to a `0600` file at `~/.local/share/dms-linear/credentials.json` if no Secret Service keyring is available).

## Installation

### From DMS Plugin Registry

```sh
dms plugins install linear
```

Or install from **DMS Settings → Plugins**, enable **Linear Tickets**, and add **Linear Tickets** under **Settings → Bar → Widgets**.

### Manual Installation

```sh
git clone https://github.com/wzygadlo/dms-linear.git ~/.config/dms/plugins/linear
```

Then enable **Linear Tickets** in **DMS Settings → Plugins** and add **Linear Tickets** to your bar under **Settings → Bar → Widgets**.

## Signing In

You can sign in directly from the **top bar popout** or in **DMS Settings → Plugins → Linear Tickets**:

1. **Personal API Key**:
   - Open [linear.app/settings/account/security](https://linear.app/settings/account/security) → *Personal API keys* → **New API key** (grant Read + Write / Create and update issues to allow status changes).
   - Paste the `lin_api_...` key and click **Sign In**.
2. **OAuth 2.0 (PKCE Browser Login)**:
   - Open [linear.app/settings/api/applications/new](https://linear.app/settings/api/applications/new) and create an OAuth application with Redirect URI `http://127.0.0.1:18923/callback`.
   - Enter the **Client ID** in the plugin and click **Sign in with Linear**.

CLI helper commands are also available:

```sh
python3 ~/.config/dms/plugins/linear/linear_helper.py --set-api-key 'lin_api_...'
python3 ~/.config/dms/plugins/linear/linear_helper.py --oauth-login <CLIENT_ID>
python3 ~/.config/dms/plugins/linear/linear_helper.py --status
python3 ~/.config/dms/plugins/linear/linear_helper.py --logout
```

## Optional Compositor Keybind

Bind a key in your compositor (Hyprland, Niri, Sway, etc.) to open the popout:

```sh
dms ipc call linear open
```

## Tests

```sh
python3 -m unittest discover -s tests -v
```
