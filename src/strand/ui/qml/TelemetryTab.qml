import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

// Cognitive telemetry tab of the settings modal: state comes in via `diag`, nothing reaches into main.qml.
Flickable {
    id: tab
    objectName: "telemetryTab"
    property var diag: null
    readonly property var d: diag ? diag : ({})
    contentWidth: width
    contentHeight: cards.implicitHeight
    clip: true
    boundsBehavior: Flickable.StopAtBounds

    function fmt(value, suffix) {
        return (value === undefined || value === null ? "0" : String(value)) + suffix
    }

    ColumnLayout {
        id: cards
        width: tab.width
        spacing: 10

        Repeater {
            model: [
                { key: "velocity", title: "Turn Velocity & Economy", rows: [
                    ["Time to first token", tab.fmt(tab.d.ttft_ms, " ms")],
                    ["Round-trip latency", tab.fmt(tab.d.total_ms, " ms")],
                    ["Streaming throughput", tab.d.throughput || "0.0 t/s"],
                    ["Turn token overhead", "~" + tab.fmt(tab.d.token_count, " tokens")],
                    ["Session ledger", (tab.d.ledger || "Cached") + " \u00b7 " + tab.fmt(tab.d.ledger_turns, " turns")]
                ] },
                { key: "recall", title: "Last Turn Memory Recall (Traversed Strands)", rows: [
                    ["Active grounding", tab.d.grounding_summary || "None yet"],
                    ["Active model", tab.d.model || ""],
                    ["Privacy mode", tab.d.private ? "Private Egress On" : "Fail-Closed Quarantine"]
                ] },
                { key: "substrate", title: "Substrate & Kernel", rows: [
                    ["Memory graph", tab.d.graph_summary || "Unavailable"],
                    ["Local extractor", tab.d.extractor_summary || "Not configured"],
                    ["Kernel transport", tab.d.transport || ""],
                    ["Session ID", tab.d.sessionId || ""]
                ] }
            ]
            delegate: Rectangle {
                id: card
                required property var modelData
                objectName: "telemetryCard_" + modelData.key
                Layout.fillWidth: true
                implicitHeight: cardColumn.implicitHeight + 24
                radius: 8
                color: Theme.surfaceRecessed
                border.color: Theme.subtleBorder
                border.width: 1

                ColumnLayout {
                    id: cardColumn
                    x: 12
                    y: 12
                    width: parent.width - 24
                    spacing: 5

                    RowLayout {
                        Layout.fillWidth: true
                        Label {
                            text: card.modelData.title.toUpperCase()
                            color: Theme.textDim
                            font.family: Theme.uiFontFamily
                            font.pixelSize: 10
                            font.letterSpacing: 1.0
                        }
                        Item { Layout.fillWidth: true }
                        SleekButton {
                            objectName: "telemetryResetSession"
                            visible: card.modelData.key === "substrate"
                            implicitHeight: 22
                            leftPadding: 10
                            rightPadding: 10
                            font.pixelSize: 10
                            text: "Reset Session"
                            onClicked: bridge.resetSession()
                        }
                    }

                    Repeater {
                        model: card.modelData.rows
                        delegate: RowLayout {
                            required property var modelData
                            Layout.fillWidth: true
                            spacing: 10
                            Label {
                                Layout.preferredWidth: 140
                                text: modelData[0]
                                color: Theme.textDim
                                font.family: Theme.uiFontFamily
                                font.pixelSize: 11
                            }
                            TextEdit {
                                Layout.fillWidth: true
                                readOnly: true
                                selectByMouse: true
                                wrapMode: TextEdit.WrapAnywhere
                                text: String(modelData[1])
                                color: Theme.textPrimary
                                font.family: Theme.monoFontFamily
                                font.pixelSize: 11
                                selectionColor: Theme.actionAccent
                            }
                        }
                    }
                }
            }
        }
    }
}
