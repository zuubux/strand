import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import QtQuick.Dialogs

// First-run setup wizard: four plates (Welcome, Engine, Identity, Workspace), centered until finished.
Rectangle {
    id: wiz
    objectName: "welcomeCard"
    // State lives in the host window; this plate stack only renders it and reports intent.
    property bool active: false
    property int step: 1
    property var presets: []
    property var preset: ({})
    property var models: []
    property bool probed: false
    property string errorText: ""
    property string modelName: ""
    property string operatorName: ""
    property bool telemetry: false
    property var roots: []
    property alias keyText: welcomeKeyEdit.text
    property alias endpointText: welcomeEndpointEdit.text
    property alias modelEditText: welcomeModelBox.editText
    property alias modelIndex: welcomeModelBox.currentIndex
    signal nextRequested()
    signal backRequested()
    signal finishRequested()
    signal providerSelected(int index)
    signal modelChosen(string name)
    signal nameEdited(string value)
    signal telemetryToggled(bool value)
    signal rootAdded(string path)
    signal rootRemoved(int index)
    signal probeDue()
    function stopProbe() { welcomeProbeTimer.stop() }
    function restartProbe() { welcomeProbeTimer.restart() }
    z: 90
    anchors.centerIn: parent
    width: Math.min(parent.width - 48, 680)
    height: welcomeColumn.implicitHeight + 72
    radius: 16
    color: Theme.artifactBackground
    border.color: Theme.controlBorder
    border.width: 1
    opacity: wiz.active ? 1 : 0
    visible: opacity > 0
    Behavior on opacity { NumberAnimation { duration: 320; easing.type: Easing.OutCubic } }

    ColumnLayout {
        id: welcomeColumn
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.top: parent.top
        anchors.margins: 36
        spacing: 14

        Label {
            objectName: "wizardStepLabel"
            visible: wiz.step > 1
            text: "STEP " + wiz.step + " OF 4"
            color: Theme.textDim
            font.pixelSize: 11
            font.bold: true
            font.letterSpacing: 1.2
        }

        // ---- Plate 1: Welcome ----
        ColumnLayout {
            id: plateWelcome
            objectName: "wizardPlate1"
            visible: wiz.step === 1
            Layout.fillWidth: true
            spacing: 14

            Image {
                objectName: "wizardLogo"
                source: bridge ? bridge.logoUrl : ""
                sourceSize.width: 192
                sourceSize.height: 192
                Layout.preferredWidth: 96
                Layout.preferredHeight: 96
                Layout.alignment: Qt.AlignHCenter
                fillMode: Image.PreserveAspectFit
                smooth: true
                mipmap: true
            }
            Label {
                text: "Hi, I'm Strand."
                color: Theme.textPrimary
                font.pixelSize: 28
                font.weight: Font.DemiBold
                Layout.alignment: Qt.AlignHCenter
            }
            Label {
                text: "A local, private memory companion for your workstation."
                color: Theme.textPrimary
                font.pixelSize: 15
                wrapMode: Text.WordWrap
                horizontalAlignment: Text.AlignHCenter
                Layout.fillWidth: true
            }
            Label {
                text: "Let's set a few things up so we can get right to work."
                color: Theme.textDim
                font.pixelSize: 13
                wrapMode: Text.WordWrap
                horizontalAlignment: Text.AlignHCenter
                Layout.fillWidth: true
            }
            WizardButton {
                objectName: "wizardStart"
                label: "Get Started \u2192"
                Layout.alignment: Qt.AlignHCenter
                Layout.topMargin: 10
                Layout.preferredWidth: 220
                onClicked: wiz.nextRequested()
            }
        }

        // ---- Plate 2: Inference engine ----
        ColumnLayout {
            id: plateEngine
            objectName: "wizardPlate2"
            visible: wiz.step === 2
            Layout.fillWidth: true
            spacing: 12

            Label {
                text: "Choose an inference engine"
                color: Theme.textPrimary
                font.pixelSize: 22
                font.weight: Font.DemiBold
            }
            Label {
                text: "Strand sends your prompts to this model. Local Ollama keeps everything on this machine."
                color: Theme.textDim
                font.pixelSize: 13
                wrapMode: Text.WordWrap
                Layout.fillWidth: true
            }

            ComboBox {
                id: welcomeProviderBox
                objectName: "welcomeProviderBox"
                Layout.fillWidth: true
                model: wiz.presets
                textRole: "label"
                currentIndex: 0
                font.pixelSize: 13
                onActivated: wiz.providerSelected(currentIndex)
            }

            TextField {
                id: welcomeEndpointEdit
                objectName: "welcomeEndpointEdit"
                visible: wiz.preset.custom === true
                Layout.fillWidth: true
                placeholderText: "Endpoint URL (e.g. http://127.0.0.1:8000/v1)"
                color: Theme.textPrimary
                selectionColor: Theme.actionAccent
                font.family: Theme.monoFontFamily
                font.pixelSize: 12
                leftPadding: 10
                rightPadding: 10
                background: Rectangle { radius: Theme.controlRadius; color: Theme.fieldBackground; border.color: Theme.canvasBorder; border.width: 1 }
                onTextChanged: wiz.restartProbe()
                onAccepted: wiz.nextRequested()
            }

            TextField {
                id: welcomeKeyEdit
                objectName: "welcomeKeyEdit"
                visible: wiz.preset.provider !== "ollama"
                Layout.fillWidth: true
                echoMode: TextInput.Password
                placeholderText: "API key"
                color: Theme.textPrimary
                selectionColor: Theme.actionAccent
                font.family: Theme.monoFontFamily
                font.pixelSize: 12
                leftPadding: 10
                rightPadding: 10
                background: Rectangle { radius: Theme.controlRadius; color: Theme.fieldBackground; border.color: Theme.canvasBorder; border.width: 1 }
                onTextChanged: wiz.restartProbe()
                onAccepted: wiz.nextRequested()
            }

            ComboBox {
                id: welcomeModelBox
                objectName: "welcomeModelBox"
                Layout.fillWidth: true
                editable: true
                model: wiz.models
                font.family: Theme.monoFontFamily
                font.pixelSize: 12
                onActivated: wiz.modelChosen(currentText)
                onEditTextChanged: if (activeFocus) wiz.modelChosen(editText)
                Component.onCompleted: editText = wiz.modelName
            }

            Label {
                objectName: "welcomeProbeStatus"
                visible: text.length > 0
                text: !wiz.probed ? ""
                    : bridge.isProbingModels ? "Probing available models..."
                    : bridge.probeStatus === "success" ? "\u2713 Found " + bridge.availableModels.length + " models"
                    : bridge.probeStatus === "failed" ? "Could not auto-detect models (enter manually)"
                    : ""
                color: Theme.textDim
                font.pixelSize: 11
                Layout.fillWidth: true
            }

            Timer {
                id: welcomeProbeTimer
                interval: 400
                repeat: false
                onTriggered: wiz.probeDue()
            }
        }

        // ---- Plate 3: Operator identity & telemetry ----
        ColumnLayout {
            id: plateIdentity
            objectName: "wizardPlate3"
            visible: wiz.step === 3
            Layout.fillWidth: true
            spacing: 12

            Label {
                text: "What should Strand call you?"
                color: Theme.textPrimary
                font.pixelSize: 22
                font.weight: Font.DemiBold
                wrapMode: Text.WordWrap
                Layout.fillWidth: true
            }
            TextField {
                id: wizardNameEdit
                objectName: "wizardNameEdit"
                Layout.fillWidth: true
                placeholderText: "Your name"
                color: Theme.textPrimary
                selectionColor: Theme.actionAccent
                font.pixelSize: 14
                leftPadding: 10
                rightPadding: 10
                maximumLength: 64
                background: Rectangle { radius: Theme.controlRadius; color: Theme.fieldBackground; border.color: Theme.canvasBorder; border.width: 1 }
                Component.onCompleted: text = wiz.operatorName
                onTextChanged: wiz.nameEdited(text)
                onAccepted: wiz.nextRequested()
            }
            CheckBox {
                id: wizardTelemetryBox
                objectName: "wizardTelemetryBox"
                text: "Share local hardware specs with model"
                checked: wiz.telemetry
                onToggled: wiz.telemetryToggled(checked)
                contentItem: Label {
                    text: wizardTelemetryBox.text
                    color: Theme.textPrimary
                    font.pixelSize: 14
                    leftPadding: wizardTelemetryBox.indicator.width + 8
                    verticalAlignment: Text.AlignVCenter
                }
            }
            Label {
                text: "Off by default. When off, the model only sees your hostname, not your OS, CPU or RAM."
                color: Theme.textDim
                font.pixelSize: 12
                wrapMode: Text.WordWrap
                Layout.fillWidth: true
            }
        }

        // ---- Plate 4: Approved workspace roots ----
        ColumnLayout {
            id: plateRoots
            objectName: "wizardPlate4"
            visible: wiz.step === 4
            Layout.fillWidth: true
            spacing: 10

            Label {
                text: "Where may Strand read?"
                color: Theme.textPrimary
                font.pixelSize: 22
                font.weight: Font.DemiBold
            }
            Label {
                text: "Strand only looks at files inside these folders, and only when you ask."
                color: Theme.textDim
                font.pixelSize: 13
                wrapMode: Text.WordWrap
                Layout.fillWidth: true
            }
            Repeater {
                model: wiz.roots
                delegate: Rectangle {
                    required property int index
                    required property string modelData
                    Layout.fillWidth: true
                    Layout.preferredHeight: 38
                    radius: Theme.controlRadius
                    color: Theme.fieldBackground
                    border.color: Theme.canvasBorder
                    border.width: 1
                    RowLayout {
                        anchors.fill: parent
                        anchors.leftMargin: 10
                        anchors.rightMargin: 6
                        Label {
                            Layout.fillWidth: true
                            text: modelData
                            elide: Text.ElideMiddle
                            color: Theme.textPrimary
                            font.family: Theme.monoFontFamily
                            font.pixelSize: 12
                        }
                        Rectangle {
                            objectName: "wizardRemoveRoot"
                            Layout.preferredWidth: 26
                            Layout.preferredHeight: 26
                            radius: 13
                            color: removeMouse.containsMouse ? Theme.controlHover : "transparent"
                            Label { anchors.centerIn: parent; text: "\u2715"; color: Theme.textDim; font.pixelSize: 12 }
                            MouseArea {
                                id: removeMouse
                                anchors.fill: parent
                                hoverEnabled: true
                                cursorShape: Qt.PointingHandCursor
                                onClicked: wiz.rootRemoved(index)
                            }
                        }
                    }
                }
            }
            WizardButton {
                objectName: "wizardAddFolder"
                label: "[+ Add Folder]"
                primary: false
                onClicked: wizardFolderDialog.open()
            }
        }

        Label {
            objectName: "welcomeError"
            visible: wiz.errorText.length > 0
            text: wiz.errorText
            color: Theme.warnAccent
            font.pixelSize: 12
            wrapMode: Text.WordWrap
            Layout.fillWidth: true
        }

        // Navigation for plates 2-4.
        RowLayout {
            objectName: "wizardNav"
            visible: wiz.step > 1
            Layout.fillWidth: true
            Layout.topMargin: 6
            spacing: 10
            WizardButton {
                objectName: "wizardBack"
                label: "\u2190 Back"
                primary: false
                onClicked: wiz.backRequested()
            }
            Item { Layout.fillWidth: true }
            WizardButton {
                objectName: "wizardNext"
                visible: wiz.step < 4
                label: "Next \u2192"
                onClicked: wiz.nextRequested()
            }
            WizardButton {
                objectName: "wizardFinish"
                visible: wiz.step === 4
                label: "Finish & Anchor"
                onClicked: wiz.finishRequested()
            }
        }
    }

    FolderDialog {
        id: wizardFolderDialog
        title: "Add a workspace folder"
        onAccepted: wiz.rootAdded(bridge.folderPath(selectedFolder.toString()))
    }
}
