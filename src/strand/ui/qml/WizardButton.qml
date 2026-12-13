import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

// Setup wizard button: filled primary or outlined secondary.
Rectangle {
    id: wb
    property string label: ""
    property bool primary: true
    signal clicked()
    implicitHeight: 40
    implicitWidth: wbText.implicitWidth + 36
    radius: 8
    color: primary ? (wbMouse.containsMouse ? Qt.lighter(Theme.actionAccent, 1.1) : Theme.actionAccent)
                   : (wbMouse.containsMouse ? Theme.controlHover : "transparent")
    border.color: primary ? "transparent" : Theme.canvasBorder
    border.width: 1
    Behavior on color { ColorAnimation { duration: 120 } }
    Label {
        id: wbText
        anchors.centerIn: parent
        text: wb.label
        color: wb.primary ? Theme.onPrimaryText : Theme.textPrimary
        font.pixelSize: 14
        font.weight: Font.DemiBold
    }
    MouseArea {
        id: wbMouse
        anchors.fill: parent
        hoverEnabled: true
        cursorShape: Qt.PointingHandCursor
        onClicked: wb.clicked()
    }
}
