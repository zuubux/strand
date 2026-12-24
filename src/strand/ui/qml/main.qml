import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import QtQuick.Dialogs
import QtQuick.Shapes

ApplicationWindow {
    id: root
    visible: true
    width: 780
    height: 1020
    minimumWidth: 420
    minimumHeight: 360
    title: "Strand"

    color: Theme.canvasBackground

    // Backwards-compatible aliases: every value lives in the Theme singleton (Theme.qml).
    readonly property color panel: Theme.panel
    readonly property color border: Theme.border
    readonly property color textColor: Theme.textPrimary
    readonly property color dim: Theme.textDim
    readonly property color accent: Theme.actionAccent
    readonly property color codeBg: Theme.artifactBackground
    readonly property color codeHeaderBg: Theme.artifactHeaderBackground
    readonly property color codeBorder: Theme.canvasBorder
    readonly property color userRecess: Theme.userBubbleBackground
    readonly property color userBorder: Theme.userBubbleBorder
    readonly property color diffAdded: Theme.successAccent
    readonly property color diffRemoved: Theme.dangerAccent
    readonly property color assistantSurface: Theme.assistantBubbleBackground
    readonly property color assistantBorder: Theme.assistantBubbleBorder
    readonly property color assistantText: Theme.assistantText

    readonly property var uiFamilies: Theme.uiFamilies
    readonly property var monoFamilies: Theme.monoFamilies
    readonly property string uiFamily: Theme.uiFontFamily
    readonly property string monoFamily: Theme.monoFontFamily
    readonly property string assistantFamily: Theme.assistantFontFamily
    readonly property string userFamily: Theme.userFontFamily
    readonly property int bodyPixelSize: Theme.bodyPixelSize
    readonly property real narrativeLineHeight: Theme.narrativeLineHeight
    readonly property real narrativeLetterSpacing: Theme.narrativeLetterSpacing

    readonly property string operatorName: bridge && bridge.operatorName ? bridge.operatorName : "Operator"

    font.family: Theme.uiFontFamily

    readonly property var diag: bridge ? bridge.diagnostics : null
    property bool settingsOpen: false
    // STRAND CALIBRATION tabs: 0 = Calibration, 1 = Splices (SplicesTab.qml), 2 = Telemetry (TelemetryTab.qml).
    property int settingsTab: 0
    // First run: no engine configured and nothing said yet -> Welcome Card replaces chat chrome.
    property bool welcomeDismissed: false
    readonly property bool welcomeActive: !welcomeDismissed && bridge ? (!bridge.isConfigured && transcript.count === 0) : false
    readonly property var welcomePresets: [
        { label: "Google Gemini (AI Studio)", provider: "gemini", url: "https://generativelanguage.googleapis.com/v1beta/openai", model: "gemini-3.6-flash", custom: false },
        { label: "Local Ollama (127.0.0.1:11434)", provider: "ollama", url: "http://127.0.0.1:11434/v1", model: "qwen2.5:14b", custom: false },
        { label: "OpenRouter", provider: "openrouter", url: "https://openrouter.ai/api/v1", model: "anthropic/claude-3.7-sonnet", custom: false },
        { label: "xAI (Grok)", provider: "xai", url: "https://api.x.ai/v1", model: "grok-2", custom: false },
        { label: "OpenAI Direct", provider: "custom", url: "https://api.openai.com/v1", model: "gpt-4o-mini", custom: false },
        { label: "Custom (OpenAI-compatible)", provider: "custom", url: "", model: "", custom: true }
    ]
    property int welcomeIndex: 0
    readonly property var welcomePreset: welcomePresets[welcomeIndex]
    property string welcomeModel: welcomePresets[0].model
    property var welcomeModels: []
    property bool welcomeProbed: false
    property string welcomeError: ""
    // Setup wizard: step 1 Welcome, 2 Engine, 3 Identity, 4 Workspace roots.
    property int wizardStep: 1
    property string wizardName: bridge && bridge.operatorName ? bridge.operatorName : "Operator"
    property bool wizardTelemetry: bridge ? bridge.hostTelemetryDefault : false
    property var wizardRoots: bridge ? bridge.workspaceRoots : ["~/Projects"]
    property bool wizardBusy: false
    // True while Up/Down is stepping through previously sent prompts.
    property bool browsingHistory: false
    // Slash-command autocomplete (OBS-UI-020): entries come from `bridge.commands`.
    property bool commandsDismissed: false
    property int commandIndex: 0
    readonly property var commandMatches: {
        var t = input.text
        if (!bridge || t.charAt(0) !== "/" || /\s/.test(t))
            return []
        var prefix = t.toLowerCase()
        var all = bridge.commands
        var out = []
        for (var i = 0; i < all.length; i++) {
            if (all[i].syntax.split(" ")[0].toLowerCase().indexOf(prefix) === 0)
                out.push(all[i])
        }
        return out
    }
    readonly property bool commandPopupOpen: !commandsDismissed && commandMatches.length > 0

    ListModel { id: transcript }

    // Tiered session history (OBS-UI-019): drawer state and the pinned Distilled Continuity Card.
    property bool sessionsOpen: false
    property bool olderOpen: false
    property var continuityCard: null

    function toggleSessions() {
        sessionsOpen = !sessionsOpen
        if (sessionsOpen && bridge)
            bridge.refreshSessions()
    }

    function openSession(sessionId, tier) {
        if (bridge && bridge.openSession(sessionId, tier))
            input.forceActiveFocus()
    }

    function restoreSession(payload) {
        var data = JSON.parse(payload)
        transcript.clear()
        for (var i = 0; i < data.messages.length; i++)
            transcript.append({ role: data.messages[i].role, body: data.messages[i].content, pending: false, trail: "", mutations: "", attachments: "" })
        continuityCard = data.card && data.card.sessionId ? data.card : null
        if (bridge)
            bridge.refreshSessions()
    }

    function note(message) {
        transcript.append({ role: "note", body: message, pending: false, trail: "", mutations: "", attachments: "" })
    }

    // Context-delta whisper: nodes/rules traversed for the latest assistant turn.
    function setTrail(nodes) {
        var last = transcript.count - 1
        if (last >= 0 && transcript.get(last).role === "assistant")
            transcript.setProperty(last, "trail", nodes.join(" \u2022 "))
    }

    function escapeHtml(s) {
        return s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    }

    function isDiff(lang, text) {
        var l = lang.toLowerCase()
        return l === "diff" || l === "patch" || text.indexOf("diff --git") === 0
    }

    // File path from a unified diff header, when present.
    function diffTitle(text) {
        var m = /^\+\+\+ (?:b\/)?(\S+)/m.exec(text)
        if (m && m[1] !== "/dev/null")
            return m[1]
        m = /^--- (?:a\/)?(\S+)/m.exec(text)
        return m && m[1] !== "/dev/null" ? m[1] : ""
    }

    // Rich text for a unified diff: removed lines coral, added lines emerald.
    function diffHtml(text) {
        var out = []
        var lines = text.split("\n")
        for (var i = 0; i < lines.length; i++) {
            var line = lines[i]
            var color = Theme.codeText
            if (line.indexOf("+++") === 0 || line.indexOf("---") === 0)
                color = root.dim
            else if (line.indexOf("@@") === 0)
                color = root.accent
            else if (line.charAt(0) === "+")
                color = root.diffAdded
            else if (line.charAt(0) === "-")
                color = root.diffRemoved
            out.push("<span style=\"color:" + color + "\">" + escapeHtml(line) + "</span>")
        }
        return "<pre style=\"margin:0\">" + out.join("\n") + "</pre>"
    }

    function newSession() {
        // The bridge aborts a running turn, rotates session_id and emits conversationReset.
        bridge.newConversation()
        root.continuityCard = null
        input.text = ""
        input.forceActiveFocus()
    }

    // Fiber decay horizon: "sprint" (7d), "balanced" (30d) or "permanent" (decay off).
    property string decayHorizon: "permanent"

    function selectHorizon(name) {
        var on = name !== "permanent"
        var data = { decay_enabled: on }
        if (on)
            data.decay_half_life_days = name === "sprint" ? 7.0 : 30.0
        if (persist(data))
            decayHorizon = name
    }

    // Appearance: live Theme tokens, persisted through the same saveConfig path.
    function applyAppearance(c) {
        Theme.uiTheme = c.ui_theme
    }

    function selectAppearance(key, value) {
        if (!persist({ [key]: value }))
            return false
        if (key === "ui_theme")
            Theme.uiTheme = value
        return true
    }

    // Tab while streaming: fast-forward the paced buffer onto the transcript at once.
    function flushStream() {
        if (bridge && bridge.busy)
            bridge.flush_stream()
    }

    function openSettings() {
        if (welcomeActive)
            return
        var c = bridge.getConfig()
        applyAppearance(c)
        var cal = settingsModal.calibration
        cal.upstreamUrl = c.upstream_url
        cal.upstreamDesired = c.model_default
        cal.upstreamModelText = c.model_default
        cal.apiKeyText = ""
        cal.apiKeyPlaceholder = c.upstream_api_key_set ? "\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022  (anchored to disk 0600)" : "Enter upstream API key..."
        cal.extractorUrl = c.extractor_url
        cal.extractorModelText = c.extractor_model
        cal.redactChecked = c.redact_secrets
        decayHorizon = !c.decay_enabled ? "permanent" : (c.decay_half_life_days <= 7.5 ? "sprint" : "balanced")
        cal.extractorMessage = ""
        bridge.refreshActiveStance()
        cal.routingMessage = ""
        settingsTab = 0
        settingsOpen = true
        refreshSplices()
        bridge.probeExtractorModels(root.extractorProbeUrl())
        if (c.upstream_url && (c.upstream_api_key_set || root.isLocalUpstream(c.upstream_url)))
            bridge.probeUpstreamModels(c.upstream_url, "")
    }

    function isLocalUpstream(url) {
        return /^https?:\/\/(127\.0\.0\.1|localhost|\[::1\])(:\d+)?(\/|$)/i.test(url.trim())
    }

    // Debounced probe of the Settings upstream; an empty key lets the bridge use the stored one.
    function probeUpstream() {
        var url = settingsModal.calibration.upstreamUrl.trim()
        if (url.length > 0)
            bridge.probeUpstreamModels(url, settingsModal.calibration.apiKeyText.trim())
    }

    // Extractor endpoint to probe: the typed URL, else the placeholder default (local Ollama).
    function extractorProbeUrl() {
        var typed = settingsModal.calibration.extractorUrl
        var url = (typed && typed.trim().length > 0) ? typed.trim() : "http://127.0.0.1:11434/v1"
        return url
    }

    function welcomeEndpoint() {
        return welcomePreset.custom ? welcomeCard.endpointText.trim() : welcomePreset.url
    }

    // Provider change: reset discovered models, apply the preset default; Ollama probes immediately.
    function selectWelcomeProvider(index) {
        welcomeCard.stopProbe()
        welcomeIndex = index
        welcomeProbed = false
        welcomeModels = []
        welcomeModel = welcomePreset.model
        welcomeCard.modelEditText = welcomeModel
        welcomeError = ""
        if (welcomePreset.provider === "ollama") {
            welcomeProbed = true
            bridge.probeModels("http://127.0.0.1:11434/v1", "", "ollama")
        }
    }

    // Debounced (400 ms) probe: a pasted key of >= 20 chars (and a URL for Custom) triggers discovery.
    function scheduleWelcomeProbe() {
        welcomeCard.restartProbe()
    }

    function probeWelcomeModels() {
        var key = welcomeCard.keyText.trim()
        var url = welcomeEndpoint()
        if (welcomePreset.provider === "ollama" || key.length < 20 || url.length === 0)
            return
        welcomeProbed = true
        bridge.probeModels(url, key, welcomePreset.provider)
    }

    function applyWelcomeModels() {
        if (!welcomeProbed)
            return  // stale result from a previous provider
        var list = bridge.availableModels
        welcomeModels = list
        if (list.length > 0 && list.indexOf(welcomeModel) < 0) {
            if (welcomePreset.provider === "ollama") {
                welcomeModel = list[0]
            } else if (welcomeModel === welcomePreset.model) {
                // Untouched preset default missing upstream: take the first lightweight (lite/flash) match.
                var light = bridge.pickDefaultModel()
                if (light.length > 0)
                    welcomeModel = light
            }
        }
        var i = list.indexOf(welcomeModel)
        if (i >= 0)
            welcomeCard.modelIndex = i
        welcomeCard.modelEditText = welcomeModel
    }

    function wizardCanAdvanceEngine() {
        var local = welcomePreset.provider === "ollama"
        var model = (welcomeCard.modelEditText || welcomeModel).trim()
        if (!local && welcomeCard.keyText.trim().length === 0) {
            welcomeError = "Enter an API key to continue."
            return false
        }
        if (welcomePreset.custom && welcomeCard.endpointText.trim().length === 0) {
            welcomeError = "Enter an endpoint URL to continue."
            return false
        }
        if (!local && model.length === 0) {
            welcomeError = "Enter a model name to continue."
            return false
        }
        welcomeError = ""
        return true
    }

    function wizardNext() {
        if (wizardStep === 2 && !wizardCanAdvanceEngine())
            return
        welcomeError = ""
        if (wizardStep < 4)
            wizardStep += 1
    }

    function wizardBack() {
        welcomeError = ""
        if (wizardStep > 1)
            wizardStep -= 1
    }

    function addWizardRoot(path) {
        if (path.length === 0 || wizardRoots.indexOf(path) >= 0)
            return
        wizardRoots = wizardRoots.concat([path])
    }

    function removeWizardRoot(index) {
        var copy = wizardRoots.slice()
        copy.splice(index, 1)
        wizardRoots = copy
    }

    // Finish & Anchor: one atomic save (engine, name, telemetry, roots), operator anchor, drop-in.
    function finishSetup() {
        welcomeError = ""
        var local = welcomePreset.provider === "ollama"
        var result = bridge.completeSetup({
            provider: welcomePreset.provider,
            api_key: local ? "" : welcomeCard.keyText,
            model: (welcomeCard.modelEditText || welcomeModel).trim(),
            endpoint_url: welcomeEndpoint(),
            operator: wizardName.trim(),
            telemetry: wizardTelemetry,
            roots: wizardRoots
        })
        if (!result.ok) {
            welcomeError = result.error
            if (result.step)
                wizardStep = result.step
            return false
        }
        welcomeCard.keyText = ""
        welcomeDismissed = true
        transcript.append({ role: "assistant", body: result.ready, pending: false, trail: "", mutations: "", attachments: "" })
        Qt.callLater(function() { input.forceActiveFocus() })
        return true
    }

    // Splices live in strand-splice; the bridge is absent in offscreen / mocked loads.
    function refreshSplices() {
        if (typeof splicesBridge !== "undefined" && splicesBridge)
            splicesBridge.refreshSplices()
    }

    function selectSettingsTab(index) {
        settingsTab = index
        if (index === 1)
            refreshSplices()
        else if (index === 2 && bridge)
            bridge.refreshTelemetry()
    }

    // Ctrl+D: open the modal on Telemetry, or close it when already there.
    function toggleTelemetry() {
        if (settingsOpen && settingsTab === 2) {
            closeSettings()
            return
        }
        if (!settingsOpen)
            openSettings()
        if (settingsOpen)
            selectSettingsTab(2)
    }

    function closeSettings() {
        settingsOpen = false
        input.forceActiveFocus()
    }

    // Persists `data`; each caller shows its own local feedback from the result.
    function persist(data) {
        return bridge.saveConfig(data)
    }

    // Esc: close the settings modal; else stop the running stream; else clear the input.
    function handleEscape() {
        if (settingsOpen) {
            closeSettings()
            return
        }
        if (commandPopupOpen) {
            commandsDismissed = true
            return
        }
        if (bridge.busy)
            bridge.abort()
        else
            input.text = ""
        browsingHistory = false
    }

    // Tab / Enter on the highlighted command: zero-arg commands run on Enter, others get `/cmd `.
    function acceptCommand(execute) {
        if (!commandPopupOpen)
            return false
        var entry = commandMatches[Math.min(commandIndex, commandMatches.length - 1)]
        if (!entry.takesArg && execute) {
            input.text = "/" + entry.name
            send()
        } else {
            input.text = "/" + entry.name + (entry.takesArg ? " " : "")
            input.cursorPosition = input.length
            input.forceActiveFocus()
        }
        return true
    }

    function moveCommand(delta) {
        if (!commandPopupOpen)
            return false
        var n = commandMatches.length
        commandIndex = (commandIndex + delta + n) % n
        return true
    }

    function historyStep(older) {
        if (older && input.text.length > 0 && !browsingHistory)
            return false
        if (!older && !browsingHistory)
            return false
        var value = older ? bridge.historyPrevious() : bridge.historyNext()
        browsingHistory = older || value.length > 0
        input.text = value
        input.cursorPosition = input.length
        return true
    }

    ListModel { id: attachedFiles }

    function formatTokens(n) {
        return n >= 1000 ? "~" + Math.round(n / 1000) + "k tokens" : "~" + n + " tokens"
    }

    function attachDropped(urls) {
        var rejected = false
        for (var i = 0; i < urls.length; i++) {
            var info = bridge.inspectDroppedFile(urls[i].toString())
            if (!info.safe) {
                rejected = true
                continue
            }
            stageFile(info)
        }
        if (rejected) {
            dropWarning.visible = true
            dropWarningTimer.restart()
        }
    }

    function stageFile(info) {
        for (var j = 0; j < attachedFiles.count; j++)
            if (attachedFiles.get(j).path === info.path)
                return
        attachedFiles.append({ path: info.path, name: info.name, tokens: info.tokens, isImage: info.is_image })
    }

    function openAttachPicker() {
        var start = bridge.primaryRootUrl()
        if (start.length > 0)
            attachDialog.currentFolder = start
        attachDialog.open()
    }

    // Ctrl+V: stage a clipboard image; false lets the TextArea paste text as usual.
    function pasteImage() {
        if (!bridge)
            return false
        var info = bridge.pasteClipboardImage()
        if (info.has_image !== true)
            return false
        if (info.safe === true)
            stageFile(info)
        else {
            dropWarning.visible = true
            dropWarningTimer.restart()
        }
        return true
    }

    function send() {
        var text = input.text.trim()
        if (text.length === 0)
            return
        browsingHistory = false
        if (text.charAt(0) === "/") {
            // Client-side commands never leave the machine.
            var feedback = bridge.runCommand(text)
            var anchor = bridge.rememberText(text)
            if (anchor.length > 0) {
                if (typeof splicesBridge !== "undefined" && splicesBridge && splicesBridge.available)
                    splicesBridge.rememberNote(anchor)
                else
                    feedback = "Cannot remember: strand-splice is not available."
            }
            if (feedback.length > 0) {
                input.text = ""
                note(feedback)
                return
            }
        }
        if (bridge.busy)
            return
        var paths = []
        var capsules = []
        for (var i = 0; i < attachedFiles.count; i++) {
            var f = attachedFiles.get(i)
            paths.push(f.path)
            capsules.push({ name: f.name, path: f.path, is_image: f.isImage, tokens: f.tokens })
        }
        transcript.append({ role: "user", body: text, pending: false, trail: "", mutations: "", attachments: capsules.length > 0 ? JSON.stringify(capsules) : "" })
        transcript.append({ role: "assistant", body: "", pending: true, trail: "", mutations: "", attachments: "" })
        input.text = ""
        attachedFiles.clear()
        bridge.sendMessage(text, paths)
    }

    function finishPending(replacement) {
        var last = transcript.count - 1
        if (last >= 0 && transcript.get(last).pending) {
            if (replacement.length > 0)
                transcript.setProperty(last, "body", replacement)
            transcript.setProperty(last, "pending", false)
        }
    }

    Connections {
        target: bridge
        function onChunkReceived(token) {
            var last = transcript.count - 1
            if (last >= 0 && transcript.get(last).pending)
                transcript.setProperty(last, "body", transcript.get(last).body + token)
        }
        function onErrorOccurred(message) {
            var last = transcript.count - 1
            var partial = last >= 0 ? transcript.get(last).body : ""
            root.finishPending((partial.length > 0 ? partial + "\n\n" : "") + "Error: " + message)
        }
        function onStreamAborted() {
            var last = transcript.count - 1
            var partial = last >= 0 ? transcript.get(last).body : ""
            root.finishPending(partial.length > 0 ? partial + "\n\n_[stopped]_" : "_[stopped]_")
        }
        function onMutationsRecorded(payload) {
            var last = transcript.count - 1
            if (last >= 0 && transcript.get(last).role === "assistant")
                transcript.setProperty(last, "mutations", payload)
        }
        function onConversationReset() { transcript.clear(); root.continuityCard = null }
        function onSessionRestored(payload) { root.restoreSession(payload) }
        function onStreamFinished() { root.finishPending(""); if (root.sessionsOpen) bridge.refreshSessions() }
        function onBusyChanged() { if (bridge && !bridge.busy) input.forceActiveFocus() }
    }

    // Strand narrative: unboxed editorial flow. `Text` (not TextEdit) because only it
    // supports proportional line height; Qt Quick TextEdit has no lineHeight property.
    Component {
        id: textBlock
        Text {
            wrapMode: Text.Wrap
            textFormat: Text.MarkdownText
            text: segment.text
            color: root.textColor
            linkColor: root.accent
            font.family: Theme.uiFontFamily
            font.pixelSize: Theme.bodyPixelSize
            font.kerning: true
            font.letterSpacing: Theme.narrativeLetterSpacing
            lineHeightMode: Text.ProportionalHeight
            lineHeight: Theme.narrativeLineHeight
        }
    }

    // Assistant dialogue bubble: hugs its content (an unbound TextMetrics gives the natural
    // single-line width) up to the flow width; the visible text wraps inside it, one-way.
    Component {
        id: proseBubble
        // The Loader forces its item to the flow width, so this root fills it and the inner
        // `pb` item (which hugs the text) is positioned inside; pb never reads the root width
        // except through the fixed maxBubbleWidth ceiling.
        Item {
            id: pbRoot
            implicitHeight: pb.height
            height: pb.height
            Item {
                id: pb
                readonly property real hPad: Theme.hPadding
                readonly property real vPad: Theme.vPadding
                readonly property real minBubbleWidth: Theme.minBubbleWidth
                // Proportional reading ceiling (78% of the transcript list); the flow width is the guard.
                readonly property real maxBubbleWidth: parent ? Math.min(list.width * Theme.maxBubbleCeilingProportion, parent.width) : 0
                // True single-line text width via TextMetrics: it reads only the font and the text,
                // never pb.width or any layout size, so the chain is strictly one-way (no loops).
                // Short replies hug their content; long ones clamp to maxBubbleWidth and wrap.
                TextMetrics {
                    id: tm
                    font: prose.font
                    text: segment.text
                }
                readonly property real naturalWidth: Math.ceil(tm.advanceWidth) + 2 + 2 * hPad
                width: Math.min(maxBubbleWidth, Math.max(minBubbleWidth, naturalWidth))
                implicitWidth: width
                implicitHeight: prose.implicitHeight + 2 * vPad
                height: implicitHeight
                Rectangle {
                    objectName: "assistantBubble"
                    anchors.fill: parent
                    radius: Theme.bubbleRadius
                    color: root.assistantSurface
                    border.color: Theme.assistantBubbleBorder
                    border.width: 1
                }
                TextEdit {
                    id: prose
                    objectName: "assistantProse"
                    x: pb.hPad
                    y: pb.vPad
                    width: pb.width - 2 * pb.hPad
                    padding: 0
                    readOnly: true
                    selectByMouse: true
                    activeFocusOnPress: true
                    selectionColor: Theme.selectionColor
                    selectedTextColor: Theme.selectedTextColor
                    wrapMode: TextEdit.Wrap
                    textFormat: TextEdit.MarkdownText
                    text: segment.text
                    color: Theme.assistantText
                    font.family: Theme.assistantFontFamily
                    font.pixelSize: Theme.bodyPixelSize
                    font.kerning: true
                    font.letterSpacing: Theme.narrativeLetterSpacing
                }
            }
        }
    }

    // Unboxed breakout plate for code and diffs (full reading column, no bubble styling).
    Component {
        id: artifactPlate
        ArtifactPlate {
            plateType: segment.type
            lang: segment.lang
            text: segment.text
        }
    }

    // Pillowed technical card: recessed body, 1px hairline border, header bar with the
    // title (diff file path) and language tag. Unified diffs colour removed/added lines.
    Component {
        id: codeBlock
        Rectangle {
            id: card
            readonly property bool diff: root.isDiff(segment.lang, segment.text)
            readonly property string title: diff ? root.diffTitle(segment.text) : ""
            readonly property string tag: segment.lang.length > 0 ? segment.lang : (diff ? "diff" : "")
            implicitHeight: header.height + codeText.implicitHeight + 20
            implicitWidth: codeText.implicitWidth + 24
            radius: 10
            color: root.codeBg
            border.color: root.codeBorder
            border.width: 1
            clip: true

            Rectangle {
                id: header
                objectName: "codeHeader"
                width: parent.width
                height: 26
                color: root.codeHeaderBg
                Label {
                    anchors.left: parent.left
                    anchors.leftMargin: 12
                    anchors.right: tagLabel.left
                    anchors.rightMargin: 8
                    anchors.verticalCenter: parent.verticalCenter
                    text: card.title.length > 0 ? card.title : (card.tag.length > 0 ? "" : "snippet")
                    elide: Text.ElideMiddle
                    color: root.dim
                    font.family: Theme.monoFontFamily
                    font.pixelSize: 11
                }
                Label {
                    id: tagLabel
                    anchors.right: parent.right
                    anchors.rightMargin: 12
                    anchors.verticalCenter: parent.verticalCenter
                    visible: card.tag.length > 0
                    text: card.tag
                    color: root.accent
                    font.family: Theme.monoFontFamily
                    font.pixelSize: 10
                }
                Rectangle { anchors.bottom: parent.bottom; width: parent.width; height: 1; color: root.codeBorder }
            }
            TextEdit {
                id: codeText
                x: 12
                y: header.height + 10
                width: parent.width - 24
                readOnly: true
                selectByMouse: true
                wrapMode: TextEdit.WrapAnywhere
                textFormat: card.diff ? TextEdit.RichText : TextEdit.PlainText
                text: card.diff ? root.diffHtml(segment.text) : segment.text
                color: Theme.codeText
                selectionColor: root.accent
                font.family: Theme.monoFontFamily
                font.pixelSize: 13
            }
        }
    }

    Shortcut { sequence: "Ctrl+L"; context: Qt.WindowShortcut; onActivated: root.newSession() }
    Shortcut { sequence: "Ctrl+H"; context: Qt.WindowShortcut; onActivated: root.toggleSessions() }
    Shortcut { sequence: "Ctrl+D"; context: Qt.WindowShortcut; onActivated: root.toggleTelemetry() }
    Shortcut { sequence: "Tab"; enabled: bridge ? bridge.busy : false; context: Qt.WindowShortcut; onActivated: root.flushStream() }
    Shortcut { sequence: "Escape"; context: Qt.WindowShortcut; onActivated: root.handleEscape() }

    RowLayout {
        anchors.fill: parent
        anchors.margins: 1
        spacing: 0

    SessionDrawer {
        id: sessionDrawer
        open: root.sessionsOpen
        olderOpen: root.olderOpen
        hot: bridge ? bridge.hotSessions : []
        older: bridge ? bridge.olderSessions : []
        onNewChatRequested: root.newSession()
        onSessionChosen: function(sessionId, tier) { root.openSession(sessionId, tier) }
        onOlderToggled: root.olderOpen = !root.olderOpen
    }

    ColumnLayout {
        Layout.fillWidth: true
        Layout.fillHeight: true
        spacing: 0

        Rectangle {
            Layout.fillWidth: true
            Layout.preferredHeight: 40
            color: "transparent"

            Row {
                anchors.left: parent.left
                anchors.leftMargin: 16
                anchors.verticalCenter: parent.verticalCenter
                spacing: 9
                Label {
                    id: drawerToggle
                    objectName: "drawerToggle"
                    anchors.verticalCenter: parent.verticalCenter
                    text: "\u2630"
                    color: root.sessionsOpen ? Theme.brandAccent : root.dim
                    font.pixelSize: 15
                    signal clicked()
                    onClicked: root.toggleSessions()
                    MouseArea {
                        anchors.fill: parent
                        anchors.margins: -6
                        cursorShape: Qt.PointingHandCursor
                        onClicked: drawerToggle.clicked()
                    }
                }
                ConduitGlyph {
                    id: brandDot
                    objectName: "brandDot"
                    width: 24
                    height: 24
                    anchors.verticalCenter: parent.verticalCenter
                }
                Label {
                    anchors.verticalCenter: parent.verticalCenter
                    text: "STRAND"
                    color: root.dim
                    font.pixelSize: 11
                    font.weight: Font.DemiBold
                    font.letterSpacing: 2.4
                }
            }

            Label {
                id: newChatButton
                objectName: "newChatButton"
                anchors.right: lockButton.left
                anchors.rightMargin: 12
                anchors.verticalCenter: parent.verticalCenter
                text: "+ New chat"
                color: newChatMouse.containsMouse ? Theme.textPrimary : root.dim
                font.pixelSize: 11
                font.weight: Font.Medium
                signal clicked()
                onClicked: root.newSession()
                MouseArea {
                    id: newChatMouse
                    anchors.fill: parent
                    anchors.margins: -6
                    hoverEnabled: true
                    cursorShape: Qt.PointingHandCursor
                    onClicked: newChatButton.clicked()
                }
                ToolTip.visible: newChatMouse.containsMouse
                ToolTip.text: "New chat (Ctrl+L or /new)"
            }

            Item {
                id: lockButton
                objectName: "lockButton"
                readonly property bool active: bridge ? bridge.privateMode : false
                anchors.right: parent.right
                anchors.rightMargin: 14
                anchors.verticalCenter: parent.verticalCenter
                width: 26
                height: 26
                readonly property string tip: active
                    ? "Private items unlocked (Click to lock)"
                    : "Private items protected (Click to unlock for this session)"
                Shape {
                    id: lockGlyph
                    objectName: "lockGlyph"
                    anchors.centerIn: parent
                    width: 20
                    height: 20
                    layer.enabled: true
                    layer.samples: 4
                    opacity: lockButton.active ? 1.0 : 0.75
                    // Body (identical in both states) + shackle: closed = both legs seated; open = right leg lifted clear of the body.
                    ShapePath {
                        strokeColor: lockButton.active ? Theme.distillationAccent : Theme.successAccent
                        strokeWidth: 1.8
                        fillColor: lockButton.active ? Qt.rgba(245 / 255, 158 / 255, 11 / 255, 0.18) : Qt.rgba(52 / 255, 211 / 255, 153 / 255, 0.16)
                        joinStyle: ShapePath.RoundJoin
                        PathSvg { path: "M 4.5 9.5 L 15.5 9.5 L 15.5 17.5 L 4.5 17.5 Z" }
                    }
                    ShapePath {
                        strokeColor: lockButton.active ? Theme.distillationAccent : Theme.successAccent
                        strokeWidth: 1.8
                        fillColor: "transparent"
                        capStyle: ShapePath.RoundCap
                        joinStyle: ShapePath.RoundJoin
                        PathSvg {
                            path: lockButton.active
                                ? "M 6.8 9.5 L 6.8 6 A 3.2 3.2 0 0 1 13.2 6 L 13.2 3.5"
                                : "M 6.8 9.5 L 6.8 6 A 3.2 3.2 0 0 1 13.2 6 L 13.2 9.5"
                        }
                    }
                }
                MouseArea {
                    id: lockMouse
                    anchors.fill: parent
                    hoverEnabled: true
                    cursorShape: Qt.PointingHandCursor
                    onClicked: if (bridge) bridge.runCommand(bridge.privateMode ? "/private off" : "/private on")
                }
                ToolTip.visible: lockMouse.containsMouse
                ToolTip.text: lockButton.tip
            }
        }

        Rectangle {
            id: privateBanner
            objectName: "privateBanner"
            Layout.fillWidth: true
            Layout.preferredHeight: 26
            visible: bridge ? bridge.privateMode : false
            color: Qt.rgba(245 / 255, 158 / 255, 11 / 255, 0.10)
            Rectangle {
                anchors.left: parent.left
                anchors.right: parent.right
                anchors.bottom: parent.bottom
                height: 1
                color: Qt.rgba(245 / 255, 158 / 255, 11 / 255, 0.25)
            }
            Label {
                objectName: "privateBannerText"
                anchors.left: parent.left
                anchors.leftMargin: 16
                anchors.right: bannerLock.left
                anchors.rightMargin: 12
                anchors.verticalCenter: parent.verticalCenter
                elide: Text.ElideRight
                text: "Private memory unlocked for this session \u2014 private nodes may be sent upstream"
                color: Theme.distillationAccent
                font.pixelSize: 11
            }
            Label {
                id: bannerLock
                objectName: "bannerLockButton"
                anchors.right: parent.right
                anchors.rightMargin: 16
                anchors.verticalCenter: parent.verticalCenter
                text: "Lock"
                color: Theme.distillationAccent
                font.pixelSize: 11
                font.weight: Font.DemiBold
                font.underline: bannerMouse.containsMouse
                signal clicked()
                onClicked: if (bridge) bridge.runCommand("/private off")
                MouseArea {
                    id: bannerMouse
                    anchors.fill: parent
                    anchors.margins: -4
                    hoverEnabled: true
                    cursorShape: Qt.PointingHandCursor
                    onClicked: bannerLock.clicked()
                }
            }
        }

        ListView {
            id: list
            Layout.fillWidth: true
            Layout.fillHeight: true
            model: transcript
            clip: true
            spacing: 0
            topMargin: 14
            // Headroom: last bubble rests clear of the floating input dock.
            bottomMargin: dock.height + 32
            boundsBehavior: Flickable.StopAtBounds
            ScrollBar.vertical: ScrollBar { }

            // Tier 2: Distilled Continuity Card pinned above the thread (OBS-UI-019).
            header: Item {
                width: list.width
                height: root.continuityCard ? continuity.height + 16 : 0
                visible: root.continuityCard !== null
                ContinuityCard {
                    id: continuity
                    x: 16
                    width: parent.width - 32
                    info: root.continuityCard
                    onChipClicked: function(text) { input.text = (input.text.length > 0 ? input.text + " " : "") + text; input.forceActiveFocus() }
                }
            }

            // Follow the stream unless the user scrolled away from the bottom.
            property bool follow: true
            onMovementEnded: follow = atYEnd
            onContentHeightChanged: if (follow) Qt.callLater(positionViewAtEnd)
            onCountChanged: { follow = true; Qt.callLater(positionViewAtEnd) }

            Label {
                anchors.centerIn: parent
                visible: transcript.count === 0 && !root.continuityCard && !root.welcomeActive && !welcomeCard.visible
                text: "Ask Strand anything"
                color: root.dim
                font.pixelSize: 15
                opacity: windowDropArea.containsDrag ? 0.0 : 1.0
                Behavior on opacity { NumberAnimation { duration: 120 } }
            }

            // Asymmetric turn geometry: the user is a compact, recessed, right-aligned card;
            // Strand is a left-aligned slate card (max 78% of the list; prose hugs its text, code/diffs/tables span the full 78% flow); notes are dim local asides.
            delegate: Item {
                id: row
                required property string role
                required property string body
                required property bool pending
                required property string trail
                required property string mutations
                required property string attachments
                required property int index
                readonly property var attachmentList: (isUser && attachments.length > 0) ? JSON.parse(attachments) : []
                readonly property bool isUser: role === "user"
                // Turn hierarchy: the first row of a speaker group carries an identity header and a
                // wide gap above it (30px); rows continuing a turn sit tight (6px; block gaps inside an assistant flow are semantic).
                readonly property string prevRole: index > 0 ? transcript.get(index - 1).role : ""
                // A finished assistant turn with no text (e.g. empty upstream completion) gets a dim notice
                // instead of an empty card or an orphan speaker header.
                readonly property bool emptyTurn: role === "assistant" && !pending && body.trim().length === 0
                readonly property string emptyNotice: "No response returned by upstream model."
                readonly property bool showHeader: (isUser || role === "assistant") && !emptyTurn && prevRole !== role
                readonly property real headerHeight: showHeader ? 24 : 0
                readonly property real topGap: index === 0 ? 0 : (prevRole === role ? 6 : (role === "note" || prevRole === "note" ? 12 : 30))
                readonly property real bodyTop: topGap + headerHeight
                // Assistant answers flow as bubbles + canvas payloads; the thinking pill, user
                // cards and notes keep the single bubble.
                readonly property bool flowMode: role === "assistant" && !emptyTurn && !(pending && body.length === 0)
                width: list.width
                height: bodyTop + (flowMode ? flow.height : bubble.height)

                // Identity header: operator name + avatar (right) / STRAND + brand pip (left).
                Row {
                    id: identity
                    objectName: row.isUser ? "userIdentity" : "assistantIdentity"
                    visible: row.showHeader
                    y: row.topGap
                    height: row.headerHeight
                    spacing: 7
                    layoutDirection: row.isUser ? Qt.RightToLeft : Qt.LeftToRight
                    x: row.isUser ? row.width - width - bubble.edge : bubble.edge
                    Rectangle {
                        anchors.verticalCenter: parent.verticalCenter
                        width: 16
                        height: 16
                        radius: 8
                        color: row.isUser ? root.userRecess : "transparent"
                        border.color: row.isUser ? root.userBorder : Theme.assistantBubbleBorder
                        border.width: 1
                        Label {
                            visible: row.isUser
                            anchors.centerIn: parent
                            text: root.operatorName.charAt(0).toUpperCase()
                            color: root.dim
                            font.pixelSize: 9
                            font.weight: Font.DemiBold
                        }
                        Rectangle {
                            visible: !row.isUser
                            anchors.centerIn: parent
                            width: 6
                            height: 6
                            radius: 3
                            color: Theme.brandAccent
                            opacity: 0.85
                        }
                    }
                    Label {
                        anchors.verticalCenter: parent.verticalCenter
                        text: row.isUser ? root.operatorName.toUpperCase() : "STRAND"
                        color: row.isUser ? root.dim : Theme.brandAccent
                        opacity: row.isUser ? 1.0 : 0.85
                        font.pixelSize: 11
                        font.weight: Font.DemiBold
                        font.letterSpacing: 1.6
                    }
                }

                Item {
                    id: bubble
                    objectName: "bubble"
                    visible: !row.flowMode
                    readonly property bool isNote: row.role === "note" || row.emptyTurn
                    // One-way geometry: bubble.width derives only from row.width and text metrics,
                    // never from `content` (which wraps to bubble.width), so there are no layout loops.
                    readonly property bool isThinking: row.pending && row.body.length === 0
                    readonly property bool isAssistant: row.role === "assistant"
                    readonly property bool boxed: row.isUser || (isAssistant && !row.emptyTurn)
                    readonly property real hPad: boxed ? Theme.bodyPixelSize : 0
                    readonly property real vPad: boxed ? Math.round(Theme.bodyPixelSize * 0.7) : 2
                    readonly property real edge: Math.round(Theme.bodyPixelSize * 8 / 7)
                    readonly property real maxWidth: row.isUser ? row.width * 0.72
                        : (isAssistant ? Math.min(list.width * Theme.maxBubbleCeilingProportion, row.width - 2 * edge) : row.width - 2 * edge)
                    TextMetrics {
                        id: textMetrics
                        font.pixelSize: Theme.bodyPixelSize
                        text: (bubble.isThinking ? "\u2026" : (row.emptyTurn ? row.emptyNotice : row.body))
                    }
                    readonly property real naturalWidth: (isThinking ? 24 : Math.ceil(textMetrics.advanceWidth)) + 2 * hPad + 2
                    x: row.isUser ? row.width - width - edge : edge
                    y: row.bodyTop
                    // Notes use the full column; user cards and the assistant thinking pill shrink to fit;
                    // assistant answers fill their bounded card width.
                    width: (row.isUser && row.attachmentList.length > 0) ? Math.max(0, maxWidth) : (row.isUser || (isAssistant && isThinking)) ? Math.min(maxWidth, naturalWidth) : Math.max(0, maxWidth)
                    height: content.implicitHeight + 2 * vPad

                    Rectangle {
                        anchors.fill: parent
                        visible: bubble.boxed
                        radius: Theme.bubbleRadius
                        color: row.isUser ? root.userRecess : root.assistantSurface
                        border.color: row.isUser ? root.userBorder : Theme.assistantBubbleBorder
                        border.width: 1
                    }

                    Column {
                        id: content
                        objectName: "content"
                        x: bubble.hPad
                        y: bubble.vPad
                        width: bubble.width - 2 * bubble.hPad
                        spacing: 8

                        // Attachment capsules (user turns): thumbnail for local images, icon + name otherwise.
                        Flow {
                            id: attachmentRow
                            objectName: "attachmentRow"
                            visible: row.attachmentList.length > 0
                            width: parent.width
                            height: visible ? implicitHeight : 0
                            spacing: 6
                            Repeater {
                                model: row.attachmentList
                                delegate: Rectangle {
                                    id: capsule
                                    required property var modelData
                                    objectName: "attachmentCapsule"
                                    readonly property bool showThumb: modelData.is_image === true && thumb.status === Image.Ready
                                    height: showThumb ? 80 : 24
                                    width: Math.min(attachmentRow.width, capsuleLabel.implicitWidth + (showThumb ? 126 : 36))
                                    radius: showThumb ? 8 : 12
                                    color: "transparent"
                                    border.color: root.codeBorder
                                    border.width: 1
                                    Image {
                                        id: thumb
                                        objectName: "attachmentThumb"
                                        visible: capsule.showThumb
                                        x: 4
                                        y: 4
                                        width: 120
                                        height: 72
                                        fillMode: Image.PreserveAspectFit
                                        asynchronous: true
                                        cache: false
                                        source: capsule.modelData.is_image === true ? "file://" + capsule.modelData.path : ""
                                        sourceSize.width: 120
                                        sourceSize.height: 80
                                    }
                                    Label {
                                        id: capsuleLabel
                                        objectName: "attachmentLabel"
                                        anchors.left: parent.left
                                        anchors.leftMargin: capsule.showThumb ? 130 : 10
                                        anchors.right: parent.right
                                        anchors.rightMargin: 10
                                        anchors.verticalCenter: parent.verticalCenter
                                        text: (capsule.showThumb ? "" : "\uD83D\uDCC4 ") + capsule.modelData.name
                                        elide: Text.ElideMiddle
                                        maximumLineCount: 1
                                        color: root.dim
                                        font.family: Theme.monoFontFamily
                                        font.pixelSize: 11
                                    }
                                }
                            }
                        }

                        // User text and local notes are plain text.
                        TextEdit {
                            id: plain
                            visible: row.isUser || bubble.isNote
                            width: visible ? parent.width : 0
                            height: visible ? implicitHeight : 0
                            readOnly: true
                            selectByMouse: true
                            wrapMode: TextEdit.Wrap
                            textFormat: TextEdit.PlainText
                            text: row.emptyTurn ? row.emptyNotice : row.body
                            color: bubble.isNote ? root.dim : root.textColor
                            font.family: Theme.userFontFamily
                            font.italic: bubble.isNote
                            selectionColor: root.accent
                            font.pixelSize: Theme.bodyPixelSize
                        }

                        // Live thinking placeholder while awaiting the first token.
                        ConduitGlyph {
                            objectName: "thinkingGlyph"
                            visible: bubble.isThinking
                            width: visible ? 24 : 0
                            height: visible ? 24 : 0
                        }
                    }
                }

                // Hybrid assistant layout: prose in hugging bubbles; fences, tables and
                // structured data break out onto the recessed canvas.
                Column {
                    id: flow
                    objectName: "assistantFlow"
                    visible: row.flowMode
                    x: bubble.edge
                    y: row.bodyTop
                    width: Math.max(0, bubble.maxWidth)
                    spacing: 6

                    // Context-delta whisper: single-line `traversed A • B • Rule` pill.
                    Rectangle {
                        id: whisper
                        objectName: "whisper"
                        visible: row.role === "assistant" && row.trail.length > 0
                        height: visible ? 20 : 0
                        width: visible ? Math.min(parent.width, whisperText.implicitWidth + 20) : 0
                        radius: 10
                        color: "transparent"
                        border.color: root.codeBorder
                        border.width: 1
                        Label {
                            id: whisperText
                            anchors.left: parent.left
                            anchors.right: parent.right
                            anchors.margins: 10
                            anchors.verticalCenter: parent.verticalCenter
                            text: "traversed " + row.trail
                            elide: Text.ElideRight
                            maximumLineCount: 1
                            color: root.dim
                            opacity: 0.8
                            font.family: Theme.monoFontFamily
                            font.pixelSize: 10
                        }
                    }

                    // Ring-1 mutation pills: `[ op path ] [ Undo ]`, unboxed slate, one per file change.
                    Flow {
                        id: mutationRow
                        objectName: "mutationRow"
                        visible: row.role === "assistant" && mutationRepeater.count > 0
                        width: parent.width
                        spacing: 6
                        Repeater {
                            id: mutationRepeater
                            model: !bridge || row.role !== "assistant" || row.mutations.length === 0 ? [] : bridge.mutationRecords(row.mutations)
                            delegate: Row {
                                id: mutationPill
                                required property var modelData
                                readonly property string op: modelData.op
                                readonly property bool reverted: bridge ? bridge.revertedBackups.indexOf(modelData.backup_id) >= 0 : false
                                readonly property var glyphs: ({ created: "\uD83D\uDCC4 Created", modified: "\uD83D\uDCDD Modified", patched: "\u2702 Patched", moved: "\uD83D\uDCE6 Moved", removed: "\uD83D\uDDD1 Removed" })
                                spacing: 4
                                Rectangle {
                                    objectName: "mutationLabel"
                                    height: 22
                                    width: Math.min(mutationRow.width - undoPill.width - 4, pathLabel.implicitWidth + 20)
                                    radius: 11
                                    color: Theme.surfaceFaint
                                    border.color: root.codeBorder
                                    border.width: 1
                                    Label {
                                        id: pathLabel
                                        anchors.left: parent.left
                                        anchors.right: parent.right
                                        anchors.margins: 10
                                        anchors.verticalCenter: parent.verticalCenter
                                        text: mutationPill.glyphs[mutationPill.op] + ": " + mutationPill.modelData.path
                                        elide: Text.ElideMiddle
                                        maximumLineCount: 1
                                        color: root.dim
                                        font.family: Theme.monoFontFamily
                                        font.pixelSize: 10
                                    }
                                }
                                Rectangle {
                                    id: undoPill
                                    objectName: "undoPill"
                                    height: 22
                                    width: undoLabel.implicitWidth + 20
                                    radius: 11
                                    color: undoArea.containsMouse && !mutationPill.reverted ? Theme.controlHover : Theme.surfaceFaint
                                    border.color: root.codeBorder
                                    border.width: 1
                                    Label {
                                        id: undoLabel
                                        anchors.centerIn: parent
                                        text: mutationPill.reverted ? "\u21BA Reverted" : "\u21B6 Undo"
                                        color: mutationPill.reverted ? root.dim : root.textColor
                                        opacity: mutationPill.reverted ? 0.6 : 1.0
                                        font.family: Theme.monoFontFamily
                                        font.pixelSize: 10
                                    }
                                    MouseArea {
                                        id: undoArea
                                        anchors.fill: parent
                                        hoverEnabled: true
                                        enabled: !mutationPill.reverted
                                        cursorShape: enabled ? Qt.PointingHandCursor : Qt.ArrowCursor
                                        onClicked: if (bridge) bridge.revertBackup(mutationPill.modelData.backup_id)
                                    }
                                }
                            }
                        }
                    }

                    // Semantic intra-turn gaps (the Column spacing of 6 is the floor): prose after
                    // prose stays tight (8), a pivot/volley block gets 18, and a hop to or from a
                    // technical canvas card gets 14.
                    Repeater {
                        id: blockRepeater
                        property var items: !bridge || !row.flowMode ? [] : bridge.blocks(row.body)
                        model: items
                        delegate: Item {
                            id: blockSlot
                            required property var modelData
                            required property int index
                            readonly property var prev: index > 0 ? blockRepeater.items[index - 1] : null
                            readonly property real desiredGap: prev === null ? 6
                                : (modelData.is_pivot ? 18
                                : (modelData.kind !== "prose" || prev.kind !== "prose" ? 14 : 8))
                            readonly property real extraGap: Math.max(0, desiredGap - flow.spacing)
                            width: flow.width
                            height: extraGap + blockLoader.height
                            Loader {
                                id: blockLoader
                                y: blockSlot.extraGap
                                width: blockSlot.width
                                sourceComponent: blockSlot.modelData.type === "prose" ? proseBubble : artifactPlate
                                property var segment: blockSlot.modelData
                            }
                        }
                    }
                }
            }
        }

        // Floating input dock: transparent footer, so the canvas flows to the window edge.
        Item {
            id: footer
            objectName: "inputFooter"
            Layout.fillWidth: true
            Layout.preferredHeight: dock.height + 8 + 36
            // Fully transparent: no shelf, divider or two-tone bar.

            Rectangle {
                id: dock
                objectName: "inputDock"
                readonly property real verticalPadding: input.topPadding + input.bottomPadding
                anchors.horizontalCenter: parent.horizontalCenter
                anchors.top: parent.top
                anchors.topMargin: 8
                // Fixed reading measure: never reacts to typed text.
                width: Math.max(0, Math.min(parent.width - Theme.dockMargin, Theme.dockMaxWidth))
                // Tracks the wrapped text height: one line (44) up to 180, then scrolls inside.
                height: Math.min(Math.max(input.contentHeight + verticalPadding, 44), 180)
                radius: 14
                // First-run: hidden and inert until setup completes, then fades in.
                visible: bridge ? bridge.isConfigured : false
                enabled: bridge ? (bridge.isConfigured && !bridge.busy) : false
                opacity: visible ? 1 : 0
                Behavior on opacity { NumberAnimation { duration: 220; easing.type: Easing.OutQuad } }
                color: Theme.dockSurface
                border.width: 1
                border.color: windowDropArea.containsDrag ? Theme.dockDropBorder
                              : (input.activeFocus ? Theme.brandAccent : Theme.dockBorder)
                Behavior on height { NumberAnimation { duration: 90; easing.type: Easing.OutQuad } }

                Flickable {
                    id: inputFlick
                    anchors.fill: parent
                    anchors.margins: 1
                    contentWidth: width
                    contentHeight: input.contentHeight + dock.verticalPadding
                    clip: true
                    interactive: contentHeight > height
                    boundsBehavior: Flickable.StopAtBounds

                    TextArea.flickable: TextArea {
                        id: input
                        objectName: "messageInput"
                        placeholderText: "Message Strand..."
                        placeholderTextColor: Theme.placeholderText
                        color: root.textColor
                        wrapMode: TextArea.Wrap
                        font.pixelSize: 14
                        // Fixed alignment + padding: the placeholder inherits these, so the
                        // text baseline never moves on focus/blur/typing.
                        verticalAlignment: Text.AlignTop
                        topPadding: 12
                        bottomPadding: 12
                        leftPadding: 38
                        // Reserve room for the model watermark only while it is shown (empty input);
                        // once typing starts the full dock width is available, so no phantom wall
                        // forces a premature wrap (BUG-UI-001).
                        rightPadding: text.length > 0 ? 14 : modelWatermark.width + 20
                        enabled: bridge ? (bridge.isConfigured && !bridge.busy) : false
                        focus: false
                        activeFocusOnTab: bridge ? bridge.isConfigured : false
                        onTextChanged: {
                            if (text.length === 0) root.browsingHistory = false
                            root.commandsDismissed = false
                            root.commandIndex = 0
                        }
                        background: null

                        Keys.onPressed: function(event) {
                            if (event.matches(StandardKey.Paste) && root.pasteImage()) {
                                event.accepted = true
                            } else if (event.key === Qt.Key_Up && root.moveCommand(-1)) {
                                event.accepted = true
                            } else if (event.key === Qt.Key_Down && root.moveCommand(1)) {
                                event.accepted = true
                            } else if (event.key === Qt.Key_Tab && root.acceptCommand(false)) {
                                event.accepted = true
                            } else if ((event.key === Qt.Key_Return || event.key === Qt.Key_Enter)
                                    && !(event.modifiers & Qt.ShiftModifier) && root.acceptCommand(true)) {
                                event.accepted = true
                            } else if (event.key === Qt.Key_Up && root.historyStep(true)) {
                                event.accepted = true
                            } else if (event.key === Qt.Key_Down && root.historyStep(false)) {
                                event.accepted = true
                            } else if ((event.key === Qt.Key_Return || event.key === Qt.Key_Enter)
                                    && !(event.modifiers & Qt.ShiftModifier)) {
                                event.accepted = true
                                root.send()
                            }
                        }
                    }
                    // Only exists once the text outgrows the 180px dock ceiling; never on hover
                    // over a single-line/empty input.
                    ScrollBar.vertical: ScrollBar {
                        policy: inputFlick.contentHeight > 180 ? ScrollBar.AsNeeded : ScrollBar.AlwaysOff
                        visible: inputFlick.contentHeight > 180
                    }
                    ScrollBar.horizontal: ScrollBar {
                        policy: ScrollBar.AlwaysOff
                        visible: false
                    }
                }

                // Minimal `+` file picker (fixed geometry: never affects dock height or wrap, BUG-UI-001).
                Label {
                    id: attachButton
                    objectName: "attachButton"
                    x: 12
                    y: 12
                    width: 20
                    height: 20
                    horizontalAlignment: Text.AlignHCenter
                    verticalAlignment: Text.AlignVCenter
                    text: "+"
                    color: attachMouse.containsMouse ? Theme.brandAccent : Theme.subtleText
                    font.pixelSize: 18
                    MouseArea {
                        id: attachMouse
                        objectName: "attachMouse"
                        anchors.fill: parent
                        hoverEnabled: true
                        cursorShape: Qt.PointingHandCursor
                        onClicked: root.openAttachPicker()
                    }
                }

                Label {
                    id: modelWatermark
                    objectName: "modelWatermark"
                    anchors.right: parent.right
                    anchors.rightMargin: 14
                    // Share the first-line text baseline with the input/placeholder (the label is
                    // only visible while the input is empty, i.e. a single unscrolled line).
                    y: inputFlick.y + input.baselineOffset - baselineOffset
                    text: bridge ? bridge.modelName : "gemini-3.6-flash"
                    color: Theme.watermarkText
                    font.family: Theme.uiFontFamily
                    font.pointSize: 9.5
                    font.weight: Font.Normal
                    visible: opacity > 0
                    opacity: input.text.length === 0 ? 1 : 0
                    Behavior on opacity { NumberAnimation { duration: 120 } }
                }
            }

            // Slash-command autocomplete: floats above the dock, never resizes it.
            Rectangle {
                id: commandPopover
                objectName: "commandPopover"
                anchors.left: dock.left
                anchors.bottom: dock.top
                anchors.bottomMargin: 6
                width: dock.width
                height: commandColumn.implicitHeight + 8
                radius: 10
                z: 20
                visible: root.commandPopupOpen
                color: Theme.dockSurface
                border.width: 1
                border.color: Theme.dockBorder
                Column {
                    id: commandColumn
                    anchors.fill: parent
                    anchors.margins: 4
                    Repeater {
                        model: root.commandMatches
                        delegate: Rectangle {
                            objectName: "commandRow"
                            width: commandColumn.width
                            height: 26
                            radius: 6
                            color: index === root.commandIndex ? Theme.controlHover : "transparent"
                            Label {
                                id: syntaxLabel
                                anchors.left: parent.left
                                anchors.leftMargin: 8
                                anchors.verticalCenter: parent.verticalCenter
                                text: modelData.syntax
                                color: index === root.commandIndex ? Theme.brandAccent : root.textColor
                                font.family: Theme.monoFontFamily
                                font.pixelSize: 12
                            }
                            Label {
                                anchors.left: syntaxLabel.right
                                anchors.leftMargin: 12
                                anchors.right: parent.right
                                anchors.rightMargin: 8
                                anchors.verticalCenter: parent.verticalCenter
                                text: modelData.summary
                                color: Theme.textFaint
                                elide: Text.ElideRight
                                font.pixelSize: 11
                            }
                            MouseArea {
                                anchors.fill: parent
                                hoverEnabled: true
                                cursorShape: Qt.PointingHandCursor
                                onEntered: root.commandIndex = index
                                onClicked: root.acceptCommand(true)
                            }
                        }
                    }
                }
            }

            // Attached-file chips and drop warning float above the dock (never resize it).
            Row {
                id: chipRow
                objectName: "attachedChips"
                anchors.left: dock.left
                anchors.bottom: dock.top
                anchors.bottomMargin: 6
                width: dock.width
                spacing: 6
                visible: attachedFiles.count > 0 || dropWarning.visible
                Repeater {
                    model: attachedFiles
                    delegate: Rectangle {
                        height: 24
                        width: chipLabel.implicitWidth + closeLabel.implicitWidth + 22
                        radius: 12
                        color: Theme.chipSurface
                        border.width: 1
                        border.color: Theme.chipBorder
                        Label {
                            id: chipLabel
                            anchors.left: parent.left
                            anchors.leftMargin: 10
                            anchors.verticalCenter: parent.verticalCenter
                            text: (model.isImage ? "\uD83D\uDDBC " : "\uD83D\uDCC4 ") + model.name + " \u2022 " + root.formatTokens(model.tokens)
                            color: model.tokens > 50000 ? Theme.distillationAccent : Theme.textFaint
                            font.family: Theme.monoFontFamily
                            font.pixelSize: 11
                        }
                        Label {
                            id: closeLabel
                            anchors.right: parent.right
                            anchors.rightMargin: 8
                            anchors.verticalCenter: parent.verticalCenter
                            text: "\u2715"
                            color: closeMouse.containsMouse ? root.textColor : Theme.textFaint
                            font.pixelSize: 11
                            MouseArea {
                                id: closeMouse
                                objectName: "chipRemove"
                                anchors.fill: parent
                                anchors.margins: -4
                                hoverEnabled: true
                                cursorShape: Qt.PointingHandCursor
                                onClicked: attachedFiles.remove(index)
                            }
                        }
                    }
                }
                Label {
                    id: dropWarning
                    objectName: "dropWarning"
                    visible: false
                    anchors.verticalCenter: undefined
                    text: "Path outside workspace roots"
                    color: Theme.distillationAccent
                    font.pixelSize: 11
                }
            }
            Timer {
                id: dropWarningTimer
                interval: 2000
                onTriggered: dropWarning.visible = false
            }

            // Corner controls: bottom-right, below the dock, over the seamless background.
            Row {
                anchors.right: parent.right
                anchors.rightMargin: 14
                anchors.bottom: parent.bottom
                anchors.bottomMargin: 4
                spacing: 4
                opacity: 0.6
                Rectangle {
                    id: settingsButton
                    objectName: "settingsButton"
                    width: 26
                    height: 26
                    radius: 13
                    color: settingsButtonMouse.containsMouse ? Theme.controlHover : "transparent"
                    Behavior on color { ColorAnimation { duration: 120 } }
                    Label {
                        anchors.centerIn: parent
                        text: "\u2699\uFE0E"
                        color: root.dim
                        font.pixelSize: 14
                    }
                    MouseArea {
                        id: settingsButtonMouse
                        anchors.fill: parent
                        hoverEnabled: true
                        cursorShape: Qt.PointingHandCursor
                        onClicked: root.openSettings()
                    }
                    ToolTip.visible: settingsButtonMouse.containsMouse
                    ToolTip.text: "Settings"
                }
            }
        }
    }

    }

    Connections {
        target: bridge
        function onAvailableModelsChanged() { root.applyWelcomeModels() }
    }

    FileDialog {
        id: attachDialog
        objectName: "attachDialog"
        title: "Attach files"
        fileMode: FileDialog.OpenFiles
        onAccepted: root.attachDropped(selectedFiles)
    }

    // Window-wide drop target below the modals; DropArea never consumes mouse or wheel events.
    DropArea {
        id: windowDropArea
        objectName: "windowDropArea"
        anchors.fill: parent
        z: 50
        keys: ["text/uri-list"]
        enabled: !root.settingsOpen
        onDropped: function(drop) {
            if (drop.hasUrls)
                root.attachDropped(drop.urls)
        }
    }

    Rectangle {
        id: dropIndicator
        objectName: "dropIndicator"
        anchors.fill: parent
        z: 51
        visible: windowDropArea.containsDrag
        color: Theme.dropOverlayFill
        border.color: Theme.dropOverlayBorder
        border.width: 3
        Rectangle {
            anchors.centerIn: parent
            width: dropIndicatorLabel.implicitWidth + 40
            height: 36
            radius: 18
            color: Theme.dropBadgeSurface
            border.color: Theme.dropBadgeBorder
            border.width: 1
            Label {
                id: dropIndicatorLabel
                anchors.centerIn: parent
                text: "Drop files to attach"
                color: Theme.brandAccent
                font.pixelSize: 13
            }
        }
    }

    // First-run setup wizard (WelcomeWizard.qml): this window owns the state, the wizard renders it.
    WelcomeWizard {
        id: welcomeCard
        active: root.welcomeActive
        step: root.wizardStep
        presets: root.welcomePresets
        preset: root.welcomePreset
        models: root.welcomeModels
        probed: root.welcomeProbed
        errorText: root.welcomeError
        modelName: root.welcomeModel
        operatorName: root.wizardName
        telemetry: root.wizardTelemetry
        roots: root.wizardRoots
        onNextRequested: root.wizardNext()
        onBackRequested: root.wizardBack()
        onFinishRequested: root.finishSetup()
        onProviderSelected: function(index) { root.selectWelcomeProvider(index) }
        onModelChosen: function(name) { root.welcomeModel = name }
        onNameEdited: function(value) { root.wizardName = value }
        onTelemetryToggled: function(value) { root.wizardTelemetry = value }
        onRootAdded: function(path) { root.addWizardRoot(path) }
        onRootRemoved: function(index) { root.removeWizardRoot(index) }
        onProbeDue: root.probeWelcomeModels()
    }

    // Settings modal: dim backdrop (click to dismiss) beneath a centered card stack.
    MouseArea {
        id: settingsBackdrop
        objectName: "settingsBackdrop"
        anchors.fill: parent
        z: 105
        enabled: root.settingsOpen
        visible: root.settingsOpen
        onClicked: root.closeSettings()
        Rectangle { anchors.fill: parent; color: Theme.overlayBackdrop }
    }

    SettingsModal {
        id: settingsModal
        open: root.settingsOpen
        suppressed: root.welcomeActive
        currentTab: root.settingsTab
        decayHorizon: root.decayHorizon
        onTabSelected: function(index) { root.selectSettingsTab(index) }
        onCloseRequested: root.closeSettings()
        onHorizonSelected: function(name) { root.selectHorizon(name) }
        onAppearanceSelected: function(key, value) { root.selectAppearance(key, value) }
        onUpstreamProbeDue: root.probeUpstream()
    }

    Rectangle {
        anchors.fill: parent
        color: "transparent"
        border.color: root.border
        border.width: 1
    }

    Component.onCompleted: {
        if (bridge)
            applyAppearance(bridge.getConfig())
        input.forceActiveFocus()
    }
}
