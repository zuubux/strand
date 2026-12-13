import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

// Compact 16px checkbox with a recessed indicator and an emerald tick.
CheckBox {
    id: cbox
    spacing: 8
    padding: 0
    topPadding: 3
    bottomPadding: 3
    indicator: Rectangle {
        x: cbox.leftPadding
        y: cbox.topPadding + (cbox.availableHeight - height) / 2
        width: 16
        height: 16
        radius: 3
        color: Theme.fieldBackground
        border.width: 1
        border.color: cbox.checked || cbox.hovered ? Theme.checkboxBorderHover : Theme.borderMedium
        Text {
            anchors.centerIn: parent
            visible: cbox.checked
            text: "\u2713"
            color: Theme.successAccent
            font.family: Theme.uiFontFamily
            font.pixelSize: 12
            font.bold: true
        }
    }
    contentItem: Text {
        leftPadding: cbox.indicator.width + cbox.spacing
        text: cbox.text
        font.family: Theme.uiFontFamily
        font.pixelSize: 12
        color: Theme.textPrimary
        verticalAlignment: Text.AlignVCenter
    }
}
