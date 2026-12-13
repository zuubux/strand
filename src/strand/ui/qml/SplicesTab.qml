import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

// Splices control deck: installed-splice grid, quick lookup / action row and the situational feed.
// Wired to the `splicesBridge` context property. Every access goes through `sb`, which is null when
// the property is absent (offscreen / mocked loads), so no ReferenceError can be raised.
Item {
    id: tab
    objectName: "splicesTab"

    readonly property var sb: (typeof splicesBridge !== "undefined") ? splicesBridge : null
    readonly property bool bridgeReady: sb !== null && sb !== undefined
    readonly property bool spliceAvailable: bridgeReady && sb.available
    readonly property var spliceList: bridgeReady ? sb.splices : []
    readonly property var feed: bridgeReady ? sb.feedCards : []
    readonly property bool busy: bridgeReady && sb.busy
    readonly property string uiFamily: Theme.uiFontFamily
    readonly property string monoFamily: Theme.monoFontFamily
    readonly property color okTone: Theme.successAccent
    readonly property color warnTone: Theme.warnAccent
    readonly property color infoTone: Theme.brandAccent
    readonly property color dangerTone: Theme.dangerAccent

    implicitHeight: 360

    function anchorNote() {
        if (!bridgeReady || anchorField.text.trim().length === 0)
            return
        sb.rememberNote(anchorField.text)
        anchorField.text = ""
    }

    // ---- reusable pieces --------------------------------------------------------------------
    component Badge: Rectangle {
        id: badge
        property alias label: badgeText.text
        property color tone: tab.infoTone
        implicitWidth: badgeText.implicitWidth + 14
        implicitHeight: 18
        radius: 9
        color: Qt.alpha(tone, 0.14)
        border.width: 1
        border.color: Qt.alpha(tone, 0.45)
        Text {
            id: badgeText
            anchors.centerIn: parent
            color: badge.tone
            font.family: tab.uiFamily
            font.pixelSize: 10
            font.weight: Font.Medium
        }
    }

    component Pill: Rectangle {
        id: pill
        property string text: ""
        property bool primary: false
        signal clicked()
        implicitWidth: pillText.implicitWidth + 24
        implicitHeight: 30
        radius: Theme.controlRadius
        opacity: enabled ? 1 : 0.5
        color: primary ? (pillMouse.pressed ? Qt.darker(Theme.actionAccent, 1.2) : Theme.actionAccent)
                       : (pillMouse.containsMouse ? Theme.controlHover : Theme.controlFill)
        border.width: 1
        border.color: primary ? Theme.actionAccent : Theme.controlBorder
        Text {
            id: pillText
            anchors.centerIn: parent
            text: pill.text
            color: pill.primary ? Theme.onPrimaryText : Theme.textPrimary
            font.family: tab.uiFamily
            font.pixelSize: 12
            font.weight: Font.Medium
        }
        MouseArea {
            id: pillMouse
            anchors.fill: parent
            hoverEnabled: true
            enabled: pill.enabled
            cursorShape: Qt.PointingHandCursor
            onClicked: pill.clicked()
        }
    }

    component SectionTitle: Text {
        color: Theme.textMuted
        font.family: tab.uiFamily
        font.pixelSize: 11
        font.bold: true
        font.letterSpacing: 1.0
    }

    component Body: Text {
        color: Theme.textPrimary
        font.family: tab.uiFamily
        font.pixelSize: 12
        wrapMode: Text.Wrap
        Layout.fillWidth: true
    }

    component Chips: Flow {
        id: chipFlow
        property var cards: []
        Layout.fillWidth: true
        spacing: 6
        visible: cards.length > 0
        Repeater {
            model: chipFlow.cards
            delegate: Rectangle {
                id: chip
                required property var modelData
                width: Math.min(chipText.implicitWidth + 16, chipFlow.width)
                height: chipText.implicitHeight + 10
                radius: Theme.controlRadius
                color: Theme.surfaceRecessed
                border.width: 1
                border.color: modelData.alert ? tab.warnTone : Theme.subtleBorder
                Text {
                    id: chipText
                    anchors.centerIn: parent
                    width: parent.width - 12
                    text: chip.modelData.title + ": " + chip.modelData.detail
                    color: chip.modelData.alert ? tab.warnTone : Theme.textMuted
                    font.family: tab.monoFamily
                    font.pixelSize: 10
                    wrapMode: Text.Wrap
                }
            }
        }
    }

    component AnomalyChips: Flow {
        id: anomalyFlow
        property var items: []
        Layout.fillWidth: true
        spacing: 6
        visible: items.length > 0
        Repeater {
            model: anomalyFlow.items
            delegate: Badge {
                required property var modelData
                label: String(modelData)
                tone: tab.warnTone
            }
        }
    }

    component EpisodeList: ColumnLayout {
        id: episodeCol
        property var rows: []
        Layout.fillWidth: true
        spacing: 4
        visible: rows.length > 0
        Repeater {
            model: episodeCol.rows
            delegate: Text {
                required property var modelData
                Layout.fillWidth: true
                text: (modelData.timestamp ? String(modelData.timestamp).slice(0, 10) + "  " : "")
                      + modelData.narrative
                      + (modelData.entities && modelData.entities.length ? "  [" + modelData.entities.join(", ") + "]" : "")
                color: Theme.textMuted
                font.family: tab.uiFamily
                font.pixelSize: 11
                wrapMode: Text.Wrap
            }
        }
    }

    component MatchList: ColumnLayout {
        id: matchCol
        property var rows: []
        Layout.fillWidth: true
        spacing: 6
        visible: rows.length > 0
        Repeater {
            model: matchCol.rows
            delegate: ColumnLayout {
                required property var modelData
                Layout.fillWidth: true
                spacing: 2
                RowLayout {
                    spacing: 8
                    Text {
                        text: modelData.name
                        color: tab.infoTone
                        font.family: tab.uiFamily
                        font.pixelSize: 12
                        font.bold: true
                    }
                    Badge { visible: modelData.archetype !== ""; label: modelData.archetype; tone: Theme.textMuted }
                    Text {
                        visible: modelData.confidence >= 0
                        text: Math.round(modelData.confidence * 100) + "%"
                        color: Theme.textDim
                        font.family: tab.monoFamily
                        font.pixelSize: 10
                    }
                }
                Text {
                    visible: modelData.summary !== ""
                    text: modelData.summary
                    color: Theme.textMuted
                    font.family: tab.uiFamily
                    font.pixelSize: 11
                    wrapMode: Text.Wrap
                    Layout.fillWidth: true
                }
                Text {
                    visible: modelData.edgeCount > 0
                    text: modelData.edgeCount + " relationship(s): " + modelData.relations.join(", ")
                    color: Theme.textDim
                    font.family: tab.uiFamily
                    font.pixelSize: 10
                    wrapMode: Text.Wrap
                    Layout.fillWidth: true
                }
            }
        }
    }

    // ---- layout -----------------------------------------------------------------------------
    ColumnLayout {
        anchors.fill: parent
        spacing: 10

        // Installed splices
        Rectangle {
            Layout.fillWidth: true
            implicitHeight: plateColumn.implicitHeight + 24
            radius: 10
            color: Theme.surfaceRecessed
            border.width: 1
            border.color: Theme.subtleBorder
            ColumnLayout {
                id: plateColumn
                anchors.fill: parent
                anchors.margins: 12
                spacing: 8
                RowLayout {
                    Layout.fillWidth: true
                    spacing: 8
                    SectionTitle { text: "INSTALLED SPLICES" }
                    Badge {
                        objectName: "activeBadge"
                        visible: tab.bridgeReady && tab.spliceList.length > 0
                        label: tab.bridgeReady ? tab.sb.activeSummary : ""
                        tone: tab.bridgeReady && tab.sb.activeCount === tab.sb.spliceCount ? tab.okTone : tab.warnTone
                    }
                    Item { Layout.fillWidth: true }
                }
                Text {
                    objectName: "splicesUnavailable"
                    visible: !tab.spliceAvailable
                    text: tab.bridgeReady ? "strand-splice is not installed; the Splices tab is unavailable."
                                          : "Splices are unavailable in this session."
                    color: Theme.textDim
                    font.family: tab.uiFamily
                    font.pixelSize: 12
                    wrapMode: Text.Wrap
                    Layout.fillWidth: true
                }
                GridLayout {
                    id: spliceGrid
                    objectName: "spliceGrid"
                    Layout.fillWidth: true
                    visible: tab.spliceAvailable
                    columns: tab.width >= 720 ? 3 : 2
                    columnSpacing: 8
                    rowSpacing: 8
                    uniformCellWidths: true
                    Repeater {
                        id: spliceRepeater
                        objectName: "spliceRepeater"
                        model: tab.spliceList
                        delegate: Rectangle {
                            id: tile
                            required property var modelData
                            Layout.fillWidth: true
                            Layout.preferredWidth: 1
                            Layout.alignment: Qt.AlignTop
                            implicitHeight: 84
                            radius: Theme.controlRadius
                            color: tileHover.hovered ? Theme.controlHover : Theme.cardBackground
                            border.width: 1
                            border.color: !modelData.enabled ? Theme.subtleBorder
                                          : (tileHover.hovered ? tab.infoTone : Theme.controlBorder)
                            HoverHandler { id: tileHover }
                            ColumnLayout {
                                anchors.fill: parent
                                anchors.margins: 10
                                spacing: 4
                                opacity: tile.modelData.enabled ? 1 : 0.5
                                RowLayout {
                                    Layout.fillWidth: true
                                    spacing: 6
                                    Text {
                                        text: tile.modelData.name
                                        color: Theme.textPrimary
                                        font.family: tab.monoFamily
                                        font.pixelSize: 12
                                        font.bold: true
                                        elide: Text.ElideRight
                                    }
                                    Badge {
                                        label: tile.modelData.intent
                                        tone: tile.modelData.intent === "write" ? tab.warnTone : tab.infoTone
                                    }
                                    Item { Layout.fillWidth: true }
                                    Switch {
                                        id: spliceSwitch
                                        objectName: "spliceSwitch"
                                        implicitWidth: 34
                                        implicitHeight: 18
                                        padding: 0
                                        checked: tile.modelData.enabled
                                        onToggled: if (tab.bridgeReady) tab.sb.toggleSplice(tile.modelData.name, checked)
                                        contentItem: Item {}
                                        indicator: Rectangle {
                                            implicitWidth: 34
                                            implicitHeight: 18
                                            x: spliceSwitch.leftPadding
                                            y: (spliceSwitch.height - height) / 2
                                            radius: height / 2
                                            color: spliceSwitch.checked ? Qt.alpha(tab.infoTone, 0.22) : Theme.controlFill
                                            border.width: 1
                                            border.color: spliceSwitch.checked ? tab.infoTone : Theme.controlBorder
                                            Rectangle {
                                                width: 12
                                                height: 12
                                                radius: 6
                                                anchors.verticalCenter: parent.verticalCenter
                                                x: spliceSwitch.checked ? parent.width - width - 3 : 3
                                                color: spliceSwitch.checked ? tab.infoTone : Theme.textMuted
                                                Behavior on x { NumberAnimation { duration: 90 } }
                                            }
                                        }
                                    }
                                }
                                Text {
                                    text: tile.modelData.description
                                    color: Theme.textMuted
                                    font.family: tab.uiFamily
                                    font.pixelSize: 11
                                    wrapMode: Text.WordWrap
                                    maximumLineCount: 2
                                    elide: Text.ElideRight
                                    Layout.fillWidth: true
                                    Layout.fillHeight: true
                                    verticalAlignment: Text.AlignTop
                                }
                            }
                        }
                    }
                }
            }
        }

        // Anchor an explicit note into memory (`remember` splice)
        RowLayout {
            Layout.fillWidth: true
            spacing: 8
            TextField {
                id: anchorField
                objectName: "anchorField"
                Layout.fillWidth: true
                implicitHeight: 32
                placeholderText: "Anchor a note into memory..."
                placeholderTextColor: Theme.placeholderText
                color: Theme.textPrimary
                font.family: tab.uiFamily
                font.pixelSize: 12
                selectByMouse: true
                background: Rectangle {
                    radius: Theme.controlRadius
                    color: Theme.fieldBackground
                    border.width: 1
                    border.color: anchorField.activeFocus ? tab.infoTone : Theme.controlBorder
                }
                onAccepted: tab.anchorNote()
            }
            Pill {
                objectName: "rememberButton"
                text: "Remember"
                enabled: tab.bridgeReady
                onClicked: tab.anchorNote()
            }
        }

        // Quick lookup & actions
        RowLayout {
            Layout.fillWidth: true
            spacing: 8
            TextField {
                id: search
                objectName: "lookupField"
                Layout.fillWidth: true
                implicitHeight: 32
                placeholderText: "Quick lookup: entity or phrase..."
                placeholderTextColor: Theme.placeholderText
                color: Theme.textPrimary
                font.family: tab.uiFamily
                font.pixelSize: 12
                selectByMouse: true
                background: Rectangle {
                    radius: Theme.controlRadius
                    color: Theme.fieldBackground
                    border.width: 1
                    border.color: search.activeFocus ? tab.infoTone : Theme.controlBorder
                }
                onAccepted: if (tab.bridgeReady) tab.sb.quickLookup(text)
            }
            Pill {
                objectName: "lookupButton"
                text: "Lookup"
                enabled: tab.bridgeReady
                onClicked: tab.sb.quickLookup(search.text)
            }
            CheckBox {
                id: noLlm
                objectName: "noLlmBox"
                text: "--no-llm"
                contentItem: Text {
                    text: noLlm.text
                    color: Theme.textMuted
                    font.family: tab.monoFamily
                    font.pixelSize: 11
                    leftPadding: noLlm.indicator.width + 6
                    verticalAlignment: Text.AlignVCenter
                }
            }
            Pill {
                objectName: "runBriefButton"
                text: "Run Brief"
                primary: true
                enabled: tab.bridgeReady
                onClicked: tab.sb.runBrief(noLlm.checked)
            }
            Pill {
                objectName: "runTriageButton"
                text: "Run Host Triage"
                primary: true
                enabled: tab.bridgeReady
                onClicked: tab.sb.runHostTriage()
            }
        }

        Text {
            objectName: "messageLabel"
            visible: tab.bridgeReady && tab.sb.message !== ""
            text: tab.bridgeReady ? tab.sb.message : ""
            color: tab.warnTone
            font.family: tab.uiFamily
            font.pixelSize: 11
            wrapMode: Text.Wrap
            Layout.fillWidth: true
        }

        // Situational feed
        Rectangle {
            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.minimumHeight: 120
            radius: 10
            color: Theme.surfaceRecessed
            border.width: 1
            border.color: Theme.subtleBorder
            clip: true

            ColumnLayout {
                anchors.fill: parent
                anchors.margins: 12
                spacing: 8
                SectionTitle { text: "SITUATIONAL FEED" }

                RowLayout {
                    visible: tab.busy
                    spacing: 8
                    BusyIndicator { running: tab.busy; implicitWidth: 22; implicitHeight: 22 }
                    Text {
                        objectName: "busyLabel"
                        text: tab.bridgeReady ? tab.sb.busyLabel : ""
                        color: tab.warnTone
                        font.family: tab.uiFamily
                        font.pixelSize: 12
                    }
                }

                Text {
                    objectName: "feedEmpty"
                    visible: !tab.busy && tab.feed.length === 0
                    text: "Run a brief, host triage or quick lookup to see results here."
                    color: Theme.textDim
                    font.family: tab.uiFamily
                    font.pixelSize: 12
                    wrapMode: Text.Wrap
                    Layout.fillWidth: true
                }

                // Top-pack the title/hint while the (hidden) ScrollView contributes no fill item.
                Item {
                    objectName: "feedSpacer"
                    visible: !feedScroll.visible
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                }

                ScrollView {
                    id: feedScroll
                    objectName: "feedScroll"
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    contentWidth: availableWidth
                    clip: true
                    visible: tab.feed.length > 0

                    ColumnLayout {
                        width: feedScroll.availableWidth
                        spacing: 8
                        Repeater {
                            id: feedRepeater
                            objectName: "feedRepeater"
                            model: tab.feed
                            delegate: Rectangle {
                                id: feedCard
                                required property var modelData
                                readonly property var p: modelData.payload ? modelData.payload : ({})
                                readonly property bool failed: modelData.ok === false
                                readonly property string kind: modelData.kind
                                Layout.fillWidth: true
                                implicitHeight: cardColumn.implicitHeight + 20
                                radius: Theme.controlRadius
                                color: Theme.cardBackground
                                border.width: 1
                                border.color: failed ? tab.dangerTone
                                              : ((kind === "triage" && p.clean === false) ? tab.warnTone : Theme.controlBorder)
                                ColumnLayout {
                                    id: cardColumn
                                    anchors.fill: parent
                                    anchors.margins: 10
                                    spacing: 6

                                    RowLayout {
                                        Layout.fillWidth: true
                                        spacing: 8
                                        SectionTitle {
                                            text: feedCard.modelData.title.toUpperCase()
                                                  + (feedCard.kind === "brief" && feedCard.p.ok === true && feedCard.p.llmUsed === false ? " (NO LLM)" : "")
                                        }
                                        Badge { visible: feedCard.failed; label: "unavailable"; tone: tab.dangerTone }
                                        Item { Layout.fillWidth: true }
                                    }

                                    // Graceful unavailable / error state
                                    Body {
                                        visible: feedCard.failed
                                        text: feedCard.p.error ? feedCard.p.error : "Request failed"
                                        color: tab.dangerTone
                                    }

                                    // Brief synthesis
                                    ColumnLayout {
                                        visible: !feedCard.failed && feedCard.kind === "brief"
                                        Layout.fillWidth: true
                                        spacing: 6
                                        Body { visible: !!feedCard.p.text; text: feedCard.p.text ? feedCard.p.text : "" }
                                        Text {
                                            visible: !!feedCard.p.stats
                                            text: feedCard.p.stats
                                                  ? feedCard.p.stats.entities + " entities \u00B7 " + feedCard.p.stats.edges
                                                    + " edges \u00B7 " + feedCard.p.stats.episodes + " episodes" : ""
                                            color: Theme.textDim
                                            font.family: tab.monoFamily
                                            font.pixelSize: 10
                                        }
                                        AnomalyChips { items: feedCard.p.anomalies ? feedCard.p.anomalies : [] }
                                        Chips { cards: feedCard.p.hostCards ? feedCard.p.hostCards : [] }
                                        SectionTitle { visible: !!feedCard.p.episodeCards && feedCard.p.episodeCards.length > 0; text: "RECENT EPISODES" }
                                        EpisodeList { rows: feedCard.p.episodeCards ? feedCard.p.episodeCards : [] }
                                    }

                                    // Host triage
                                    ColumnLayout {
                                        visible: !feedCard.failed && feedCard.kind === "triage"
                                        Layout.fillWidth: true
                                        spacing: 6
                                        Body {
                                            text: feedCard.p.clean ? "No anomalies detected."
                                                  : (feedCard.p.anomalies ? feedCard.p.anomalies.join("\n") : "")
                                            color: feedCard.p.clean ? tab.okTone : tab.warnTone
                                        }
                                        Chips { cards: feedCard.p.hostCards ? feedCard.p.hostCards : [] }
                                        Body { visible: !!feedCard.p.summary; text: feedCard.p.summary ? feedCard.p.summary : "" }
                                        Repeater {
                                            model: feedCard.kind === "triage" && feedCard.p.investigations ? feedCard.p.investigations : []
                                            delegate: ColumnLayout {
                                                required property var modelData
                                                Layout.fillWidth: true
                                                spacing: 4
                                                Text {
                                                    text: "\u25B8 " + modelData.target
                                                    color: tab.warnTone
                                                    font.family: tab.monoFamily
                                                    font.pixelSize: 11
                                                    font.bold: true
                                                }
                                                MatchList { rows: modelData.dossier }
                                                EpisodeList { rows: modelData.recall }
                                                Text {
                                                    visible: modelData.dossier.length === 0 && modelData.recall.length === 0
                                                    text: modelData.errors.length ? modelData.errors.join("; ") : "No related memory."
                                                    color: Theme.textDim
                                                    font.family: tab.uiFamily
                                                    font.pixelSize: 11
                                                }
                                            }
                                        }
                                    }

                                    // Quick lookup: dossier entity matches + recall episodes
                                    ColumnLayout {
                                        visible: !feedCard.failed && feedCard.kind === "lookup"
                                        Layout.fillWidth: true
                                        spacing: 6
                                        Text {
                                            text: feedCard.p.query ? "\u201C" + feedCard.p.query + "\u201D" : ""
                                            color: tab.infoTone
                                            font.family: tab.monoFamily
                                            font.pixelSize: 11
                                        }
                                        SectionTitle { visible: !!feedCard.p.entities && feedCard.p.entities.length > 0; text: "DOSSIER" }
                                        MatchList { rows: feedCard.p.entities ? feedCard.p.entities : [] }
                                        SectionTitle { visible: !!feedCard.p.episodes && feedCard.p.episodes.length > 0; text: "RECALL" }
                                        EpisodeList { rows: feedCard.p.episodes ? feedCard.p.episodes : [] }
                                        Text {
                                            visible: !!feedCard.p.entities && !!feedCard.p.episodes
                                                     && feedCard.p.entities.length === 0 && feedCard.p.episodes.length === 0
                                            text: "Nothing in memory matches."
                                            color: Theme.textDim
                                            font.family: tab.uiFamily
                                            font.pixelSize: 12
                                        }
                                        Text {
                                            visible: !!feedCard.p.errors && feedCard.p.errors.length > 0
                                            text: feedCard.p.errors ? feedCard.p.errors.join("; ") : ""
                                            color: tab.warnTone
                                            font.family: tab.uiFamily
                                            font.pixelSize: 11
                                            wrapMode: Text.Wrap
                                            Layout.fillWidth: true
                                        }
                                    }

                                    // Remember confirmation
                                    ColumnLayout {
                                        visible: !feedCard.failed && feedCard.kind === "remember"
                                        Layout.fillWidth: true
                                        spacing: 4
                                        Body { text: feedCard.p.text ? feedCard.p.text : "" }
                                        Text {
                                            visible: !!feedCard.p.snippet
                                            text: feedCard.p.snippet ? "\u201C" + feedCard.p.snippet + "\u201D" : ""
                                            color: tab.infoTone
                                            font.family: tab.monoFamily
                                            font.pixelSize: 11
                                            wrapMode: Text.Wrap
                                            Layout.fillWidth: true
                                        }
                                    }

                                    // React signal
                                    Body {
                                        visible: !feedCard.failed && feedCard.kind === "react"
                                        text: feedCard.p.text ? feedCard.p.text : ""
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
