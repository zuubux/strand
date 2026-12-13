import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

// STRAND CALIBRATION, Calibration tab: stance, privacy, decay, theme, upstream routing, local weaver.
RowLayout {
    id: cal
    // Driven by the settings modal; persistence goes straight through the bridge.
    property string decayHorizon: "permanent"
    property bool settingsOpen: false
    property string routingMessage: ""
    property string extractorMessage: ""
    property bool extractorOk: false
    property alias upstreamUrl: upstreamUrlEdit.text
    property alias upstreamDesired: upstreamModelBox.desired
    property alias upstreamModelText: upstreamModelBox.editText
    property alias apiKeyText: apiKeyEdit.text
    property alias apiKeyPlaceholder: apiKeyEdit.placeholderText
    property alias extractorUrl: extractorUrlEdit.text
    property alias extractorModelText: extractorModelBox.editText
    property alias redactChecked: redactBox.checked
    signal horizonSelected(string name)
    signal appearanceSelected(string key, string value)
    signal upstreamProbeDue()
    Layout.fillWidth: true
    Layout.fillHeight: true
    spacing: 12

    // Column 1: identity, persona & privacy
    ColumnLayout {
        Layout.fillWidth: true
        Layout.preferredWidth: 1
        Layout.fillHeight: true
        spacing: 12

        // Panel A: active stance (read-only mirror of learned directives)
        Rectangle {
            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.minimumHeight: 110
            radius: 10
            color: Theme.surfaceRecessed
            border.color: Theme.subtleBorder
            ColumnLayout {
                anchors.fill: parent
                anchors.margins: 14
                spacing: 6
                Label {
                    objectName: "stanceTitle"
                    text: "ACTIVE STANCE"
                    color: Theme.textPrimary
                    font.family: Theme.uiFontFamily
                    font.pixelSize: 12
                    font.bold: true
                    font.letterSpacing: 1.0
                }
                Label {
                    Layout.fillWidth: true
                    text: "Learned interaction style and behavioral guardrails."
                    wrapMode: Text.WordWrap
                    color: Theme.textDim
                    opacity: 0.8
                    font.family: Theme.uiFontFamily
                    font.pixelSize: 11
                }
                Flow {
                    id: stanceList
                    objectName: "stanceList"
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    Layout.topMargin: 6
                    spacing: 6
                    clip: true
                    visible: (bridge ? bridge.activeStanceNodes : []).length > 0
                    Repeater {
                        model: (bridge ? bridge.activeStanceNodes : [])
                        delegate: Rectangle {
                            id: stancePill
                            objectName: "stancePill"
                            readonly property bool explicitKind: modelData.kind === "explicit"
                            readonly property string fullSummary: modelData.summary
                            implicitWidth: Math.min(pillLabel.implicitWidth + 20, stanceList.width)
                            implicitHeight: pillLabel.implicitHeight + 8
                            radius: 11
                            color: explicitKind ? Qt.rgba(245 / 255, 158 / 255, 11 / 255, 0.14) : Qt.rgba(56 / 255, 189 / 255, 248 / 255, 0.14)
                            border.width: 1
                            border.color: explicitKind ? Qt.rgba(245 / 255, 158 / 255, 11 / 255, 0.28) : Qt.rgba(56 / 255, 189 / 255, 248 / 255, 0.28)
                            Label {
                                id: pillLabel
                                objectName: "stancePillLabel"
                                anchors.centerIn: parent
                                width: parent.width - 20
                                horizontalAlignment: Text.AlignHCenter
                                elide: Text.ElideRight
                                text: modelData.label
                                color: stancePill.explicitKind ? "#f59e0b" : "#38bdf8"
                                font.family: Theme.uiFontFamily
                                font.pixelSize: 11
                                font.weight: Font.Medium
                            }
                            HoverHandler {
                                id: pillHover
                            }
                            ToolTip.visible: pillHover.hovered && modelData.summary !== modelData.label
                            ToolTip.delay: 300
                            ToolTip.text: modelData.summary
                        }
                    }
                }
                Label {
                    id: stancePlaceholder
                    objectName: "stancePlaceholder"
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    Layout.topMargin: 6
                    visible: (bridge ? bridge.activeStanceNodes : []).length === 0
                    text: "Adapting to your workflow. Standing directives and stylistic preferences will appear here as Strand learns your habits."
                    wrapMode: Text.WordWrap
                    color: Theme.textDim
                    font.family: Theme.uiFontFamily
                    font.pixelSize: 12
                    font.italic: true
                    lineHeight: 1.25
                }
            }
        }

        // Panel B: memory & privacy invariants
        Rectangle {
            Layout.fillWidth: true
            Layout.preferredHeight: privacyColumn.implicitHeight + 28
            radius: 10
            color: Theme.surfaceRecessed
            border.color: Theme.subtleBorder
            ColumnLayout {
                id: privacyColumn
                anchors.left: parent.left
                anchors.right: parent.right
                anchors.top: parent.top
                anchors.margins: 14
                spacing: 2
                Label {
                    text: "FIBER RETENTION & BOUNDARIES"
                    color: Theme.textPrimary
                    font.family: Theme.uiFontFamily
                    font.pixelSize: 12
                    font.bold: true
                    font.letterSpacing: 1.0
                }
                CompactCheckBox {
                    id: redactBox
                    objectName: "redactBox"
                    Layout.topMargin: 6
                    text: "Thread Secret Redaction"
                    onToggled: bridge.saveConfig({ redact_secrets: checked })
                }
                ConsequenceLabel {
                    active: redactBox.checked
                    warnUnchecked: true
                    checkedText: "Scrub API keys, passwords, and tokens before sending prompts."
                    uncheckedText: "Warning: Credentials and tokens are stored raw and may reach external models."
                }
                CompactCheckBox {
                    id: webSearchBox
                    objectName: "webSearchBox"
                    Layout.topMargin: 4
                    text: "Ground with Live Web Search"
                    checked: bridge.webSearchEnabled
                    onToggled: bridge.setWebSearchEnabled(checked)
                }
                Label {
                    Layout.fillWidth: true
                    Layout.leftMargin: 24
                    text: "Allow models to consult a local web search tool (DuckDuckGo) for real-time facts. Increases latency; search snippets are never saved to memory."
                    wrapMode: Text.WordWrap
                    color: Theme.textDim
                    font.family: Theme.uiFontFamily
                    font.pixelSize: 11
                }
                Label {
                    Layout.topMargin: 16
                    text: "FIBER DECAY"
                    color: Theme.textDim
                    font.family: Theme.uiFontFamily
                    font.pixelSize: 11
                    font.capitalization: Font.AllUppercase
                    font.letterSpacing: 1.0
                }
                RowLayout {
                    objectName: "decayHorizon"
                    Layout.fillWidth: true
                    Layout.topMargin: 2
                    spacing: 6
                    SegmentButton {
                        objectName: "horizonSprint"
                        text: "Sprint"
                        selected: cal.decayHorizon === "sprint"
                        onClicked: cal.horizonSelected("sprint")
                    }
                    SegmentButton {
                        objectName: "horizonBalanced"
                        text: "Balanced"
                        selected: cal.decayHorizon === "balanced"
                        onClicked: cal.horizonSelected("balanced")
                    }
                    SegmentButton {
                        objectName: "horizonPermanent"
                        text: "Permanent"
                        selected: cal.decayHorizon === "permanent"
                        onClicked: cal.horizonSelected("permanent")
                    }
                }
                Label {
                    objectName: "horizonWhisper"
                    Layout.fillWidth: true
                    Layout.topMargin: 8
                    Layout.minimumHeight: 30
                    wrapMode: Text.WordWrap
                    color: Theme.textDim
                    font.family: Theme.uiFontFamily
                    font.pixelSize: 11
                    text: cal.decayHorizon === "sprint" ? "Fast-moving work: unreferenced strands drop from active recall after ~2–3 weeks."
                        : (cal.decayHorizon === "balanced" ? "Standard working memory: unreferenced strands fade from active recall after ~2–3 months unless mentioned."
                        : "Static archive: time is paused and all strands keep their baseline weight indefinitely.")
                }
            }
        }

        // Panel C: compact theme plate
        Rectangle {
            id: themeCard
            objectName: "themeCard"
            Layout.fillWidth: true
            Layout.preferredHeight: themeColumn.implicitHeight + 28
            radius: 10
            color: Theme.surfaceRecessed
            border.color: Theme.subtleBorder
            ColumnLayout {
                id: themeColumn
                anchors.left: parent.left
                anchors.right: parent.right
                anchors.top: parent.top
                anchors.margins: 14
                spacing: 2
                Label {
                    text: "THEME"
                    color: Theme.textPrimary
                    font.family: Theme.uiFontFamily
                    font.pixelSize: 12
                    font.bold: true
                    font.capitalization: Font.AllUppercase
                    font.letterSpacing: 1.0
                }
                RowLayout {
                    objectName: "themeSelector"
                    Layout.fillWidth: true
                    Layout.topMargin: 6
                    spacing: 6
                    SegmentButton {
                        objectName: "themeObsidian"
                        text: "Obsidian"
                        selected: Theme.uiTheme === "obsidian"
                        onClicked: cal.appearanceSelected("ui_theme", "obsidian")
                    }
                    SegmentButton {
                        objectName: "themeGraphite"
                        text: "Graphite"
                        selected: Theme.uiTheme === "graphite"
                        onClicked: cal.appearanceSelected("ui_theme", "graphite")
                    }
                    SegmentButton {
                        objectName: "themeDaylight"
                        text: "Daylight"
                        selected: Theme.uiTheme === "daylight"
                        onClicked: cal.appearanceSelected("ui_theme", "daylight")
                    }
                }
            }
        }
    }

    // Column 2: upstream routing & local extractor
    ColumnLayout {
        Layout.fillWidth: true
        Layout.preferredWidth: 1
        Layout.fillHeight: true
        spacing: 12

        // Panel A: upstream frontier routing
        Rectangle {
            Layout.fillWidth: true
            Layout.fillHeight: true
            radius: 10
            color: Theme.surfaceRecessed
            border.color: Theme.subtleBorder
            ColumnLayout {
                anchors.fill: parent
                anchors.margins: 14
                spacing: 4
                Label {
                    text: "UPSTREAM ROUTING"
                    color: Theme.textPrimary
                    font.family: Theme.uiFontFamily
                    font.pixelSize: 12
                    font.bold: true
                    font.letterSpacing: 1.0
                }
                Label {
                    Layout.topMargin: 4
                    text: "API ENDPOINT URL"
                    color: Theme.textDim
                    font.family: Theme.uiFontFamily
                    font.pixelSize: 11
                    font.letterSpacing: 0.5
                }
                TextField {
                    id: upstreamUrlEdit
                    objectName: "upstreamUrlEdit"
                    Layout.fillWidth: true
                    placeholderText: "https://generativelanguage.googleapis.com/v1beta/openai"
                    color: Theme.textPrimary
                    selectionColor: Theme.actionAccent
                    font.family: Theme.monoFontFamily
                    font.pixelSize: 12
                    leftPadding: 10
                    rightPadding: 10
                    background: Rectangle { radius: Theme.controlRadius; color: Theme.fieldBackground; border.color: Theme.canvasBorder; border.width: 1 }
                    onTextEdited: upstreamProbeTimer.restart()
                }
                Label {
                    Layout.topMargin: 4
                    text: "UPSTREAM API KEY"
                    color: Theme.textDim
                    font.family: Theme.uiFontFamily
                    font.pixelSize: 11
                    font.letterSpacing: 0.5
                }
                TextField {
                    id: apiKeyEdit
                    objectName: "apiKeyEdit"
                    Layout.fillWidth: true
                    echoMode: TextInput.Password
                    placeholderText: "Enter upstream API key..."
                    color: Theme.textPrimary
                    selectionColor: Theme.actionAccent
                    font.family: Theme.monoFontFamily
                    font.pixelSize: 12
                    leftPadding: 10
                    rightPadding: 10
                    background: Rectangle { radius: Theme.controlRadius; color: Theme.fieldBackground; border.color: Theme.canvasBorder; border.width: 1 }
                    onTextEdited: if (text.length >= 20) upstreamProbeTimer.restart()
                }
                Label {
                    Layout.topMargin: 4
                    text: "DEFAULT MODEL"
                    color: Theme.textDim
                    font.family: Theme.uiFontFamily
                    font.pixelSize: 11
                    font.letterSpacing: 0.5
                }
                ComboBox {
                    id: upstreamModelBox
                    objectName: "upstreamModelBox"
                    Layout.fillWidth: true
                    editable: true
                    model: (bridge ? bridge.availableUpstreamModels : [])
                    font.family: Theme.monoFontFamily
                    font.pixelSize: 12
                    property string desired: ""
                    // Free typing stays possible for custom models or when offline.
                    onActivated: desired = currentText
                    onEditTextChanged: if (activeFocus) desired = editText
                    function applyDetected() {
                        var list = (bridge ? bridge.availableUpstreamModels : [])
                        var keep = desired
                        if (list.length > 0) {
                            var i = keep ? list.indexOf(keep) : -1
                            currentIndex = i
                        }
                        editText = keep
                    }
                    Connections {
                        target: bridge
                        function onAvailableUpstreamModelsChanged() {
                            upstreamModelBox.applyDetected()
                        }
                    }
                }
                Label {
                    id: upstreamModelsStatus
                    objectName: "upstreamModelsStatus"
                    visible: text.length > 0
                    text: !bridge ? ""
                        : bridge.isProbingUpstreamModels ? "Probing upstream models..."
                        : bridge.upstreamProbeStatus === "success" && bridge.availableUpstreamModels.length > 0
                        ? "\u2713 Detected " + bridge.availableUpstreamModels.length + " upstream models"
                        : bridge.upstreamProbeStatus === "failed" || bridge.upstreamProbeStatus === "success"
                        ? "Could not auto-detect models (enter manually)"
                        : ""
                    color: (bridge && bridge.availableUpstreamModels.length > 0) ? Theme.successAccent : Theme.textDim
                    font.pixelSize: 11
                    Layout.fillWidth: true
                }
                Timer {
                    id: upstreamProbeTimer
                    interval: 400
                    repeat: false
                    onTriggered: cal.upstreamProbeDue()
                }
                Item { Layout.fillHeight: true }
                RowLayout {
                    Layout.fillWidth: true
                    spacing: 12
                    Label {
                        id: routingStatus
                        objectName: "routingStatus"
                        Layout.fillWidth: true
                        horizontalAlignment: Text.AlignRight
                        text: cal.routingMessage
                        color: cal.routingMessage === "Route spliced" ? Theme.successAccent : Theme.dangerAccent
                        font.pixelSize: 11
                    }
                    SleekButton {
                        objectName: "saveRouting"
                        text: "Save Routing"
                        onClicked: {
                            cal.routingMessage = bridge.saveConfig({
                                upstream_url: upstreamUrlEdit.text,
                                model_default: upstreamModelBox.editText.trim(),
                                upstream_api_key: apiKeyEdit.text
                            }) ? "Route spliced" : "Save failed"
                            apiKeyEdit.text = ""
                        }
                    }
                }
            }
        }

        // Panel C: local fiber weaver
        Rectangle {
            Layout.fillWidth: true
            Layout.preferredHeight: extractorColumn.implicitHeight + 28
            radius: 10
            color: Theme.surfaceRecessed
            border.color: Theme.subtleBorder
            ColumnLayout {
                id: extractorColumn
                anchors.left: parent.left
                anchors.right: parent.right
                anchors.top: parent.top
                anchors.margins: 14
                spacing: 4
                Label {
                    text: "LOCAL FIBER WEAVER"
                    color: Theme.textPrimary
                    font.family: Theme.uiFontFamily
                    font.pixelSize: 12
                    font.bold: true
                    font.letterSpacing: 1.0
                }
                Label {
                    Layout.topMargin: 4
                    text: "OLLAMA / LOCAL SLM ENDPOINT"
                    color: Theme.textDim
                    font.family: Theme.uiFontFamily
                    font.pixelSize: 11
                    font.letterSpacing: 0.5
                }
                Label {
                    Layout.fillWidth: true
                    text: "Local background SLM that weaves raw turns into relational strands."
                    wrapMode: Text.WordWrap
                    color: Theme.textDim
                    opacity: 0.8
                    font.family: Theme.uiFontFamily
                    font.pixelSize: 11
                }
                Label {
                    Layout.topMargin: 4
                    text: "ENDPOINT URL"
                    color: Theme.textDim
                    font.family: Theme.uiFontFamily
                    font.pixelSize: 11
                    font.letterSpacing: 0.5
                }
                TextField {
                    id: extractorUrlEdit
                    objectName: "extractorUrlEdit"
                    Layout.fillWidth: true
                    placeholderText: "http://127.0.0.1:11434/v1"
                    color: Theme.textPrimary
                    selectionColor: Theme.actionAccent
                    font.family: Theme.monoFontFamily
                    font.pixelSize: 12
                    leftPadding: 10
                    rightPadding: 10
                    background: Rectangle { radius: Theme.controlRadius; color: Theme.fieldBackground; border.color: Theme.canvasBorder; border.width: 1 }
                    // Saved on blur/Enter; Test Connection saves too.
                    onEditingFinished: bridge.saveConfig({ extractor_url: text })
                }
                Label {
                    Layout.topMargin: 4
                    text: "EXTRACTOR MODEL"
                    color: Theme.textDim
                    font.family: Theme.uiFontFamily
                    font.pixelSize: 11
                    font.letterSpacing: 0.5
                }
                ComboBox {
                    id: extractorModelBox
                    objectName: "extractorModelBox"
                    Layout.fillWidth: true
                    editable: true
                    model: (bridge ? bridge.availableExtractorModels : [])
                    font.family: Theme.monoFontFamily
                    font.pixelSize: 12
                    // Free typing stays possible for custom endpoints or when offline.
                    onActivated: bridge.saveConfig({ extractor_model: currentText })
                    onAccepted: bridge.saveConfig({ extractor_model: editText })
                    onActiveFocusChanged: if (!activeFocus && cal.settingsOpen) bridge.saveConfig({ extractor_model: editText })
                    function applyDetected() {
                        var list = (bridge ? bridge.availableExtractorModels : [])
                        if (list.length === 0)
                            return
                        var configured = bridge.getConfig().extractor_model
                        var i = configured ? list.indexOf(configured) : -1
                        if (i >= 0) {
                            currentIndex = i
                        } else if (!configured || configured.length === 0) {
                            currentIndex = 0
                        }
                        if (i >= 0 || !configured || configured.length === 0)
                            editText = list[currentIndex]
                        else
                            editText = configured
                    }
                    Connections {
                        target: bridge
                        function onAvailableExtractorModelsChanged() {
                            extractorModelBox.applyDetected()
                        }
                    }
                }
                Label {
                    objectName: "extractorModelsStatus"
                    visible: text.length > 0
                    text: (bridge ? bridge.extractorProbeStatus : "") === "success" && (bridge ? bridge.availableExtractorModels : []).length > 0
                        ? "\u2713 Detected " + (bridge ? bridge.availableExtractorModels : []).length + " local models"
                        : (bridge ? bridge.extractorProbeStatus : "") === "failed" || ((bridge ? bridge.extractorProbeStatus : "") === "success" && (bridge ? bridge.availableExtractorModels : []).length === 0)
                        ? "Ollama offline (start with 'ollama serve')"
                        : ""
                    color: (bridge ? bridge.availableExtractorModels : []).length > 0 ? Theme.successAccent : Theme.textDim
                    font.pixelSize: 11
                    Layout.fillWidth: true
                }
                RowLayout {
                    Layout.fillWidth: true
                    spacing: 12
                    Label {
                        objectName: "extractorStatus"
                        Layout.fillWidth: true
                        horizontalAlignment: Text.AlignRight
                        text: cal.extractorMessage
                        color: cal.extractorOk ? Theme.successAccent : (cal.extractorMessage === "Testing\u2026" ? Theme.textDim : Theme.dangerAccent)
                        font.pixelSize: 11
                    }
                    SleekButton {
                        objectName: "testConnection"
                        text: "Test Connection"
                        onClicked: {
                            bridge.saveConfig({ extractor_url: extractorUrlEdit.text, extractor_model: extractorModelBox.editText })
                            cal.extractorOk = false
                            cal.extractorMessage = "Testing\u2026"
                            var targetUrl = (extractorUrlEdit.text && extractorUrlEdit.text.trim().length > 0) ? extractorUrlEdit.text.trim() : "http://127.0.0.1:11434/v1"
                            bridge.testExtractor(targetUrl)
                        }
                    }
                }
            }
        }
    }

    Connections {
        target: bridge
        function onExtractorStatusChanged(success, message) {
            cal.extractorOk = success
            cal.extractorMessage = message === "Connected" ? "Thread active" : message
        }
    }
}
