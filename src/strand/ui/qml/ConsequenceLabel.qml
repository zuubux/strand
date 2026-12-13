import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

// Consequence line under a privacy checkbox. Both texts are laid out and the taller one
// sets the height, so toggling never changes the card height or reflows its siblings.
Item {
    id: consequence
    property bool active: false
    property string checkedText: ""
    property string uncheckedText: ""
    property bool warnUnchecked: false
    Layout.fillWidth: true
    Layout.leftMargin: 24
    Layout.preferredHeight: Math.max(checkedLabel.contentHeight, uncheckedLabel.contentHeight)
    Label {
        id: checkedLabel
        width: parent.width
        text: consequence.checkedText
        visible: consequence.active
        wrapMode: Text.WordWrap
        color: Theme.textDim
        font.family: Theme.uiFontFamily
        font.pixelSize: 11
    }
    Label {
        id: uncheckedLabel
        width: parent.width
        text: consequence.uncheckedText
        visible: !consequence.active
        wrapMode: Text.WordWrap
        color: consequence.warnUnchecked ? Theme.warnAccent : Theme.textDim
        font.family: Theme.uiFontFamily
        font.pixelSize: 11
    }
}
