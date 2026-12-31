import QtQuick
import Quickshell
import qs.Common
import qs.Services
import qs.DCommon.Widgets
import qs.Modules.Plugins

PluginSettings {
    id: root
    pluginId: "linear"

    readonly property var linearState: PluginService.globalVars["linear"]?.state ?? null
    readonly property bool authenticated: linearState?.authenticated ?? false
    readonly property string authType: linearState?.authType ?? ""
    readonly property string storageBackend: linearState?.storageBackend ?? "none"
    readonly property bool loading: linearState?.loading ?? false
    readonly property bool oauthPending: linearState?.oauthPending ?? false
    readonly property var viewer: linearState?.viewer ?? null
    readonly property var organization: linearState?.organization ?? null

    property int _cmdSeq: 0

    function sendCmd(payload) {
        _cmdSeq += 1;
        PluginService.setGlobalVar("linear", "cmd", Object.assign({ "seq": "settings:" + _cmdSeq }, payload));
    }

    function copyText(value, label) {
        if (!value)
            return;
        Quickshell.execDetached(["dms", "cl", "copy", "--", value]);
        ToastService.showInfo("Copied " + label);
    }

    StyledText {
        width: parent.width
        text: "Linear Tickets"
        font.pixelSize: Theme.fontSizeLarge
        font.weight: Font.Medium
        color: Theme.surfaceText
    }

    StyledText {
        width: parent.width
        text: "Sign in to Linear using a Personal API Key or OAuth 2.0 PKCE. Show assigned ticket counts by status in DankBar and triage tickets from the popout."
        font.pixelSize: Theme.fontSizeSmall
        color: Theme.surfaceVariantText
        wrapMode: Text.WordWrap
    }

    // =========================================================================
    // Account & Authentication Card (Credentials stored outside plugin_settings.json)
    // =========================================================================
    Rectangle {
        width: parent.width
        implicitHeight: authCol.implicitHeight + Theme.spacingL * 2
        radius: Theme.cornerRadius
        color: Theme.surfaceContainerHigh

        Column {
            id: authCol
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.top: parent.top
            anchors.margins: Theme.spacingL
            spacing: Theme.spacingM

            Row {
                width: parent.width
                spacing: Theme.spacingS

                DIcon {
                    name: root.authenticated ? "verified_user" : "key"
                    size: Theme.iconSizeMedium
                    color: root.authenticated ? Theme.primary : Theme.surfaceVariantText
                    anchors.verticalCenter: parent.verticalCenter
                }

                Column {
                    width: parent.width - Theme.iconSizeMedium - Theme.spacingS
                    spacing: Theme.spacingXXS

                    StyledText {
                        text: root.authenticated
                            ? ("Connected as " + (root.viewer?.displayName || root.viewer?.email || "Linear User"))
                            : "Not signed in to Linear"
                        font.pixelSize: Theme.fontSizeMedium
                        font.weight: Font.Medium
                        color: Theme.surfaceText
                    }

                    StyledText {
                        width: parent.width
                        wrapMode: Text.WordWrap
                        font.pixelSize: Theme.fontSizeSmall
                        color: Theme.surfaceVariantText
                        text: {
                            if (!root.authenticated)
                                return "Credentials are stored securely in your system keyring (secret-tool) or a 0600 local file — never in plugin_settings.json.";
                            const ws = root.organization?.name ? ("Workspace: " + root.organization.name + " · ") : "";
                            const method = root.authType === "oauth" ? "OAuth 2.0" : "Personal API Key";
                            const storeLabel = root.storageBackend === "keyring" ? "System Keyring" : "Protected file (0600)";
                            return ws + method + " · Stored in " + storeLabel;
                        }
                    }
                }
            }

            // Personal API Key input
            Column {
                width: parent.width
                spacing: Theme.spacingXS

                StyledText {
                    text: "Option 1: Personal API Key"
                    font.pixelSize: Theme.fontSizeSmall
                    font.weight: Font.Medium
                    color: Theme.surfaceText
                }

                DTextField {
                    id: settingsApiKeyField
                    width: parent.width
                    outlined: true
                    echoMode: TextInput.Password
                    showPasswordToggle: true
                    showClearButton: true
                    leftIconName: "key"
                    placeholderText: root.authenticated && root.authType === "api_key"
                        ? "Paste a new lin_api_... key to replace existing key"
                        : "lin_api_..."
                    onAccepted: {
                        if (text.trim().length > 0) {
                            root.sendCmd({ "op": "set_api_key", "apiKey": text.trim() });
                            text = "";
                        }
                    }
                }

                Flow {
                    width: parent.width
                    spacing: Theme.spacingS

                    DButton {
                        text: "Save API Key"
                        iconName: "check"
                        busy: root.loading
                        enabled: settingsApiKeyField.text.trim().length > 0 && !root.loading
                        onClicked: {
                            root.sendCmd({ "op": "set_api_key", "apiKey": settingsApiKeyField.text.trim() });
                            settingsApiKeyField.text = "";
                        }
                    }

                    DButton {
                        variant: "tonal"
                        iconName: "open_in_new"
                        text: "Create API Key in Linear"
                        onClicked: Qt.openUrlExternally("https://linear.app/settings/account/security")
                    }
                }
            }

            // Connection actions
            Flow {
                visible: root.authenticated
                width: parent.width
                spacing: Theme.spacingS

                DButton {
                    variant: "tonal"
                    iconName: "sync"
                    text: "Refresh Now"
                    onClicked: root.sendCmd({ "op": "refresh" })
                }

                DButton {
                    variant: "outlined"
                    danger: true
                    iconName: "logout"
                    text: "Sign Out & Clear Credentials"
                    onClicked: root.sendCmd({ "op": "logout" })
                }
            }
        }
    }

    // =========================================================================
    // Option 2: OAuth 2.0 PKCE Browser Login (top-level StringSettings so
    // PluginSettings.reloadChildValues() reloads them automatically)
    // =========================================================================
    StyledText {
        width: parent.width
        text: "Option 2: OAuth 2.0 Browser Login (PKCE)"
        font.pixelSize: Theme.fontSizeMedium
        font.weight: Font.Medium
        color: Theme.surfaceText
    }

    StringSetting {
        settingKey: "oauthClientId"
        label: "OAuth Client ID"
        description: "Public Client ID from Linear Settings → API → OAuth applications (no client secret needed)."
        placeholder: "Enter Linear OAuth Client ID"
        defaultValue: ""
    }

    StringSetting {
        settingKey: "oauthPort"
        label: "OAuth Callback Port"
        description: "Register http://127.0.0.1:<port>/callback as the Redirect URI in your Linear OAuth app."
        placeholder: "18923"
        defaultValue: "18923"
    }

    Flow {
        width: parent.width
        spacing: Theme.spacingS

        DButton {
            visible: !root.oauthPending
            iconName: "login"
            text: "Sign in with Linear"
            onClicked: {
                const cid = String(root.loadValue("oauthClientId", "")).trim();
                const port = Number(root.loadValue("oauthPort", 18923)) || 18923;
                if (!cid) {
                    ToastService.showWarning("Enter your Linear OAuth Client ID first.");
                    return;
                }
                root.sendCmd({ "op": "oauth_login", "clientId": cid, "port": port });
            }
        }

        DButton {
            visible: root.oauthPending
            variant: "outlined"
            danger: true
            iconName: "close"
            text: "Cancel OAuth Login"
            onClicked: root.sendCmd({ "op": "oauth_cancel" })
        }

        DButton {
            variant: "tonal"
            iconName: "content_copy"
            text: "Copy Callback URL"
            onClicked: {
                const port = Number(root.loadValue("oauthPort", 18923)) || 18923;
                root.copyText("http://127.0.0.1:" + port + "/callback", "callback URL");
            }
        }

        DButton {
            variant: "tonal"
            iconName: "open_in_new"
            text: "Create OAuth App"
            onClicked: Qt.openUrlExternally("https://linear.app/settings/api/applications/new")
        }
    }

    // =========================================================================
    // Top Bar Display Settings
    // =========================================================================
    StyledText {
        width: parent.width
        text: "Top Bar Display"
        font.pixelSize: Theme.fontSizeMedium
        font.weight: Font.Medium
        color: Theme.surfaceText
    }

    SelectionSetting {
        settingKey: "barMode"
        label: "Bar Badge Mode"
        description: "Choose how ticket counts appear inside DankBar."
        options: [
            { "label": "Per-status badges (by workflow category)", "value": "categories" },
            { "label": "Per-status badges (exact Linear state names)", "value": "states" },
            { "label": "Single total count", "value": "total" },
            { "label": "Icon only", "value": "icon" }
        ]
        defaultValue: "categories"
    }

    ToggleSetting {
        settingKey: "barShowStarted"
        label: "Show In Progress count in bar"
        description: "Counts tickets in Linear 'started' states (e.g. In Progress, In Review)."
        defaultValue: true
    }

    ToggleSetting {
        settingKey: "barShowUnstarted"
        label: "Show Pending / Todo count in bar"
        description: "Counts tickets in Linear 'unstarted' states (e.g. Todo, Pending)."
        defaultValue: true
    }

    ToggleSetting {
        settingKey: "barShowTriage"
        label: "Show Triage count in bar"
        description: "Counts tickets awaiting triage."
        defaultValue: true
    }

    ToggleSetting {
        settingKey: "barShowBacklog"
        label: "Show Backlog count in bar"
        description: "Include Backlog count badge in the top bar."
        defaultValue: false
    }

    ToggleSetting {
        settingKey: "barShowCompleted"
        label: "Show Done count in bar"
        description: "Include completed ticket count in the bar (requires 'Include Done tickets' below)."
        defaultValue: false
    }

    StringSetting {
        settingKey: "barCustomStates"
        label: "Exact status filter (optional)"
        description: "Used when Bar Badge Mode is 'exact Linear state names'. Comma-separated state names (e.g. In Progress, Pending, In Review). Leave blank for all open states."
        placeholder: "In Progress, Pending, Todo"
        defaultValue: ""
    }

    ToggleSetting {
        settingKey: "barHideZeroBadges"
        label: "Hide zero-count status badges"
        description: "Omit status badges whose count is 0 to keep the top bar compact."
        defaultValue: true
    }

    ToggleSetting {
        settingKey: "hideWhenZero"
        label: "Hide widget when no active tickets"
        description: "Collapse the bar pill completely when you have zero active tickets."
        defaultValue: false
    }

    // =========================================================================
    // Tickets & Sync Settings
    // =========================================================================
    StyledText {
        width: parent.width
        text: "Tickets & Sync"
        font.pixelSize: Theme.fontSizeMedium
        font.weight: Font.Medium
        color: Theme.surfaceText
    }

    SliderSetting {
        settingKey: "refreshInterval"
        label: "Refresh Interval"
        description: "How often to poll Linear for assigned ticket updates."
        defaultValue: 120
        minimum: 30
        maximum: 600
        unit: "s"
    }

    SelectionSetting {
        settingKey: "sortMode"
        label: "Ticket Sort Order"
        description: "Order of assigned tickets inside the popout."
        options: [
            { "label": "Priority (Urgent → Low)", "value": "priority" },
            { "label": "Workflow Status & Priority", "value": "status" },
            { "label": "Recently Updated", "value": "updated" },
            { "label": "Due Date", "value": "due" }
        ]
        defaultValue: "priority"
    }

    ToggleSetting {
        settingKey: "includeBacklog"
        label: "Include Backlog tickets"
        description: "Fetch and display tickets in Backlog status."
        defaultValue: true
    }

    ToggleSetting {
        settingKey: "includeCompleted"
        label: "Include Done tickets"
        description: "Fetch and display tickets in Completed / Done status."
        defaultValue: false
    }

    ToggleSetting {
        settingKey: "includeCanceled"
        label: "Include Canceled tickets"
        description: "Fetch and display tickets in Canceled status."
        defaultValue: false
    }

    ToggleSetting {
        settingKey: "notifyOnNewAssigned"
        label: "Desktop notifications for new assignments"
        description: "Send a desktop notification when a new Linear ticket is assigned to you."
        defaultValue: true
    }
}
