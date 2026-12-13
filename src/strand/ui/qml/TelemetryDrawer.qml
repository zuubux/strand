import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

// Floating overlay sheet: sits over the right edge and never participates in the layout above.
Rectangle {
    id: drawer
    objectName: "drawer"
    // Driven by the host window; the drawer never reaches back into it.
    property bool open: false
    property var diag: null
    signal closeRequested()
    z: 100
    width: 280
    height: Math.round(parent.height * 0.7)
    y: Math.round((parent.height - height) / 2)
    // Slide progress (0 closed, 1 open) is the only animated value, so window resizes
    // reflow x instantly; closed rests 80 px beyond the edge to hide any layout lag.
    property real progress: drawer.open ? 1 : 0
    x: (parent.width + 80) + progress * ((parent.width - width - 12) - (parent.width + 80))
    opacity: progress
    visible: opacity > 0 && (drawer.open || drawerSlideAnimation.running)
    clip: true
    radius: 16
    // Near-opaque #0d1117 surface (0.96) so transcript text never ghosts through.
    color: Theme.drawerSurface
    border.color: Theme.controlBorder
    border.width: 1
    Behavior on progress {
        NumberAnimation { id: drawerSlideAnimation; duration: 140; easing.type: Easing.OutCubic }
    }

    // Swallow stray clicks on the sheet so they never reach the dismiss scrim.
    MouseArea { anchors.fill: parent; acceptedButtons: Qt.AllButtons }

    Flickable {
        anchors.fill: parent
        anchors.margins: 14
        contentWidth: width
        contentHeight: fiberColumn.height
        clip: true
        boundsBehavior: Flickable.StopAtBounds

        Column {
            id: fiberColumn
            width: parent.width
            spacing: 12

            Item {
                width: parent.width
                height: 24
                Label {
                    anchors.verticalCenter: parent.verticalCenter
                    text: "TELEMETRY"
                    color: Theme.textPrimary
                    font.family: Theme.uiFontFamily
                    font.pixelSize: 12
                    font.bold: true
                    font.letterSpacing: 1.2
                }
                Rectangle {
                    objectName: "drawerClose"
                    anchors.right: parent.right
                    anchors.rightMargin: -6
                    anchors.verticalCenter: parent.verticalCenter
                    width: 24
                    height: 24
                    radius: 12
                    color: closeMouse.containsMouse ? Theme.controlHover : "transparent"
                    Behavior on color { ColorAnimation { duration: 120 } }
                    Label { anchors.centerIn: parent; text: "\u2715"; color: Theme.textDim; font.pixelSize: 12 }
                    MouseArea {
                        id: closeMouse
                        anchors.fill: parent
                        hoverEnabled: true
                        cursorShape: Qt.PointingHandCursor
                        onClicked: drawer.closeRequested()
                    }
                }
            }

            Repeater {
                model: !drawer.diag ? [] : [
                    { title: "Pulse & Velocity", rows: [
                        ["Time to first token", drawer.diag.ttft_ms + " ms"],
                        ["Round-trip latency", drawer.diag.total_ms + " ms"],
                        ["Throughput", drawer.diag.throughput]
                    ] },
                    { title: "Traversed Strands", rows: [
                        ["Turn token overhead", "~" + drawer.diag.token_count + " tokens"],
                        ["Session ledger", drawer.diag.ledger]
                    ] },
                    { title: "The Spool & Kernel", rows: [
                        ["Kernel transport", drawer.diag.transport],
                        ["Session ID", drawer.diag.sessionId]
                    ] }
                ]
                delegate: Column {
                    required property var modelData
                    width: fiberColumn.width
                    spacing: 6
                    Label {
                        text: modelData.title.toUpperCase()
                        color: Theme.textDim
                        font.family: Theme.uiFontFamily
                        font.pixelSize: 10
                        font.letterSpacing: 1.0
                    }
                    Rectangle {
                        width: parent.width
                        height: cardColumn.height + 20
                        radius: 8
                        color: Theme.surfaceRecessed
                        border.color: Theme.border
                        border.width: 1
                        Column {
                            id: cardColumn
                            x: 10
                            y: 10
                            width: parent.width - 20
                            spacing: 8
                            Repeater {
                                model: modelData.rows
                                delegate: Column {
                                    required property var modelData
                                    width: cardColumn.width
                                    spacing: 1
                                    Label { text: modelData[0]; color: Theme.textDim; font.family: Theme.uiFontFamily; font.pixelSize: 10 }
                                    TextEdit {
                                        width: parent.width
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
    }
}
