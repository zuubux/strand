import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

// Collapsible left session drawer (OBS-UI-019): hot sessions, an Older Episodes expander and New chat.
Rectangle {
    id: drawer
    property bool open: false
    property bool olderOpen: false
    property var hot: []
    property var older: []
    signal newChatRequested()
    signal sessionChosen(string sessionId, string tier)
    signal olderToggled()

    objectName: "sessionDrawer"
    Layout.fillHeight: true
    Layout.preferredWidth: open ? 244 : 0
    visible: Layout.preferredWidth > 0
    clip: true
    color: Theme.drawerSurface
    Behavior on Layout.preferredWidth { NumberAnimation { duration: 140; easing.type: Easing.OutCubic } }

    Rectangle { anchors.right: parent.right; width: 1; height: parent.height; color: Theme.subtleBorder }

    ColumnLayout {
        anchors.fill: parent
        anchors.margins: 12
        anchors.rightMargin: 13
        spacing: 8

        SleekButton {
            objectName: "drawerNewChat"
            Layout.fillWidth: true
            text: "+  New chat"
            onClicked: drawer.newChatRequested()
        }

        Label {
            text: "RECENT"
            color: Theme.textDim
            font.pixelSize: 10
            font.weight: Font.DemiBold
            font.letterSpacing: 1.6
        }

        ListView {
            id: hotList
            objectName: "hotSessionList"
            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.minimumHeight: 60
            clip: true
            model: drawer.hot
            spacing: 2
            delegate: Loader {
                width: hotList.width
                sourceComponent: rowComponent
                property var entry: modelData
            }
            Label {
                anchors.centerIn: parent
                visible: drawer.hot.length === 0
                text: "No saved sessions yet"
                color: Theme.textFaint
                font.pixelSize: 11
            }
        }

        Item {
            objectName: "olderToggle"
            Layout.fillWidth: true
            Layout.preferredHeight: 24
            Label {
                anchors.verticalCenter: parent.verticalCenter
                text: (drawer.olderOpen ? "\u25BE" : "\u25B8") + "  OLDER EPISODES" + (drawer.older.length > 0 ? "  (" + drawer.older.length + ")" : "")
                color: Theme.textDim
                font.pixelSize: 10
                font.weight: Font.DemiBold
                font.letterSpacing: 1.6
            }
            MouseArea {
                anchors.fill: parent
                cursorShape: Qt.PointingHandCursor
                onClicked: drawer.olderToggled()
            }
        }

        ListView {
            id: olderList
            objectName: "olderSessionList"
            Layout.fillWidth: true
            Layout.preferredHeight: drawer.olderOpen ? Math.min(contentHeight, 220) : 0
            visible: drawer.olderOpen
            clip: true
            model: drawer.older
            spacing: 2
            delegate: Loader {
                width: olderList.width
                sourceComponent: rowComponent
                property var entry: modelData
            }
        }
    }

    Component {
        id: rowComponent
        Rectangle {
            height: 42
            radius: Theme.controlRadius
            color: rowMouse.containsMouse ? Theme.controlHover : "transparent"
            Column {
                anchors.fill: parent
                anchors.leftMargin: 8
                anchors.rightMargin: 8
                anchors.verticalCenter: parent.verticalCenter
                topPadding: 5
                spacing: 2
                Label {
                    width: parent.width
                    text: entry.title
                    elide: Text.ElideRight
                    color: Theme.textPrimary
                    font.pixelSize: 12
                }
                Label {
                    width: parent.width
                    text: entry.date + (entry.stale ? "  \u00B7  " + entry.age : "") + (entry.tier === "cold" ? "  \u00B7  graph" : "")
                    elide: Text.ElideRight
                    color: Theme.textFaint
                    font.pixelSize: 10
                }
            }
            MouseArea {
                id: rowMouse
                anchors.fill: parent
                hoverEnabled: true
                cursorShape: Qt.PointingHandCursor
                onClicked: drawer.sessionChosen(entry.sessionId, entry.tier)
            }
        }
    }
}
