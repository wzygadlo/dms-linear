import QtQuick
import Quickshell
import Quickshell.Wayland
import qs.Common
import qs.Services
import qs.DCommon.Widgets
import qs.Modules.Plugins

// DankBar widget and interactive popout for Linear Tickets.
// Left click opens the popout, right click refreshes, middle click opens Linear.
PluginComponent {
    id: root

    readonly property string linearPluginId: pluginId || "linear"
    readonly property int barLabelSize: Theme.barTextSize(
        barThickness,
        barConfig ? barConfig.fontScale : undefined,
        barConfig ? barConfig.maximizeWidgetText : undefined
    )

    // Reactive state published by LinearDaemon.qml.
    readonly property var linearState: PluginService.globalVars[linearPluginId]?.state ?? null
    readonly property bool authenticated: linearState?.authenticated ?? false
    readonly property string authType: linearState?.authType ?? ""
    readonly property string storageBackend: linearState?.storageBackend ?? "none"
    readonly property bool loading: linearState?.loading ?? false
    readonly property bool oauthPending: linearState?.oauthPending ?? false
    readonly property string errorText: linearState?.error ?? ""
    readonly property int lastSynced: linearState?.lastSynced ?? 0
    readonly property var viewer: linearState?.viewer ?? null
    readonly property var organization: linearState?.organization ?? null
    readonly property var issues: linearState?.issues ?? []
    readonly property var teamStates: linearState?.teamStates ?? ({})
    readonly property var statusCounts: linearState?.statusCounts ?? []
    readonly property var categoryCounts: linearState?.categoryCounts ?? ({})
    readonly property var categoryColors: linearState?.categoryColors ?? ({})
    readonly property int totalCount: linearState?.totalCount ?? 0
    readonly property int openCount: linearState?.openCount ?? 0
    readonly property int activeCount: linearState?.activeCount ?? 0

    // Settings from plugin_settings.json (non-secret display & sync preferences).
    readonly property string barMode: String(pluginData.barMode ?? "categories")
    readonly property bool barShowStarted: pluginData.barShowStarted !== false
    readonly property bool barShowUnstarted: pluginData.barShowUnstarted !== false
    readonly property bool barShowTriage: pluginData.barShowTriage !== false
    readonly property bool barShowBacklog: pluginData.barShowBacklog === true
    readonly property bool barShowCompleted: pluginData.barShowCompleted === true
    readonly property string barCustomStates: String(pluginData.barCustomStates ?? "")
    readonly property bool barHideZeroBadges: pluginData.barHideZeroBadges !== false
    readonly property bool hideWhenZero: pluginData.hideWhenZero === true
    readonly property string savedOauthClientId: String(pluginData.oauthClientId ?? "")
    readonly property int savedOauthPort: Number(pluginData.oauthPort ?? 18923)

    // Local popout UI state.
    property int _cmdSeq: 0
    property string selectedStatusFilter: ""
    property string searchQuery: ""
    property string expandedStatusIssueId: ""
    property string loginTab: "api_key"
    property int nowTick: Math.floor(Date.now() / 1000)

    readonly property bool shouldHidePill: hideWhenZero && authenticated && errorText === "" && activeCount === 0 && !barShowBacklog && !barShowCompleted

    pillRightClickAction: function () {
        root.sendCmd({ "op": "refresh" });
    }
    pillMiddleClickAction: function () {
        root.openLinearHome();
    }

    function sendCmd(payload) {
        _cmdSeq += 1;
        const msg = Object.assign({ "seq": (widgetInstanceId || "w") + ":" + _cmdSeq }, payload);
        PluginService.setGlobalVar(linearPluginId, "cmd", msg);
    }

    function openLinearHome() {
        const key = organization?.urlKey || "";
        const url = key ? ("https://linear.app/" + key) : "https://linear.app";
        Qt.openUrlExternally(url);
    }

    function copyToClipboard(text, label) {
        if (!text)
            return;
        Quickshell.execDetached(["dms", "cl", "copy", "--", text]);
        ToastService.showInfo("Copied " + (label || "to clipboard"));
    }

    function updateVisibility() {
        setVisibilityOverride(!shouldHidePill);
    }

    onShouldHidePillChanged: updateVisibility()
    onInteractionActiveChanged: {
        if (interactionActive)
            nowTick = Math.floor(Date.now() / 1000);
    }
    Component.onCompleted: updateVisibility()

    Timer {
        interval: 30000
        running: root.interactionActive && root.authenticated && root.lastSynced > 0
        repeat: true
        onTriggered: root.nowTick = Math.floor(Date.now() / 1000)
    }

    Connections {
        target: PluginService
        function onGlobalVarChanged(changedPluginId, varName) {
            if (changedPluginId !== root.linearPluginId || varName !== "openRequest")
                return;
            const screens = ToplevelManager.activeToplevel?.screens ?? [];
            if (screens.length > 0 && root.parentScreen && !screens.includes(root.parentScreen))
                return;
            root.triggerPopout();
        }
    }

    readonly property var barBadges: {
        if (!authenticated)
            return [];
        if (barMode === "icon" || barMode === "total")
            return [];

        if (barMode === "states") {
            const customRaw = barCustomStates.trim();
            const wanted = customRaw.length > 0
                ? customRaw.split(",").map(s => s.trim().toLowerCase()).filter(Boolean)
                : [];
            const list = [];
            for (let i = 0; i < statusCounts.length; i++) {
                const st = statusCounts[i];
                if (wanted.length > 0) {
                    if (wanted.indexOf(String(st.name || "").toLowerCase()) === -1)
                        continue;
                } else {
                    if (st.type === "completed" || st.type === "canceled")
                        continue;
                }
                if (barHideZeroBadges && (st.count || 0) <= 0)
                    continue;
                list.push({
                    "key": st.name,
                    "label": st.name,
                    "count": st.count || 0,
                    "color": st.color || Theme.primary
                });
            }
            return list;
        }

        // Default: workflow categories (In Progress, Pending/Todo, Triage, optional Backlog/Done).
        const defs = [
            { "key": "started", "label": "In Progress", "enabled": barShowStarted, "fallback": Theme.warning },
            { "key": "unstarted", "label": "Pending / Todo", "enabled": barShowUnstarted, "fallback": Theme.primary },
            { "key": "triage", "label": "Triage", "enabled": barShowTriage, "fallback": Theme.secondary },
            { "key": "backlog", "label": "Backlog", "enabled": barShowBacklog, "fallback": Theme.surfaceVariantText },
            { "key": "completed", "label": "Done", "enabled": barShowCompleted, "fallback": Theme.success }
        ];
        const out = [];
        for (let i = 0; i < defs.length; i++) {
            const d = defs[i];
            if (!d.enabled)
                continue;
            const c = Number(categoryCounts[d.key] || 0);
            if (barHideZeroBadges && c <= 0)
                continue;
            out.push({
                "key": d.key,
                "label": d.label,
                "count": c,
                "color": categoryColors[d.key] || d.fallback
            });
        }
        return out;
    }

    readonly property int barTotalCount: {
        let sum = 0;
        if (barShowStarted) sum += Number(categoryCounts.started || 0);
        if (barShowUnstarted) sum += Number(categoryCounts.unstarted || 0);
        if (barShowTriage) sum += Number(categoryCounts.triage || 0);
        if (barShowBacklog) sum += Number(categoryCounts.backlog || 0);
        if (barShowCompleted) sum += Number(categoryCounts.completed || 0);
        return sum;
    }

    readonly property var filteredIssues: {
        const q = searchQuery.trim().toLowerCase();
        const stFilter = selectedStatusFilter;
        const result = [];
        for (let i = 0; i < issues.length; i++) {
            const item = issues[i];
            if (stFilter !== "" && (item.state?.name || "") !== stFilter)
                continue;
            if (q !== "") {
                const hay = [
                    item.identifier || "",
                    item.title || "",
                    item.state?.name || "",
                    item.team?.key || "",
                    item.team?.name || "",
                    item.project?.name || "",
                    (item.labels || []).map(l => l.name).join(" ")
                ].join(" ").toLowerCase();
                if (hay.indexOf(q) === -1)
                    continue;
            }
            result.push(item);
        }
        return result;
    }

    function priorityColor(priority) {
        switch (Number(priority || 0)) {
        case 1: return Theme.error;
        case 2: return Theme.warning;
        case 3: return Theme.primary;
        case 4: return Theme.surfaceVariantText;
        default: return Qt.alpha(Theme.surfaceVariantText, 0.4);
        }
    }

    function priorityIcon(priority) {
        switch (Number(priority || 0)) {
        case 1: return "priority_high";
        case 2: return "signal_cellular_alt";
        case 3: return "signal_cellular_alt_2_bar";
        case 4: return "signal_cellular_alt_1_bar";
        default: return "remove";
        }
    }

    function relativeTime(isoStr) {
        if (!isoStr)
            return "";
        const ts = Date.parse(isoStr);
        if (isNaN(ts))
            return "";
        const diffSec = Math.max(0, Math.floor((Date.now() - ts) / 1000));
        if (diffSec < 60)
            return "now";
        if (diffSec < 3600)
            return Math.floor(diffSec / 60) + "m";
        if (diffSec < 86400)
            return Math.floor(diffSec / 3600) + "h";
        const days = Math.floor(diffSec / 86400);
        if (days < 30)
            return days + "d";
        return Math.floor(days / 30) + "mo";
    }

    function syncedAgoText() {
        if (loading)
            return "Syncing…";
        if (!lastSynced)
            return "Not synced";
        const diff = Math.max(0, nowTick - lastSynced);
        if (diff < 60)
            return "just now";
        if (diff < 3600)
            return Math.floor(diff / 60) + "m ago";
        return Math.floor(diff / 3600) + "h ago";
    }

    function isOverdue(dueDateStr) {
        if (!dueDateStr)
            return false;
        const today = new Date().toISOString().slice(0, 10);
        return dueDateStr < today;
    }

    function formatCount(n) {
        const val = Number(n || 0);
        return val > 99 ? "99+" : String(val);
    }

    // -------------------------------------------------------------------------
    // Horizontal DankBar Pill
    // -------------------------------------------------------------------------
    horizontalBarPill: Component {
        Item {
            implicitWidth: hRow.implicitWidth
            implicitHeight: hRow.implicitHeight

            Row {
                id: hRow
                spacing: Theme.spacingXS
                anchors.verticalCenter: parent.verticalCenter

                DIcon {
                    id: barIcon
                    name: root.loading ? "sync" : (root.errorText !== "" ? "warning" : "checklist")
                    size: root.iconSize
                    anchors.verticalCenter: parent.verticalCenter
                    opacity: root.authenticated || root.errorText !== "" ? 1.0 : 0.65
                    color: {
                        if (root.errorText !== "")
                            return Theme.error;
                        if (!root.authenticated)
                            return Theme.widgetIconColor;
                        return root.activeCount > 0 ? (Theme.widgetActiveIconColor ?? Theme.primary) : Theme.widgetIconColor;
                    }

                    RotationAnimator on rotation {
                        from: 0
                        to: 360
                        duration: Theme.extraLongDuration
                        loops: Animation.Infinite
                        running: root.loading && root.surfaceLive && !Theme.motionOff
                        onRunningChanged: {
                            if (!running)
                                barIcon.rotation = 0;
                        }
                    }
                }

                // Unauthenticated subtle hint.
                StyledText {
                    visible: !root.authenticated && root.barMode !== "icon"
                    text: "Linear"
                    font.pixelSize: root.barLabelSize
                    color: Theme.widgetTextColor
                    opacity: 0.7
                    anchors.verticalCenter: parent.verticalCenter
                }

                // Per-status colored dot + count badges.
                Repeater {
                    model: root.barBadges

                    Row {
                        id: barBadgeItem
                        required property var modelData
                        spacing: Theme.spacingXXS
                        anchors.verticalCenter: parent.verticalCenter

                        Rectangle {
                            width: Theme.spacingS
                            height: Theme.spacingS
                            radius: Theme.fullRadius(width, height)
                            color: barBadgeItem.modelData.color
                            anchors.verticalCenter: parent.verticalCenter
                        }

                        NumericText {
                            text: root.formatCount(barBadgeItem.modelData.count)
                            font.pixelSize: root.barLabelSize
                            font.weight: Font.DemiBold
                            color: Theme.widgetTextColor
                            anchors.verticalCenter: parent.verticalCenter
                        }
                    }
                }

                // Fallback count when in "total" mode or when all per-status badges are 0.
                NumericText {
                    visible: root.authenticated && root.barMode !== "icon" && (root.barMode === "total" || root.barBadges.length === 0)
                    text: root.formatCount(root.barMode === "total" ? root.barTotalCount : 0)
                    font.pixelSize: root.barLabelSize
                    font.weight: root.barTotalCount > 0 ? Font.Bold : Font.Normal
                    color: root.barTotalCount > 0 ? (Theme.widgetActiveTextColor ?? Theme.primary) : Theme.widgetTextColor
                    opacity: root.barTotalCount > 0 ? 1.0 : 0.65
                    anchors.verticalCenter: parent.verticalCenter
                }
            }
        }
    }

    // -------------------------------------------------------------------------
    // Vertical DankBar Pill
    // -------------------------------------------------------------------------
    verticalBarPill: Component {
        Item {
            implicitWidth: vCol.implicitWidth
            implicitHeight: vCol.implicitHeight

            Column {
                id: vCol
                spacing: Theme.spacingXXS
                anchors.horizontalCenter: parent.horizontalCenter

                DIcon {
                    id: vIcon
                    name: root.loading ? "sync" : (root.errorText !== "" ? "warning" : "checklist")
                    size: root.iconSize
                    anchors.horizontalCenter: parent.horizontalCenter
                    opacity: root.authenticated || root.errorText !== "" ? 1.0 : 0.65
                    color: {
                        if (root.errorText !== "")
                            return Theme.error;
                        if (!root.authenticated)
                            return Theme.widgetIconColor;
                        return root.activeCount > 0 ? (Theme.widgetActiveIconColor ?? Theme.primary) : Theme.widgetIconColor;
                    }

                    RotationAnimator on rotation {
                        from: 0
                        to: 360
                        duration: Theme.extraLongDuration
                        loops: Animation.Infinite
                        running: root.loading && root.surfaceLive && !Theme.motionOff
                        onRunningChanged: {
                            if (!running)
                                vIcon.rotation = 0;
                        }
                    }
                }

                NumericText {
                    visible: root.authenticated && root.barMode !== "icon"
                    text: root.formatCount(root.barTotalCount)
                    font.pixelSize: root.barLabelSize
                    font.weight: root.barTotalCount > 0 ? Font.Bold : Font.Normal
                    color: root.barTotalCount > 0 ? (Theme.widgetActiveTextColor ?? Theme.primary) : Theme.widgetTextColor
                    opacity: root.barTotalCount > 0 ? 1.0 : 0.65
                    horizontalAlignment: Text.AlignHCenter
                    anchors.horizontalCenter: parent.horizontalCenter
                }
            }
        }
    }

    // -------------------------------------------------------------------------
    // Interactive Popout Panel
    // -------------------------------------------------------------------------
    popoutWidth: Theme.listItemHeight * 9.5
    popoutContent: Component {
        PopoutComponent {
            id: popout

            Column {
                id: popoutCol
                width: parent.width
                spacing: Theme.spacingS

                // Header bar
                Item {
                    id: headerBar
                    width: parent.width
                    height: Math.max(Theme.minimumTouchTargetSize, titleCol.implicitHeight + Theme.spacingXS, headerActions.implicitHeight)

                    Row {
                        anchors.left: parent.left
                        anchors.leftMargin: Theme.spacingXS
                        anchors.verticalCenter: parent.verticalCenter
                        spacing: Theme.spacingS

                        Rectangle {
                            width: Theme.buttonHeightXS
                            height: Theme.buttonHeightXS
                            radius: Theme.cornerRadius
                            color: Qt.alpha(Theme.primary, 0.14)
                            anchors.verticalCenter: parent.verticalCenter

                            DIcon {
                                anchors.centerIn: parent
                                name: "checklist"
                                size: Theme.iconSizeMedium
                                color: Theme.primary
                            }
                        }

                        Column {
                            id: titleCol
                            spacing: Theme.spacingXXS
                            anchors.verticalCenter: parent.verticalCenter

                            StyledText {
                                text: root.organization?.name ? ("Linear · " + root.organization.name) : "Linear Tickets"
                                font.pixelSize: Theme.fontSizeLarge
                                font.weight: Font.Bold
                                color: titleHover.hovered ? Theme.primary : Theme.surfaceText
                            }

                            StyledText {
                                text: {
                                    if (!root.authenticated)
                                        return "Sign in to view your assigned tickets";
                                    const who = root.viewer?.displayName || root.viewer?.email || "Signed in";
                                    return who + " · " + root.openCount + " open · " + root.syncedAgoText();
                                }
                                font.pixelSize: Theme.fontSizeSmall
                                color: Theme.surfaceVariantText
                            }

                            HoverHandler {
                                id: titleHover
                                cursorShape: Qt.PointingHandCursor
                            }

                            TapHandler {
                                onTapped: {
                                    root.openLinearHome();
                                    if (popout.closePopout)
                                        popout.closePopout();
                                }
                            }
                        }
                    }

                    Row {
                        id: headerActions
                        spacing: Theme.spacingXXS
                        anchors.right: parent.right
                        anchors.verticalCenter: parent.verticalCenter

                        DActionButton {
                            visible: root.authenticated
                            iconName: "sync"
                            tooltipText: "Refresh tickets"
                            iconColor: root.loading ? Theme.primary : Theme.surfaceText
                            onClicked: root.sendCmd({ "op": "refresh" })
                        }

                        DActionButton {
                            iconName: "open_in_new"
                            tooltipText: "Open Linear in browser"
                            onClicked: {
                                root.openLinearHome();
                                if (popout.closePopout)
                                    popout.closePopout();
                            }
                        }

                        DActionButton {
                            visible: root.authenticated
                            iconName: "logout"
                            tooltipText: "Sign out"
                            onClicked: {
                                root.selectedStatusFilter = "";
                                root.expandedStatusIssueId = "";
                                root.sendCmd({ "op": "logout" });
                            }
                        }
                    }
                }

                // Error banner (if any)
                Rectangle {
                    visible: root.errorText !== ""
                    width: parent.width
                    implicitHeight: errRow.implicitHeight + Theme.spacingS * 2
                    radius: Theme.cornerRadius
                    color: Qt.alpha(Theme.error, 0.14)
                    border.width: Theme.outlineWidth
                    border.color: Qt.alpha(Theme.error, 0.35)

                    Row {
                        id: errRow
                        anchors.left: parent.left
                        anchors.right: parent.right
                        anchors.verticalCenter: parent.verticalCenter
                        anchors.margins: Theme.spacingS
                        spacing: Theme.spacingS

                        DIcon {
                            name: "error"
                            size: Theme.iconSizeSmall
                            color: Theme.error
                            anchors.verticalCenter: parent.verticalCenter
                        }

                        StyledText {
                            width: Math.max(Theme.listItemHeight * 2, parent.width - Theme.iconSizeSmall - (retryBtn.visible ? retryBtn.implicitWidth + Theme.spacingS : 0) - Theme.spacingS)
                            text: root.errorText
                            font.pixelSize: Theme.fontSizeSmall
                            color: Theme.surfaceText
                            wrapMode: Text.WordWrap
                            anchors.verticalCenter: parent.verticalCenter
                        }

                        DButton {
                            id: retryBtn
                            visible: root.authenticated
                            variant: "text"
                            buttonHeight: Theme.buttonHeightXS
                            text: "Retry"
                            onClicked: root.sendCmd({ "op": "refresh" })
                        }
                    }
                }

                // =============================================================
                // UNAUTHENTICATED: Built-in Sign-In Panel (API Key + OAuth PKCE)
                // =============================================================
                Rectangle {
                    visible: !root.authenticated
                    width: parent.width
                    implicitHeight: loginCol.implicitHeight + Theme.spacingM * 2
                    radius: Theme.cornerRadius
                    color: Theme.surfaceContainerHigh

                    Column {
                        id: loginCol
                        anchors.left: parent.left
                        anchors.right: parent.right
                        anchors.top: parent.top
                        anchors.margins: Theme.spacingM
                        spacing: Theme.spacingM

                        // Auth method switcher
                        Row {
                            spacing: Theme.spacingXS

                            Repeater {
                                model: [
                                    { "key": "api_key", "label": "Personal API Key", "icon": "key" },
                                    { "key": "oauth", "label": "OAuth 2.0 Browser Login", "icon": "login" }
                                ]

                                Rectangle {
                                    id: loginTabBtn
                                    required property var modelData
                                    readonly property bool active: root.loginTab === modelData.key
                                    width: tabRow.implicitWidth + Theme.spacingM * 2
                                    height: Theme.buttonHeightXS
                                    radius: Theme.cornerRadius
                                    color: active ? Qt.alpha(Theme.primary, 0.16) : "transparent"
                                    border.width: Theme.outlineWidth
                                    border.color: active ? Qt.alpha(Theme.primary, 0.45) : Qt.alpha(Theme.outline, 0.25)

                                    Row {
                                        id: tabRow
                                        anchors.centerIn: parent
                                        spacing: Theme.spacingXS

                                        DIcon {
                                            name: loginTabBtn.modelData.icon
                                            size: Theme.iconSizeSmall
                                            color: loginTabBtn.active ? Theme.primary : Theme.surfaceVariantText
                                            anchors.verticalCenter: parent.verticalCenter
                                        }

                                        StyledText {
                                            text: loginTabBtn.modelData.label
                                            font.pixelSize: Theme.fontSizeSmall
                                            font.weight: loginTabBtn.active ? Font.DemiBold : Font.Normal
                                            color: loginTabBtn.active ? Theme.primary : Theme.surfaceVariantText
                                            anchors.verticalCenter: parent.verticalCenter
                                        }
                                    }

                                    TapHandler {
                                        onTapped: root.loginTab = loginTabBtn.modelData.key
                                    }
                                }
                            }
                        }

                        // API Key Login Form
                        Column {
                            visible: root.loginTab === "api_key"
                            width: parent.width
                            spacing: Theme.spacingS

                            StyledText {
                                width: parent.width
                                text: "Create a Personal API Key in Linear (Settings → Account → Security & Access) and paste it below. Stored in your system keyring via secret-tool (or a 0600 file at ~/.local/share/dms-linear/credentials.json if no keyring is available) — never in plugin_settings.json."
                                font.pixelSize: Theme.fontSizeSmall
                                color: Theme.surfaceVariantText
                                wrapMode: Text.WordWrap
                            }

                            DTextField {
                                id: popoutApiKeyField
                                width: parent.width
                                outlined: true
                                echoMode: TextInput.Password
                                showPasswordToggle: true
                                showClearButton: true
                                leftIconName: "key"
                                placeholderText: "lin_api_..."
                                onAccepted: {
                                    if (text.trim().length > 0) {
                                        root.sendCmd({ "op": "set_api_key", "apiKey": text.trim() });
                                        text = "";
                                    }
                                }
                            }

                            Row {
                                spacing: Theme.spacingS

                                DButton {
                                    text: "Sign In"
                                    iconName: "check"
                                    busy: root.loading
                                    enabled: popoutApiKeyField.text.trim().length > 0 && !root.loading
                                    onClicked: {
                                        root.sendCmd({ "op": "set_api_key", "apiKey": popoutApiKeyField.text.trim() });
                                        popoutApiKeyField.text = "";
                                    }
                                }

                                DButton {
                                    variant: "tonal"
                                    iconName: "open_in_new"
                                    text: "Create API Key"
                                    onClicked: Qt.openUrlExternally("https://linear.app/settings/account/security")
                                }
                            }
                        }

                        // OAuth 2.0 PKCE Login Form
                        Column {
                            visible: root.loginTab === "oauth"
                            width: parent.width
                            spacing: Theme.spacingS

                            StyledText {
                                width: parent.width
                                text: "Use a Linear OAuth 2.0 Application with PKCE (no client secret required). Add the callback URL below as a Redirect URI in your Linear OAuth app."
                                font.pixelSize: Theme.fontSizeSmall
                                color: Theme.surfaceVariantText
                                wrapMode: Text.WordWrap
                            }

                            DTextField {
                                id: popoutClientIdField
                                width: parent.width
                                outlined: true
                                showClearButton: true
                                leftIconName: "badge"
                                placeholderText: "Linear OAuth Client ID"
                                Component.onCompleted: text = root.savedOauthClientId
                                Connections {
                                    target: root
                                    function onSavedOauthClientIdChanged() {
                                        if (!popoutClientIdField.inputFocused)
                                            popoutClientIdField.text = root.savedOauthClientId;
                                    }
                                }
                            }

                            // Redirect URI helper box
                            Rectangle {
                                width: parent.width
                                height: Theme.buttonHeightXS
                                radius: Theme.cornerRadiusSmall
                                color: Theme.surfaceContainer
                                border.width: Theme.outlineWidth
                                border.color: Qt.alpha(Theme.outline, 0.25)

                                Row {
                                    anchors.fill: parent
                                    anchors.leftMargin: Theme.spacingS
                                    anchors.rightMargin: Theme.spacingXS
                                    spacing: Theme.spacingXS

                                    StyledText {
                                        width: parent.width - copyUriBtn.width - Theme.spacingXS
                                        text: "Callback: http://127.0.0.1:" + root.savedOauthPort + "/callback"
                                        font.pixelSize: Theme.fontSizeSmall
                                        color: Theme.surfaceVariantText
                                        elide: Text.ElideMiddle
                                        anchors.verticalCenter: parent.verticalCenter
                                    }

                                    DActionButton {
                                        id: copyUriBtn
                                        iconName: "content_copy"
                                        tooltipText: "Copy callback URL"
                                        buttonSize: Theme.buttonHeightXXS
                                        iconSize: Theme.iconSizeSmall
                                        anchors.verticalCenter: parent.verticalCenter
                                        onClicked: root.copyToClipboard("http://127.0.0.1:" + root.savedOauthPort + "/callback", "callback URL")
                                    }
                                }
                            }

                            Row {
                                spacing: Theme.spacingS

                                DButton {
                                    visible: !root.oauthPending
                                    text: "Sign in with Linear"
                                    iconName: "login"
                                    enabled: popoutClientIdField.text.trim().length > 0
                                    onClicked: {
                                        const cid = popoutClientIdField.text.trim();
                                        if (root.pluginService && root.pluginService.savePluginData)
                                            root.pluginService.savePluginData(root.linearPluginId, "oauthClientId", cid);
                                        root.sendCmd({
                                            "op": "oauth_login",
                                            "clientId": cid,
                                            "port": root.savedOauthPort
                                        });
                                    }
                                }

                                DButton {
                                    visible: root.oauthPending
                                    variant: "outlined"
                                    danger: true
                                    iconName: "close"
                                    text: "Cancel Login"
                                    onClicked: root.sendCmd({ "op": "oauth_cancel" })
                                }

                                DButton {
                                    visible: !root.oauthPending
                                    variant: "tonal"
                                    iconName: "open_in_new"
                                    text: "Create OAuth App"
                                    onClicked: Qt.openUrlExternally("https://linear.app/settings/api/applications/new")
                                }
                            }

                            Row {
                                visible: root.oauthPending
                                spacing: Theme.spacingS

                                DSpinner {
                                    size: Theme.iconSizeSmall
                                    running: root.oauthPending
                                    anchors.verticalCenter: parent.verticalCenter
                                }

                                StyledText {
                                    text: "Waiting for browser authorization…"
                                    font.pixelSize: Theme.fontSizeSmall
                                    color: Theme.primary
                                    anchors.verticalCenter: parent.verticalCenter
                                }
                            }
                        }
                    }
                }

                // =============================================================
                // AUTHENTICATED: Status Counts Filter Chips + Search + Ticket List
                // =============================================================
                Column {
                    visible: root.authenticated
                    width: parent.width
                    spacing: Theme.spacingS

                    // Status filter chips with exact ticket counts
                    Flow {
                        width: parent.width
                        spacing: Theme.spacingXS

                        // "All" chip
                        Rectangle {
                            id: allChip
                            readonly property bool active: root.selectedStatusFilter === ""
                            width: allChipRow.implicitWidth + Theme.spacingM
                            height: Theme.buttonHeightXXS
                            radius: Theme.fullRadius(width, height)
                            color: active ? Qt.alpha(Theme.primary, 0.18) : Theme.surfaceContainerHigh
                            border.width: Theme.outlineWidth
                            border.color: active ? Qt.alpha(Theme.primary, 0.55) : Qt.alpha(Theme.outline, 0.2)

                            Row {
                                id: allChipRow
                                anchors.centerIn: parent
                                spacing: Theme.spacingXS

                                StyledText {
                                    text: "All"
                                    font.pixelSize: Theme.fontSizeSmall
                                    font.weight: allChip.active ? Font.DemiBold : Font.Normal
                                    color: allChip.active ? Theme.primary : Theme.surfaceText
                                }

                                StyledText {
                                    text: String(root.totalCount)
                                    font.pixelSize: Theme.fontSizeXSmall
                                    font.weight: Font.Bold
                                    color: allChip.active ? Theme.primary : Theme.surfaceVariantText
                                    anchors.verticalCenter: parent.verticalCenter
                                }
                            }

                            TapHandler {
                                onTapped: root.selectedStatusFilter = ""
                            }
                        }

                        // One chip per Linear workflow status with its real color & count
                        Repeater {
                            model: root.statusCounts

                            Rectangle {
                                id: statusChip
                                required property var modelData
                                readonly property bool active: root.selectedStatusFilter === modelData.name
                                readonly property color stColor: modelData.color || Theme.primary

                                width: chipRow.implicitWidth + Theme.spacingM
                                height: Theme.buttonHeightXXS
                                radius: Theme.fullRadius(width, height)
                                color: active ? Qt.alpha(stColor, 0.22) : Theme.surfaceContainerHigh
                                border.width: Theme.outlineWidth
                                border.color: active ? stColor : Qt.alpha(Theme.outline, 0.2)

                                Row {
                                    id: chipRow
                                    anchors.centerIn: parent
                                    spacing: Theme.spacingXS

                                    Rectangle {
                                        width: Theme.spacingS
                                        height: Theme.spacingS
                                        radius: Theme.fullRadius(width, height)
                                        color: statusChip.stColor
                                        anchors.verticalCenter: parent.verticalCenter
                                    }

                                    StyledText {
                                        text: statusChip.modelData.name
                                        font.pixelSize: Theme.fontSizeSmall
                                        font.weight: statusChip.active ? Font.DemiBold : Font.Normal
                                        color: Theme.surfaceText
                                    }

                                    StyledText {
                                        text: String(statusChip.modelData.count)
                                        font.pixelSize: Theme.fontSizeXSmall
                                        font.weight: Font.Bold
                                        color: statusChip.active ? Theme.surfaceText : Theme.surfaceVariantText
                                        anchors.verticalCenter: parent.verticalCenter
                                    }
                                }

                                TapHandler {
                                    onTapped: {
                                        root.selectedStatusFilter = statusChip.active ? "" : statusChip.modelData.name;
                                    }
                                }
                            }
                        }
                    }

                    // Quick search box
                    DSearchField {
                        id: ticketSearch
                        width: parent.width
                        fieldHeight: Theme.buttonHeightXS + Theme.spacingXXS
                        placeholderText: "Filter tickets by ID, title, team, or label…"
                        Component.onCompleted: text = root.searchQuery
                        onTextChanged: root.searchQuery = text
                    }

                    // Scrollable ticket list
                    Item {
                        width: parent.width
                        readonly property real maxListHeight: Theme.listItemHeight * 8
                        implicitHeight: Math.min(Math.max(ticketColumn.implicitHeight + Theme.spacingXS * 2, Theme.listItemHeight * 2), maxListHeight)

                        DFlickable {
                            anchors.fill: parent
                            contentHeight: ticketColumn.implicitHeight + Theme.spacingXS
                            clip: true

                            Column {
                                id: ticketColumn
                                width: parent.width
                                spacing: Theme.spacingXS

                                // Empty state
                                Column {
                                    visible: root.filteredIssues.length === 0
                                    width: parent.width
                                    topPadding: Theme.spacingL
                                    bottomPadding: Theme.spacingL
                                    spacing: Theme.spacingXS

                                    DIcon {
                                        anchors.horizontalCenter: parent.horizontalCenter
                                        name: root.loading ? "sync" : "task_alt"
                                        size: Theme.iconSizeLarge
                                        color: Theme.surfaceVariantText
                                    }

                                    StyledText {
                                        width: parent.width
                                        horizontalAlignment: Text.AlignHCenter
                                        text: {
                                            if (root.loading)
                                                return "Loading assigned tickets…";
                                            if (root.issues.length === 0)
                                                return "No Linear tickets assigned to you.";
                                            return "No tickets match the current filter.";
                                        }
                                        font.pixelSize: Theme.fontSizeSmall
                                        color: Theme.surfaceVariantText
                                    }

                                    DButton {
                                        visible: !root.loading && root.issues.length > 0 && (root.selectedStatusFilter !== "" || root.searchQuery !== "")
                                        anchors.horizontalCenter: parent.horizontalCenter
                                        variant: "tonal"
                                        buttonHeight: Theme.buttonHeightXS
                                        text: "Show all tickets"
                                        onClicked: {
                                            root.selectedStatusFilter = "";
                                            root.searchQuery = "";
                                            ticketSearch.text = "";
                                        }
                                    }
                                }

                                Repeater {
                                    model: root.filteredIssues

                                    delegate: Rectangle {
                                        id: ticketCard
                                        required property var modelData
                                        readonly property var issue: modelData
                                        readonly property bool statusExpanded: root.expandedStatusIssueId === issue.id
                                        readonly property var availableStates: root.teamStates[issue.team?.id || ""] || []
                                        readonly property color stateColor: issue.state?.color || Theme.primary

                                        width: ticketColumn.width
                                        implicitHeight: cardInner.implicitHeight + Theme.spacingS * 2
                                        radius: Theme.cornerRadius
                                        color: cardHover.hovered
                                            ? Qt.alpha(Theme.primary, 0.08)
                                            : Theme.surfaceContainerHigh
                                        border.width: Theme.outlineWidth
                                        border.color: statusExpanded
                                            ? Qt.alpha(Theme.primary, 0.45)
                                            : Qt.alpha(Theme.outline, 0.14)

                                        Behavior on color {
                                            ColorAnimation { duration: Theme.shortDuration; easing.type: Easing.OutCubic }
                                        }

                                        HoverHandler {
                                            id: cardHover
                                        }

                                        // Leading priority strip
                                        Rectangle {
                                            anchors.left: parent.left
                                            anchors.top: parent.top
                                            anchors.bottom: parent.bottom
                                            anchors.margins: Theme.spacingXXS
                                            width: Theme.spacingXS
                                            radius: Theme.cornerRadiusXXS
                                            color: root.priorityColor(ticketCard.issue.priority)
                                        }

                                        Column {
                                            id: cardInner
                                            anchors.left: parent.left
                                            anchors.right: parent.right
                                            anchors.top: parent.top
                                            anchors.leftMargin: Theme.spacingM
                                            anchors.rightMargin: Theme.spacingS
                                            anchors.topMargin: Theme.spacingS
                                            spacing: Theme.spacingXS

                                            // Row 1: Priority + Identifier + Clickable Status Badge
                                            Item {
                                                width: parent.width
                                                height: Math.max(idRow.implicitHeight, statusPillBtn.height)

                                                Row {
                                                    id: idRow
                                                    anchors.left: parent.left
                                                    anchors.verticalCenter: parent.verticalCenter
                                                    spacing: Theme.spacingXS

                                                    DIcon {
                                                        name: root.priorityIcon(ticketCard.issue.priority)
                                                        size: Theme.iconSizeSmall
                                                        color: root.priorityColor(ticketCard.issue.priority)
                                                        anchors.verticalCenter: parent.verticalCenter
                                                    }

                                                    StyledText {
                                                        text: ticketCard.issue.identifier
                                                        font.pixelSize: Theme.fontSizeSmall
                                                        font.weight: Font.Bold
                                                        color: Theme.primary
                                                        anchors.verticalCenter: parent.verticalCenter
                                                    }

                                                    StyledText {
                                                        visible: (ticketCard.issue.parentIdentifier || "") !== ""
                                                        text: "↳ " + (ticketCard.issue.parentIdentifier || "")
                                                        font.pixelSize: Theme.fontSizeXSmall
                                                        color: Theme.surfaceVariantText
                                                        anchors.verticalCenter: parent.verticalCenter
                                                    }
                                                }

                                                // Clickable status badge (toggles inline workflow state picker)
                                                Rectangle {
                                                    id: statusPillBtn
                                                    anchors.right: parent.right
                                                    anchors.verticalCenter: parent.verticalCenter
                                                    width: statusPillRow.implicitWidth + Theme.spacingS * 2
                                                    height: Theme.iconSizeMedium + Theme.spacingXXS
                                                    radius: Theme.fullRadius(width, height)
                                                    color: statusPillHover.hovered
                                                        ? Qt.alpha(ticketCard.stateColor, 0.28)
                                                        : Qt.alpha(ticketCard.stateColor, 0.16)
                                                    border.width: Theme.outlineWidth
                                                    border.color: Qt.alpha(ticketCard.stateColor, 0.5)

                                                    HoverHandler {
                                                        id: statusPillHover
                                                        cursorShape: ticketCard.availableStates.length > 0 ? Qt.PointingHandCursor : Qt.ArrowCursor
                                                    }

                                                    Row {
                                                        id: statusPillRow
                                                        anchors.centerIn: parent
                                                        spacing: Theme.spacingXS

                                                        Rectangle {
                                                            width: Theme.spacingS - Theme.spacingXXS
                                                            height: Theme.spacingS - Theme.spacingXXS
                                                            radius: Theme.fullRadius(width, height)
                                                            color: ticketCard.stateColor
                                                            anchors.verticalCenter: parent.verticalCenter
                                                        }

                                                        StyledText {
                                                            text: ticketCard.issue.state?.name || "Unknown"
                                                            font.pixelSize: Theme.fontSizeXSmall
                                                            font.weight: Font.Medium
                                                            color: Theme.surfaceText
                                                            anchors.verticalCenter: parent.verticalCenter
                                                        }

                                                        DIcon {
                                                            visible: ticketCard.availableStates.length > 0
                                                            name: ticketCard.statusExpanded ? "expand_less" : "expand_more"
                                                            size: Theme.iconSizeSmall
                                                            color: Theme.surfaceVariantText
                                                            anchors.verticalCenter: parent.verticalCenter
                                                        }
                                                    }

                                                    TapHandler {
                                                        enabled: ticketCard.availableStates.length > 0
                                                        onTapped: {
                                                            root.expandedStatusIssueId = ticketCard.statusExpanded ? "" : ticketCard.issue.id;
                                                        }
                                                    }
                                                }
                                            }

                                            // Row 2: Ticket title (clicking opens ticket in Linear)
                                            Item {
                                                width: parent.width
                                                implicitHeight: titleTxt.implicitHeight

                                                StyledText {
                                                    id: titleTxt
                                                    width: parent.width
                                                    text: ticketCard.issue.title
                                                    font.pixelSize: Theme.fontSizeMedium
                                                    font.weight: Font.Medium
                                                    color: Theme.surfaceText
                                                    wrapMode: Text.WordWrap
                                                    maximumLineCount: 2
                                                    elide: Text.ElideRight
                                                }

                                                HoverHandler {
                                                    cursorShape: Qt.PointingHandCursor
                                                }

                                                TapHandler {
                                                    onTapped: {
                                                        if (ticketCard.issue.url) {
                                                            Qt.openUrlExternally(ticketCard.issue.url);
                                                            if (popout.closePopout)
                                                                popout.closePopout();
                                                        }
                                                    }
                                                }
                                            }

                                            // Row 3: Metadata chips (project, labels, due date, updated) + Quick actions
                                            Item {
                                                width: parent.width
                                                height: Math.max(metaFlow.implicitHeight, quickActions.implicitHeight, Theme.buttonHeightXXS)

                                                Flow {
                                                    id: metaFlow
                                                    anchors.left: parent.left
                                                    anchors.right: quickActions.left
                                                    anchors.rightMargin: Theme.spacingXS
                                                    anchors.verticalCenter: parent.verticalCenter
                                                    spacing: Theme.spacingXS

                                                    // Project chip
                                                    Rectangle {
                                                        visible: !!ticketCard.issue.project?.name
                                                        width: projLabel.implicitWidth + Theme.spacingS
                                                        height: Theme.iconSizeSmall + Theme.spacingXXS
                                                        radius: Theme.cornerRadiusXS
                                                        color: Qt.alpha(Theme.secondary, 0.14)

                                                        StyledText {
                                                            id: projLabel
                                                            anchors.centerIn: parent
                                                            text: ticketCard.issue.project?.name || ""
                                                            font.pixelSize: Theme.fontSizeXSmall
                                                            color: Theme.surfaceVariantText
                                                        }
                                                    }

                                                    // Labels (up to 3)
                                                    Repeater {
                                                        model: (ticketCard.issue.labels || []).slice(0, 3)

                                                        Rectangle {
                                                            id: lblChip
                                                            required property var modelData
                                                            readonly property color lblColor: modelData.color || Theme.surfaceVariantText
                                                            width: lblRow.implicitWidth + Theme.spacingS
                                                            height: Theme.iconSizeSmall + Theme.spacingXXS
                                                            radius: Theme.cornerRadiusXS
                                                            color: Qt.alpha(lblColor, 0.16)

                                                            Row {
                                                                id: lblRow
                                                                anchors.centerIn: parent
                                                                spacing: Theme.spacingXS

                                                                Rectangle {
                                                                    width: Theme.spacingXS + Theme.spacingXXS
                                                                    height: Theme.spacingXS + Theme.spacingXXS
                                                                    radius: Theme.fullRadius(width, height)
                                                                    color: lblChip.lblColor
                                                                    anchors.verticalCenter: parent.verticalCenter
                                                                }

                                                                StyledText {
                                                                    text: lblChip.modelData.name
                                                                    font.pixelSize: Theme.fontSizeXSmall
                                                                    color: Theme.surfaceText
                                                                }
                                                            }
                                                        }
                                                    }

                                                    // Due date
                                                    StyledText {
                                                        visible: (ticketCard.issue.dueDate || "") !== ""
                                                        text: "Due " + ticketCard.issue.dueDate
                                                        font.pixelSize: Theme.fontSizeXSmall
                                                        font.weight: root.isOverdue(ticketCard.issue.dueDate) ? Font.Bold : Font.Normal
                                                        color: root.isOverdue(ticketCard.issue.dueDate) ? Theme.error : Theme.surfaceVariantText
                                                    }

                                                    // Updated relative time
                                                    StyledText {
                                                        visible: (ticketCard.issue.updatedAt || "") !== ""
                                                        text: root.relativeTime(ticketCard.issue.updatedAt)
                                                        font.pixelSize: Theme.fontSizeXSmall
                                                        color: Theme.surfaceVariantText
                                                    }
                                                }

                                                Row {
                                                    id: quickActions
                                                    anchors.right: parent.right
                                                    anchors.verticalCenter: parent.verticalCenter
                                                    spacing: 0
                                                    opacity: cardHover.hovered || ticketCard.statusExpanded ? 1.0 : 0.45

                                                    DActionButton {
                                                        iconName: "content_copy"
                                                        tooltipText: "Copy " + ticketCard.issue.identifier
                                                        buttonSize: Theme.buttonHeightXXS
                                                        iconSize: Theme.iconSizeSmall
                                                        onClicked: root.copyToClipboard(ticketCard.issue.identifier, ticketCard.issue.identifier)
                                                    }

                                                    DActionButton {
                                                        visible: (ticketCard.issue.branchName || "") !== ""
                                                        iconName: "account_tree"
                                                        tooltipText: "Copy git branch name"
                                                        buttonSize: Theme.buttonHeightXXS
                                                        iconSize: Theme.iconSizeSmall
                                                        onClicked: root.copyToClipboard(ticketCard.issue.branchName, "git branch")
                                                    }

                                                    DActionButton {
                                                        iconName: "open_in_new"
                                                        tooltipText: "Open in Linear"
                                                        buttonSize: Theme.buttonHeightXXS
                                                        iconSize: Theme.iconSizeSmall
                                                        onClicked: {
                                                            if (ticketCard.issue.url) {
                                                                Qt.openUrlExternally(ticketCard.issue.url);
                                                                if (popout.closePopout)
                                                                    popout.closePopout();
                                                            }
                                                        }
                                                    }
                                                }
                                            }

                                            // Inline Workflow State Picker (expands cleanly inside the popout)
                                            Rectangle {
                                                visible: ticketCard.statusExpanded && ticketCard.availableStates.length > 0
                                                width: parent.width
                                                implicitHeight: pickerCol.implicitHeight + Theme.spacingS * 2
                                                radius: Theme.cornerRadiusSmall
                                                color: Theme.surfaceContainer
                                                border.width: Theme.outlineWidth
                                                border.color: Qt.alpha(Theme.outline, 0.25)

                                                Column {
                                                    id: pickerCol
                                                    anchors.left: parent.left
                                                    anchors.right: parent.right
                                                    anchors.top: parent.top
                                                    anchors.margins: Theme.spacingS
                                                    spacing: Theme.spacingXS

                                                    StyledText {
                                                        text: "Move " + ticketCard.issue.identifier + " to status:"
                                                        font.pixelSize: Theme.fontSizeXSmall
                                                        color: Theme.surfaceVariantText
                                                    }

                                                    Flow {
                                                        width: parent.width
                                                        spacing: Theme.spacingXS

                                                        Repeater {
                                                            model: ticketCard.availableStates

                                                            Rectangle {
                                                                id: stateChoice
                                                                required property var modelData
                                                                readonly property bool isCurrent: modelData.id === (ticketCard.issue.state?.id || "")
                                                                readonly property color choiceColor: modelData.color || Theme.primary

                                                                width: choiceRow.implicitWidth + Theme.spacingM
                                                                height: Theme.buttonHeightXXS
                                                                radius: Theme.fullRadius(width, height)
                                                                color: isCurrent
                                                                    ? Qt.alpha(choiceColor, 0.25)
                                                                    : (choiceHover.hovered ? Qt.alpha(choiceColor, 0.16) : Theme.surfaceContainerHigh)
                                                                border.width: Theme.outlineWidth
                                                                border.color: isCurrent ? choiceColor : Qt.alpha(Theme.outline, 0.2)

                                                                HoverHandler {
                                                                    id: choiceHover
                                                                    cursorShape: Qt.PointingHandCursor
                                                                }

                                                                Row {
                                                                    id: choiceRow
                                                                    anchors.centerIn: parent
                                                                    spacing: Theme.spacingXS

                                                                    Rectangle {
                                                                        width: Theme.spacingS
                                                                        height: Theme.spacingS
                                                                        radius: Theme.fullRadius(width, height)
                                                                        color: stateChoice.choiceColor
                                                                        anchors.verticalCenter: parent.verticalCenter
                                                                    }

                                                                    StyledText {
                                                                        text: stateChoice.modelData.name
                                                                        font.pixelSize: Theme.fontSizeXSmall
                                                                        font.weight: stateChoice.isCurrent ? Font.Bold : Font.Normal
                                                                        color: Theme.surfaceText
                                                                    }

                                                                    DIcon {
                                                                        visible: stateChoice.isCurrent
                                                                        name: "check"
                                                                        size: Theme.iconSizeSmall
                                                                        color: stateChoice.choiceColor
                                                                        anchors.verticalCenter: parent.verticalCenter
                                                                    }
                                                                }

                                                                TapHandler {
                                                                    onTapped: {
                                                                        root.expandedStatusIssueId = "";
                                                                        if (!stateChoice.isCurrent) {
                                                                            root.sendCmd({
                                                                                "op": "update_status",
                                                                                "issueId": ticketCard.issue.id,
                                                                                "stateId": stateChoice.modelData.id
                                                                            });
                                                                        }
                                                                    }
                                                                }
                                                            }
                                                        }
                                                    }
                                                }
                                            }
                                        }
                                    }
                                }
                            }
                        }
                    }

                    // Footer summary bar
                    Item {
                        width: parent.width
                        height: footerRow.implicitHeight + Theme.spacingXS

                        Row {
                            id: footerRow
                            anchors.left: parent.left
                            anchors.leftMargin: Theme.spacingXS
                            anchors.verticalCenter: parent.verticalCenter
                            spacing: Theme.spacingS

                            StyledText {
                                text: "In Progress: " + Number(root.categoryCounts.started || 0)
                                    + " · Pending: " + Number(root.categoryCounts.unstarted || 0)
                                    + " · Triage: " + Number(root.categoryCounts.triage || 0)
                                    + " · Backlog: " + Number(root.categoryCounts.backlog || 0)
                                font.pixelSize: Theme.fontSizeXSmall
                                color: Theme.surfaceVariantText
                            }
                        }

                        StyledText {
                            anchors.right: parent.right
                            anchors.rightMargin: Theme.spacingXS
                            anchors.verticalCenter: parent.verticalCenter
                            text: root.filteredIssues.length + " shown"
                            font.pixelSize: Theme.fontSizeXSmall
                            color: Theme.surfaceVariantText
                        }
                    }
                }
            }
        }
    }
}
