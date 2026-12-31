import QtQuick
import Quickshell
import Quickshell.Io
import qs.Common
import qs.Services

// Runs once for the whole shell. Manages the Python Linear helper process,
// syncs settings changes, handles commands from bar widgets and settings UI,
// exposes IPC commands, and publishes reactive state via PluginService.
Scope {
    id: root

    property string pluginId: ""
    property var pluginService: null
    property bool stopping: false
    property string _lastOpenedOauthUrl: ""

    readonly property string effectivePluginId: pluginId || "linear"
    readonly property string helperPath: decodeURIComponent(
        Qt.resolvedUrl("linear_helper.py").toString().replace(/^file:\/\//, "")
    )

    function currentSettings() {
        return SettingsData.getPluginSettingsForPlugin(effectivePluginId) || {};
    }

    function sendHelper(obj) {
        if (!helper.running)
            return;
        try {
            helper.write(JSON.stringify(obj) + "\n");
        } catch (e) {
            console.warn("linear: failed to write command:", e);
        }
    }

    function pushConfig() {
        const s = currentSettings();
        sendHelper({
            "op": "config",
            "refreshInterval": Number(s.refreshInterval ?? 120),
            "includeBacklog": s.includeBacklog !== false,
            "includeCompleted": s.includeCompleted === true,
            "includeCanceled": s.includeCanceled === true,
            "sortMode": String(s.sortMode ?? "priority"),
            "oauthClientId": String(s.oauthClientId ?? ""),
            "oauthPort": Number(s.oauthPort ?? 18923)
        });
    }

    function handleStateMessage(state) {
        PluginService.setGlobalVar(effectivePluginId, "state", state);

        if (state.oauthPending && state.oauthUrl && state.oauthUrl !== _lastOpenedOauthUrl) {
            _lastOpenedOauthUrl = state.oauthUrl;
            Qt.openUrlExternally(state.oauthUrl);
        } else if (!state.oauthPending) {
            _lastOpenedOauthUrl = "";
        }

        if (state.actionMessage && state.actionMessage.length > 0)
            ToastService.showInfo(state.actionMessage);
        if (state.actionError && state.actionError.length > 0)
            ToastService.showError(state.actionError);

        const s = currentSettings();
        const notifyEnabled = s.notifyOnNewAssigned !== false;
        const added = Array.isArray(state.newIssues) ? state.newIssues : [];
        if (notifyEnabled && added.length > 0) {
            if (added.length === 1) {
                const item = added[0];
                const body = (item.identifier ? item.identifier + ": " : "") + (item.title || "");
                Quickshell.execDetached(["dms", "notify", "-a", "Linear Tickets", "New Linear ticket assigned", body]);
            } else {
                const preview = added.slice(0, 3).map(i => i.identifier || i.title).join(", ");
                const suffix = added.length > 3 ? " +" + (added.length - 3) + " more" : "";
                Quickshell.execDetached(["dms", "notify", "-a", "Linear Tickets", added.length + " new Linear tickets assigned", preview + suffix]);
            }
        }
    }

    Process {
        id: helper
        command: ["python3", root.helperPath, "--daemon"]
        running: true
        stdinEnabled: true

        stdout: SplitParser {
            onRead: line => {
                if (!line || !line.trim())
                    return;
                try {
                    const parsed = JSON.parse(line);
                    if (parsed && typeof parsed === "object")
                        root.handleStateMessage(parsed);
                } catch (e) {
                    console.warn("linear: invalid JSON from helper:", e);
                }
            }
        }

        stderr: SplitParser {
            onRead: line => {
                if (line && line.trim())
                    console.warn("linear:", line);
            }
        }

        onRunningChanged: {
            if (running)
                Qt.callLater(root.pushConfig);
        }

        onExited: exitCode => {
            if (!root.stopping && exitCode !== 78)
                restartTimer.restart();
        }
    }

    Timer {
        id: restartTimer
        interval: 3000
        repeat: false
        onTriggered: {
            if (!root.stopping)
                helper.running = true;
        }
    }

    Connections {
        target: PluginService

        function onPluginDataChanged(changedPluginId) {
            if (changedPluginId === root.effectivePluginId)
                root.pushConfig();
        }

        function onGlobalVarChanged(changedPluginId, varName) {
            if (changedPluginId !== root.effectivePluginId || varName !== "cmd")
                return;
            const cmd = PluginService.getGlobalVar(root.effectivePluginId, "cmd", null);
            if (!cmd || !cmd.op)
                return;
            PluginService.setGlobalVar(root.effectivePluginId, "cmd", null);
            root.sendHelper(cmd);
        }
    }

    // IPC commands:
    //   dms ipc call linear open
    //   dms ipc call linear refresh
    //   dms ipc call linear status
    IpcHandler {
        target: "linear"

        function open(): string {
            PluginService.setGlobalVar(root.effectivePluginId, "openRequest", Date.now());
            return "OK";
        }

        function refresh(): string {
            root.sendHelper({ "op": "refresh" });
            return "OK";
        }

        function status(): string {
            const st = PluginService.getGlobalVar(root.effectivePluginId, "state", null);
            if (!st)
                return JSON.stringify({ authenticated: false, openCount: 0, activeCount: 0 });
            return JSON.stringify({
                authenticated: !!st.authenticated,
                authType: st.authType || "",
                workspace: st.organization?.name || "",
                viewer: st.viewer?.displayName || "",
                totalCount: st.totalCount || 0,
                openCount: st.openCount || 0,
                activeCount: st.activeCount || 0,
                categoryCounts: st.categoryCounts || {},
                statusCounts: st.statusCounts || []
            });
        }
    }

    Component.onDestruction: {
        stopping = true;
        restartTimer.stop();
        sendHelper({ "op": "quit" });
        helper.running = false;
    }
}
