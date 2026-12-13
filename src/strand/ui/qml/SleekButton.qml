import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

// Sleek compact action button shared by the settings modal.
Button {
    id: sleek
    implicitHeight: 29
    leftPadding: 14
    rightPadding: 14
    topPadding: 0
    bottomPadding: 0
    hoverEnabled: true
    font.family: Theme.uiFontFamily
    font.pixelSize: 12
    font.weight: Font.Medium
    font.letterSpacing: 0.3
    HoverHandler { cursorShape: Qt.PointingHandCursor }
    contentItem: Text {
        text: sleek.text
        font: sleek.font
        color: Theme.textPrimary
        horizontalAlignment: Text.AlignHCenter
        verticalAlignment: Text.AlignVCenter
        elide: Text.ElideRight
    }
    background: Rectangle {
        radius: Theme.controlRadius
        color: sleek.hovered ? Theme.controlHoverStrong : Theme.controlFill
        border.width: 1
        border.color: sleek.pressed ? Theme.brandAccent : (sleek.hovered ? Theme.controlBorderHover : Theme.controlBorder)
        Behavior on color { ColorAnimation { duration: 120 } }
        Behavior on border.color { ColorAnimation { duration: 120 } }
    }
}
