import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

// One segment of the decay-horizon pill selector.
Button {
    id: seg
    property bool selected: false
    Layout.fillWidth: true
    implicitHeight: 28
    topPadding: 0
    bottomPadding: 0
    hoverEnabled: true
    font.family: Theme.uiFontFamily
    font.pixelSize: 12
    HoverHandler { cursorShape: Qt.PointingHandCursor }
    contentItem: Text {
        text: seg.text
        font: seg.font
        color: seg.selected ? Theme.textPrimary : Theme.textDim
        horizontalAlignment: Text.AlignHCenter
        verticalAlignment: Text.AlignVCenter
        elide: Text.ElideRight
    }
    background: Rectangle {
        radius: 14
        color: seg.selected ? Theme.controlHoverStrong : "transparent"
        border.width: 1
        border.color: seg.selected ? Theme.brandAccent : (seg.hovered ? Theme.borderMedium : "transparent")
    }
}
