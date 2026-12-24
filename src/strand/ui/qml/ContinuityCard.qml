import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

// Distilled Continuity Card (OBS-UI-019 Tier 2): episode narrative plus entity / edge chips.
Rectangle {
    id: card
    property var info: null
    signal chipClicked(string text)

    objectName: "continuityCard"
    visible: info !== null
    height: visible ? body.implicitHeight + 24 : 0
    radius: Theme.controlRadius
    color: Theme.surfaceFaint
    border.width: 1
    border.color: Theme.assistantBubbleBorder

    ColumnLayout {
        id: body
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.top: parent.top
        anchors.margins: 12
        spacing: 8

        Label {
            objectName: "continuityHeader"
            Layout.fillWidth: true
            text: card.info ? "CONTINUITY  \u00B7  " + card.info.date + "  \u00B7  " + card.info.episodes + (card.info.episodes === 1 ? " episode" : " episodes") : ""
            color: Theme.brandAccent
            font.pixelSize: 10
            font.weight: Font.DemiBold
            font.letterSpacing: 1.6
        }
        Label {
            objectName: "continuityNarrative"
            Layout.fillWidth: true
            text: card.info ? card.info.narrative : ""
            wrapMode: Text.Wrap
            color: Theme.textPrimary
            font.pixelSize: 13
        }
        Flow {
            Layout.fillWidth: true
            spacing: 6
            Repeater {
                model: card.info ? card.info.entities : []
                delegate: Rectangle {
                    height: 22
                    width: chipLabel.implicitWidth + 16
                    radius: 11
                    color: chipMouse.containsMouse ? Theme.controlHoverStrong : Theme.chipSurface
                    border.width: 1
                    border.color: Theme.chipBorder
                    Label { id: chipLabel; anchors.centerIn: parent; text: modelData.name; color: Theme.textPrimary; font.pixelSize: 11 }
                    MouseArea { id: chipMouse; anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.PointingHandCursor; onClicked: card.chipClicked(modelData.name) }
                }
            }
            Repeater {
                model: card.info ? card.info.edges : []
                delegate: Rectangle {
                    height: 22
                    width: edgeLabel.implicitWidth + 16
                    radius: 11
                    color: edgeMouse.containsMouse ? Theme.controlHoverStrong : "transparent"
                    border.width: 1
                    border.color: Theme.chipBorder
                    Label { id: edgeLabel; anchors.centerIn: parent; text: modelData.text; color: Theme.textDim; font.pixelSize: 11 }
                    MouseArea { id: edgeMouse; anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.PointingHandCursor; onClicked: card.chipClicked(modelData.text) }
                }
            }
        }
    }
}
