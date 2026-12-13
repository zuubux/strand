import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

// STRAND CALIBRATION modal card: tab bar over the Calibration tab, the Splices control deck and the Telemetry tab.
Rectangle {
    id: modal
    objectName: "settingsModal"
    // Driven by the host window; every action is reported back as a signal.
    property bool open: false
    property bool suppressed: false
    property int currentTab: 0
    property string decayHorizon: "permanent"
    property alias calibration: calibrationTab
    signal tabSelected(int index)
    signal closeRequested()
    signal horizonSelected(string name)
    signal appearanceSelected(string key, string value)
    signal upstreamProbeDue()
    z: 110
    visible: open && !suppressed
    width: Math.min(parent.width - 64, 960)
    height: Math.min(parent.height - 48, 640)
    anchors.centerIn: parent
    radius: 16
    color: Theme.modalSurface
    border.color: Theme.modalBorder
    border.width: 1

    // Swallow clicks on the card so they never reach the dismiss backdrop.
    MouseArea { anchors.fill: parent; acceptedButtons: Qt.AllButtons }

    ColumnLayout {
        anchors.fill: parent
        anchors.margins: 18
        spacing: 12

                RowLayout {
                    Layout.fillWidth: true
                    Label {
                        text: "STRAND CALIBRATION"
                        color: Theme.textPrimary
                        font.family: Theme.uiFontFamily
                        font.pixelSize: 12
                        font.bold: true
                        font.letterSpacing: 1.2
                    }
                    Row {
                        objectName: "settingsTabBar"
                        Layout.leftMargin: 14
                        spacing: 4
                        Repeater {
                            model: ["Calibration", "Splices", "Telemetry"]
                            delegate: Rectangle {
                                id: tabPill
                                required property int index
                                required property string modelData
                                readonly property bool current: modal.currentTab === index
                                objectName: ["settingsTabCalibration", "settingsTabSplices", "settingsTabTelemetry"][index]
                                width: tabLabel.implicitWidth + 24
                                height: 24
                                radius: 12
                                color: current ? Qt.rgba(56 / 255, 189 / 255, 248 / 255, 0.14) : (tabMouse.containsMouse ? Theme.controlHover : "transparent")
                                border.width: 1
                                border.color: current ? Qt.rgba(56 / 255, 189 / 255, 248 / 255, 0.40) : Theme.subtleBorder
                                Label {
                                    id: tabLabel
                                    anchors.centerIn: parent
                                    text: tabPill.modelData
                                    color: tabPill.current ? Theme.textPrimary : Theme.textDim
                                    font.family: Theme.uiFontFamily
                                    font.pixelSize: 11
                                    font.weight: Font.Medium
                                }
                                MouseArea {
                                    id: tabMouse
                                    anchors.fill: parent
                                    hoverEnabled: true
                                    cursorShape: Qt.PointingHandCursor
                                    onClicked: modal.tabSelected(tabPill.index)
                                }
                            }
                        }
                    }
                    Item { Layout.fillWidth: true }
                    Rectangle {
                        objectName: "settingsClose"
                        width: 24
                        height: 24
                        radius: 12
                        color: settingsCloseMouse.containsMouse ? Theme.controlHover : "transparent"
                        Label { anchors.centerIn: parent; text: "\u2715"; color: Theme.textDim; font.pixelSize: 12 }
                        MouseArea {
                            id: settingsCloseMouse
                            anchors.fill: parent
                            hoverEnabled: true
                            cursorShape: Qt.PointingHandCursor
                            onClicked: modal.closeRequested()
                        }
                    }
                }

        CalibrationTab {
            id: calibrationTab
            Layout.fillWidth: true
            Layout.fillHeight: true
            spacing: 12
            visible: modal.currentTab === 0
            decayHorizon: modal.decayHorizon
            settingsOpen: modal.open
            onHorizonSelected: function(name) { modal.horizonSelected(name) }
            onAppearanceSelected: function(key, value) { modal.appearanceSelected(key, value) }
            onUpstreamProbeDue: modal.upstreamProbeDue()
        }

        SplicesTab {
            objectName: "splicesTabHost"
            Layout.fillWidth: true
            Layout.fillHeight: true
            visible: modal.currentTab === 1
        }

        TelemetryTab {
            objectName: "telemetryTabHost"
            Layout.fillWidth: true
            Layout.fillHeight: true
            visible: modal.currentTab === 2
            diag: bridge ? bridge.diagnostics : null
        }
    }
}
