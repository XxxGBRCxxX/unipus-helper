import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

// 2026-12 视觉改版：左侧边栏 + 三个页面（课程任务 / 运行日志 / 关于）。
// 所有 objectName 与交互契约保持原样，自动化脚本按老名字仍能找到控件。
ApplicationWindow {
    id: window
    objectName: "workbenchWindow"
    minimumWidth: 960; minimumHeight: 640
    width: Math.max(minimumWidth, Math.min(1280, Screen.desktopAvailableWidth - 64))
    height: Math.max(minimumHeight, Math.min(840, Screen.desktopAvailableHeight - 64))
    visible: true
    title: "UnipusAI-Helper"
    color: Theme.canvas
    palette.window: Theme.surface
    palette.windowText: Theme.ink
    palette.base: Theme.canvas
    palette.text: Theme.ink
    palette.button: Theme.raised
    palette.buttonText: Theme.ink
    palette.highlight: Theme.accentFill
    palette.highlightedText: "white"
    property int currentPage: 0                 // 0 课程任务 / 1 运行日志 / 2 关于
    readonly property int pageMargin: width < 1100 ? 22 : 30
    readonly property int sidebarWidth: width < 1100 ? 236 : 268
    readonly property bool compactHeight: height < 720
    readonly property var appState: workbench.state
    readonly property var summary: workbench.summary
    readonly property var uploadTasks: (summary && summary.uploadTasks) ? summary.uploadTasks : []
    readonly property bool busy: !!appState.busy
    readonly property var reloader: typeof uiReloader !== "undefined" ? uiReloader : null
    // 本项目的地址：改仓库时只改这两行（README / 关于页 / 更新检查共用同一份口径）
    readonly property string projectUrl: "https://github.com/XxxGBRCxxX/unipus-helper"
    readonly property string projectLabel: "github.com/XxxGBRCxxX/unipus-helper"
    readonly property string versionText: "v" + (window.appState.version || "")
    ConfigEditor { id: settingsWindow; visible: false }
    Component.onCompleted: {
        var p = (typeof initialPage !== "undefined") ? Number(initialPage) : 0
        if (!isNaN(p)) window.currentPage = Math.max(0, Math.min(3, p))
    }

    property bool returnToTasksWhenIdle: false
    property bool updateNoticeDismissed: false

    function finishProcessingNavigation() {
        if (!returnToTasksWhenIdle || !appState || appState.busy) return
        returnToTasksWhenIdle = false
        if (appState.status === "就绪" && !appState.error) currentPage = 0
    }
    onAppStateChanged: finishProcessingNavigation()

    function startProcessing(action) {
        if (!workbench.start(action)) return
        returnToTasksWhenIdle = true
        currentPage = 1
        finishProcessingNavigation()
    }

    function resetTaskPosition() { if (taskList) { taskList.currentIndex = -1; taskList.positionViewAtBeginning() } }
    function focusFirstTask() {
        if (taskList.count === 0) return
        taskList.currentIndex = 0
        taskList.positionViewAtBeginning()
        Qt.callLater(function() {
            const first = taskList.itemAtIndex(0)
            if (first) first.focusTask()
        })
    }
    function clearTaskFilters() {
        searchInput.clear()
        workbench.resetFilters()
        resetTaskPosition()
        searchInput.forceActiveFocus()
    }

    Shortcut { sequences: [StandardKey.Find]; onActivated: { window.currentPage = 0; searchInput.forceActiveFocus(); searchInput.selectAll() } }
    Shortcut { sequence: StandardKey.Quit; onActivated: window.close() }
    Shortcut { sequence: "F5"; enabled: window.reloader !== null; onActivated: window.reloader.reload() }
    Shortcut { sequence: "Ctrl+R"; enabled: window.reloader !== null; onActivated: window.reloader.reload() }
    Shortcut { sequence: "Ctrl+1"; onActivated: window.currentPage = 0 }
    Shortcut { sequence: "Ctrl+2"; onActivated: window.currentPage = 1 }
    Shortcut { sequence: "Ctrl+3"; onActivated: window.currentPage = 2 }
    Shortcut { sequence: "Ctrl+4"; onActivated: window.currentPage = 3 }

    RowLayout {
        anchors.fill: parent; spacing: 0

        // ───────────────── 侧边栏 ─────────────────
        Rectangle {
            Layout.preferredWidth: window.sidebarWidth
            Layout.minimumWidth: Layout.preferredWidth; Layout.maximumWidth: Layout.preferredWidth
            Layout.fillHeight: true; Layout.minimumHeight: 0
            color: Theme.sidebar
            Rectangle { anchors.right: parent.right; width: 1; height: parent.height; color: Theme.line }

            ColumnLayout {
                anchors.fill: parent; anchors.leftMargin: 14; anchors.rightMargin: 12; spacing: 4

                RowLayout {
                    Layout.fillWidth: true; Layout.leftMargin: 4
                    Layout.topMargin: window.compactHeight ? 14 : 22
                    Layout.bottomMargin: window.compactHeight ? 18 : 26; spacing: 12
                    Rectangle {
                        width: 38; height: 38; radius: 12
                        gradient: Gradient {
                            GradientStop { position: 0.0; color: Theme.brandFrom }
                            GradientStop { position: 1.0; color: Theme.brandTo }
                        }
                        Image {
                            anchors.centerIn: parent; source: "icons/app.svg"
                            sourceSize.width: 24; sourceSize.height: 24; width: 24; height: 24
                        }
                    }
                    ColumnLayout {
                        Layout.fillWidth: true; spacing: 3
                        UiText {
                            objectName: "projectName"; text: "UnipusAI-Helper"
                            font.pixelSize: window.width < 1100 ? 15 : 16; font.weight: Font.DemiBold
                            Layout.fillWidth: true; elide: Text.ElideRight
                        }
                        UiText {
                            objectName: "projectVersion"; text: window.versionText
                            color: Theme.accent; font.pixelSize: 12; font.features: { "tnum": 1 }
                            Layout.fillWidth: true
                        }
                    }
                }

                NavItem { objectName: "tasksPage"; Layout.fillWidth: true; text: "课程任务"; iconName: "list"; selected: window.currentPage === 0; onClicked: window.currentPage = 0 }
                NavItem { objectName: "logsPage"; Layout.fillWidth: true; text: "运行日志"; iconName: "logs"; selected: window.currentPage === 1; onClicked: window.currentPage = 1 }
                NavItem { objectName: "aboutPage"; Layout.fillWidth: true; text: "关于"; iconName: "info"; selected: window.currentPage === 2; onClicked: window.currentPage = 2 }
                NavItem { objectName: "settingsPage"; Layout.fillWidth: true; text: "配置"; iconName: "page"; selected: false; onClicked: { settingsWindow.show(); settingsWindow.raise(); settingsWindow.requestActivate() } }

                Rectangle { Layout.fillWidth: true; height: 1; color: Theme.line; Layout.topMargin: 14; Layout.bottomMargin: 12 }

                RowLayout {
                    Layout.fillWidth: true; Layout.leftMargin: 8; Layout.rightMargin: 8; Layout.bottomMargin: 8
                    UiText { text: "课程目录"; color: Theme.secondary; font.pixelSize: 13; font.weight: Font.Medium; Layout.fillWidth: true }
                    UiText { text: workbench.units.length ? workbench.units.length + " 个单元" : "待扫描"; color: Theme.muted; font.pixelSize: 12 }
                }
                NavItem {
                    objectName: "allUnits"; Layout.fillWidth: true; text: "全部单元"; iconName: "layers"
                    selected: window.currentPage === 0 && workbench.activeUnit === "all"
                    count: summary.total > 0 ? summary.total : ""
                    onClicked: { workbench.chooseUnit("all"); window.currentPage = 0; window.resetTaskPosition() }
                }
                ListView {
                    id: unitList; objectName: "unitList"
                    Layout.fillHeight: true; Layout.fillWidth: true; Layout.minimumHeight: 0
                    Layout.topMargin: 8; clip: true; spacing: 4; model: workbench.units
                    delegate: Button {
                        id: unitButton
                        required property var modelData
                        readonly property bool selected: workbench.activeUnit === modelData.name && window.currentPage === 0
                        objectName: "unit_" + modelData.name
                        width: unitList.width; height: 62
                        leftPadding: 12; rightPadding: 12; hoverEnabled: true
                        Accessible.name: modelData.name + "，已完成 " + modelData.done + " / " + modelData.total
                        onClicked: { workbench.chooseUnit(modelData.name); window.currentPage = 0; window.resetTaskPosition() }
                        HoverHandler { cursorShape: Qt.PointingHandCursor }
                        background: Rectangle {
                            radius: Theme.radiusControl
                            color: unitButton.selected ? Theme.navigation : unitButton.hovered ? Theme.hover : "transparent"
                            border.width: unitButton.selected || unitButton.activeFocus ? 1 : 0
                            border.color: unitButton.activeFocus ? Theme.accent : Theme.selectionLine
                        }
                        contentItem: ColumnLayout {
                            spacing: 7
                            RowLayout {
                                Layout.fillWidth: true; spacing: 8
                                UiText { text: unitButton.modelData.name; font.pixelSize: 14; font.weight: Font.Medium; Layout.fillWidth: true; elide: Text.ElideRight }
                                UiText {
                                    text: unitButton.modelData.done + "/" + unitButton.modelData.total
                                    font.pixelSize: 12; color: unitButton.selected ? Theme.accent : Theme.secondary
                                    font.features: { "tnum": 1 }
                                }
                            }
                            RowLayout {
                                Layout.fillWidth: true; spacing: 8
                                UiText {
                                    text: (unitButton.modelData.total - unitButton.modelData.done) + " 项未完成"
                                    font.pixelSize: 12; color: Theme.muted; Layout.fillWidth: true
                                }
                                ProgressTrack { Layout.preferredWidth: 64; implicitHeight: 4; value: unitButton.modelData.done / Math.max(1, unitButton.modelData.total); Accessible.ignored: true }
                            }
                        }
                        ToolTip.visible: hovered && modelData.title !== ""
                        ToolTip.text: modelData.title
                        ToolTip.delay: 650
                    }
                    ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }
                }

                // 底部状态条：状态点 + 当前状态 + 版本
                Rectangle {
                    Layout.fillWidth: true; Layout.bottomMargin: 12; Layout.topMargin: 8
                    implicitHeight: statusRow.implicitHeight + 16
                    radius: Theme.radiusControl; color: Theme.raised; border.color: Theme.subtleLine
                    RowLayout {
                        id: statusRow
                        anchors.fill: parent; anchors.leftMargin: 12; anchors.rightMargin: 12; spacing: 8
                        Rectangle {
                            width: 8; height: 8; radius: 4
                            color: window.busy ? Theme.accent : window.appState.error ? Theme.error
                                   : window.appState.ready ? Theme.success : Theme.muted
                        }
                        UiText {
                            objectName: "sidebarStatus"
                            text: window.appState.status || "启动中"
                            font.pixelSize: 12; color: Theme.secondary; Layout.fillWidth: true; elide: Text.ElideRight
                        }
                        UiText { text: window.versionText; font.pixelSize: 11; color: Theme.muted; font.features: { "tnum": 1 } }
                    }
                }
            }
        }

        // ───────────────── 主区域 ─────────────────
        ColumnLayout {
            Layout.fillWidth: true; Layout.fillHeight: true; Layout.minimumWidth: 0; Layout.minimumHeight: 0
            Layout.leftMargin: window.pageMargin; Layout.rightMargin: window.pageMargin; spacing: 0

            RowLayout {
                Layout.fillWidth: true; Layout.preferredHeight: window.compactHeight ? 64 : 76
                Layout.topMargin: window.compactHeight ? 16 : 24; Layout.bottomMargin: window.compactHeight ? 14 : 20; spacing: 24
                ColumnLayout {
                    Layout.fillWidth: true; Layout.minimumWidth: 0; spacing: 5
                    UiText {
                        objectName: "pageEyebrow"
                        text: window.currentPage === 2 ? "关于本项目" : window.currentPage === 1 ? "运行记录" : "课程工作台"
                        color: Theme.accent; font.pixelSize: 12; font.weight: Font.Medium
                        font.letterSpacing: 1.2; Layout.fillWidth: true
                    }
                    UiText {
                        text: window.currentPage === 2 ? "关于" : window.currentPage === 1 ? "运行日志" : workbench.activeUnit === "all" ? "全部课程任务" : workbench.activeUnit
                        font.pixelSize: window.compactHeight ? 28 : 32; font.weight: Font.DemiBold; Layout.fillWidth: true; elide: Text.ElideRight
                    }
                    UiText {
                        visible: window.currentPage === 0 && summary.unitTitle !== ""
                        text: summary.unitTitle; color: Theme.secondary; font.pixelSize: 13; Layout.fillWidth: true; elide: Text.ElideRight
                    }
                    UiText {
                        visible: window.currentPage === 2
                        text: "版本信息、项目地址与致谢"; color: Theme.muted; font.pixelSize: 13; Layout.fillWidth: true
                    }
                }
                AccountSummary {
                    objectName: "accountDetails"; Layout.fillWidth: false; Layout.preferredWidth: window.width < 1100 ? 296 : 352
                    Layout.minimumWidth: 296; Layout.maximumWidth: Layout.preferredWidth
                    account: window.appState.account; model: window.appState.model; status: window.appState.status
                    apiConfigured: !!window.appState.apiConfigured; apiTesting: !!window.appState.apiTesting
                    apiStatus: window.appState.apiStatus || ""; apiOk: !!window.appState.apiOk; apiFail: !!window.appState.apiFail
                    busy: window.busy; ready: !!window.appState.ready; hasError: !!window.appState.error
                    onTestApiRequested: workbench.testApi()
                }
            }

            Rectangle {
                objectName: "updateBanner"
                visible: !!window.appState.updateAvailable && !window.updateNoticeDismissed
                Layout.fillWidth: true; Layout.bottomMargin: window.compactHeight ? 12 : 16
                implicitHeight: updateBannerText.implicitHeight + 20
                color: Theme.surface; radius: Theme.radiusControl; border.color: Theme.accent
                RowLayout {
                    anchors.fill: parent; anchors.margins: 10; spacing: 12
                    Icon { name: "info"; Layout.preferredWidth: 16; Layout.preferredHeight: 16 }
                    UiText {
                        id: updateBannerText
                        objectName: "updateBannerText"
                        text: "发现新版本 v" + window.appState.latestVersion + "（当前 v" + window.appState.version
                              + "），请 git pull 更新 · " + window.appState.updateUrl
                        color: Theme.secondary; font.pixelSize: 13; wrapMode: Text.Wrap; Layout.fillWidth: true
                    }
                    ActionButton {
                        objectName: "dismissUpdateBanner"; iconName: "close"; quiet: true
                        Accessible.name: "关闭更新提示"
                        onClicked: window.updateNoticeDismissed = true
                    }
                }
            }

            CourseOverview {
                objectName: "courseOverview"; visible: window.currentPage === 0
                Layout.fillWidth: true; Layout.bottomMargin: window.compactHeight ? 12 : 16
                counts: summary.counts
                leafCounts: summary.leaves || ({ done: 0, pending: 0, total: 0, excluded: 0 })
                compact: window.width < 1100 || window.compactHeight
            }
            Rectangle {
                objectName: "uploadSummary"
                visible: window.currentPage === 0 && window.uploadTasks.length > 0
                Layout.fillWidth: true; Layout.bottomMargin: window.compactHeight ? 12 : 16
                implicitHeight: uploadColumn.implicitHeight + 20
                color: Theme.surface; radius: Theme.radiusControl; border.color: Theme.warning
                ColumnLayout {
                    id: uploadColumn
                    anchors.fill: parent; anchors.margins: 10; spacing: 4
                    UiText {
                        objectName: "uploadSummaryTitle"
                        text: "需你手动上传：" + window.uploadTasks.length + " 个任务"
                        color: Theme.warning; font.pixelSize: 14; font.weight: Font.DemiBold
                        Layout.fillWidth: true
                    }
                    Repeater {
                        model: window.uploadTasks
                        UiText {
                            Layout.fillWidth: true; Layout.minimumWidth: 0
                            text: modelData.unit + " / " + modelData.title + " / " + modelData.section
                                  + ((modelData.notes && modelData.notes.length > 0)
                                     ? "　其他未完成：" + modelData.notes.join("；") : "")
                            color: Theme.secondary; font.pixelSize: 12
                        }
                    }
                }
            }

            RowLayout {
                Layout.fillWidth: true; Layout.bottomMargin: window.compactHeight ? 12 : 16; spacing: 10
                ActionButton {
                    objectName: "scanAll"; visible: window.currentPage === 0; text: "扫描全部单元"; iconName: "refresh"; implicitHeight: window.compactHeight ? 36 : 40
                    primary: true; leftPadding: 18; rightPadding: 18
                    hint: "读取当前教材全部单元的任务"; enabled: window.appState.ready && !window.busy; onClicked: workbench.start("scan")
                }
                ActionButton {
                    objectName: "scanUnit"; visible: window.currentPage === 0; text: "扫描当前单元"; iconName: "layers"; implicitHeight: window.compactHeight ? 36 : 40
                    hint: "读取课程浏览器当前所在的单元"; enabled: window.appState.ready && !window.busy; onClicked: workbench.start("scan_unit")
                }
                ActionButton {
                    objectName: "processPage"; visible: window.currentPage === 0; text: "处理当前页"; iconName: "page"; implicitHeight: window.compactHeight ? 36 : 40
                    hint: "直接处理课程浏览器中已打开的题目"; enabled: window.appState.ready && !window.busy; onClicked: quickDialog.open()
                }
                UiText { visible: window.currentPage === 1; text: (window.appState.logs || []).length + " 条日志"; font.pixelSize: 13; color: Theme.muted }
                Item { Layout.fillWidth: true }
                ActionButton {
                    objectName: "reloadUiButton"; visible: window.currentPage === 0; text: "重载界面"; iconName: "refresh"; quiet: true
                    implicitHeight: window.compactHeight ? 36 : 40
                    enabled: window.reloader !== null
                    hint: "重新加载 QML 界面（F5 / Ctrl+R）；开发模式下 QML/Python 变更也会自动重载"
                    onClicked: window.reloader.reload()
                }
                ActionButton {
                    objectName: "restartBrowser"; visible: window.currentPage === 0; text: "重启浏览器"; iconName: "refresh"; quiet: true
                    implicitHeight: window.compactHeight ? 36 : 40
                    enabled: !window.busy; onClicked: workbench.restartBrowser()
                }
                ActionButton { objectName: "copyLogs"; visible: window.currentPage === 1; enabled: (window.appState.logs || []).length > 0; text: "复制日志"; iconName: "copy"; implicitHeight: 40; onClicked: workbench.copyLogs() }
            }

            Rectangle {
                visible: !!window.appState.error || workbench.notice !== "" || (window.reloader !== null && window.reloader.status !== "")
                Layout.fillWidth: true; implicitHeight: noticeText.implicitHeight + 24; Layout.bottomMargin: 12
                color: Theme.surface; radius: Theme.radiusControl; border.color: Theme.line
                RowLayout {
                    anchors.fill: parent; anchors.margins: 12; spacing: 12
                    UiText {
                        id: noticeText
                        text: workbench.notice || window.appState.error || (window.reloader !== null ? window.reloader.status : "")
                        color: window.appState.error || (window.reloader !== null && window.reloader.failed) ? Theme.error : Theme.secondary
                        font.pixelSize: 13; wrapMode: Text.Wrap; Layout.fillWidth: true
                    }
                    ActionButton {
                        visible: workbench.notice !== "" || (window.reloader !== null && window.reloader.status !== "")
                        iconName: "close"; quiet: true; Accessible.name: "关闭提示"
                        onClicked: { workbench.dismissNotice(); if (window.reloader !== null) window.reloader.dismissStatus() }
                    }
                }
            }

            // ───────── 任务表 ─────────
            Rectangle {
                objectName: "taskSurface"; visible: window.currentPage === 0
                Layout.fillWidth: true; Layout.fillHeight: true; Layout.minimumHeight: 0; Layout.minimumWidth: 0
                color: Theme.surface; radius: Theme.radiusCard; border.color: Theme.line
                ColumnLayout {
                    anchors.fill: parent; anchors.margins: 1; spacing: 0
                    Item {
                        Layout.fillWidth: true; Layout.preferredHeight: window.compactHeight ? 52 : 58
                        RowLayout {
                            anchors.fill: parent; anchors.leftMargin: 14; anchors.rightMargin: 14; spacing: 12
                            RowLayout {
                                spacing: 6
                                Repeater {
                                    model: [{key:"all",title:"全部"},{key:"pending",title:"未完成"},{key:"required",title:"必修"},{key:"done",title:"已完成"}]
                                    Button {
                                        id: filterButton
                                        required property var modelData
                                        readonly property bool selected: workbench.activeFilter === modelData.key
                                        objectName: "filter_" + modelData.key
                                        implicitWidth: filterText.implicitWidth + 22; implicitHeight: 32; hoverEnabled: true
                                        onClicked: { workbench.chooseFilter(modelData.key); window.resetTaskPosition() }
                                        HoverHandler { cursorShape: Qt.PointingHandCursor }
                                        Accessible.name: modelData.title
                                        background: Rectangle {
                                            radius: Theme.radiusControl
                                            color: filterButton.selected ? Theme.navigation : filterButton.hovered ? Theme.hover : "transparent"
                                            border.width: filterButton.selected || filterButton.activeFocus ? 1 : 0
                                            border.color: filterButton.activeFocus ? Theme.accent : Theme.selectionLine
                                        }
                                        contentItem: UiText {
                                            id: filterText
                                            text: filterButton.modelData.title + "  " + summary.counts[filterButton.modelData.key]
                                            font.pixelSize: 13
                                            font.weight: filterButton.selected ? Font.DemiBold : Font.Medium
                                            color: filterButton.modelData.key === "required" ? Theme.compulsory : filterButton.selected ? Theme.ink : Theme.secondary
                                            horizontalAlignment: Text.AlignHCenter
                                        }
                                    }
                                }
                            }
                            Item { Layout.fillWidth: true }
                            TextField {
                                id: searchInput; objectName: "taskSearch"
                                Layout.preferredWidth: window.width < 1100 ? 160 : 240; Layout.minimumWidth: 120
                                implicitHeight: 32; placeholderText: "搜索任务"; color: Theme.ink; placeholderTextColor: Theme.muted
                                font.family: Theme.fontFamily; font.weight: Font.Medium; font.pixelSize: 13
                                font.hintingPreference: Font.PreferFullHinting; renderType: Text.NativeRendering
                                leftPadding: 32; rightPadding: 28; selectByMouse: true
                                Accessible.name: "搜索任务"; onTextChanged: { workbench.search(text); window.resetTaskPosition() }
                                Keys.onEscapePressed: { if (text !== "") clear(); else window.focusFirstTask() }
                                Keys.onReturnPressed: window.focusFirstTask()
                                Keys.onEnterPressed: window.focusFirstTask()
                                Keys.onDownPressed: window.focusFirstTask()
                                background: Rectangle { radius: Theme.radiusControl; color: Theme.raised; border.width: 1; border.color: searchInput.activeFocus ? Theme.accent : Theme.line }
                                Icon { x: 9; anchors.verticalCenter: parent.verticalCenter; name: "search"; width: 15; height: 15 }
                                ActionButton { objectName: "clearSearch"; anchors.right: parent.right; anchors.verticalCenter: parent.verticalCenter; width: 28; height: 28; leftPadding: 6; rightPadding: 6; visible: searchInput.text !== ""; quiet: true; iconName: "close"; Accessible.name: "清空搜索"; hint: "清空搜索（Esc）"; onClicked: { searchInput.clear(); searchInput.forceActiveFocus() } }
                            }
                        }
                    }
                    Rectangle {
                        Layout.fillWidth: true; Layout.preferredHeight: 38; color: Theme.raised
                        RowLayout {
                            anchors.fill: parent; anchors.leftMargin: 24; anchors.rightMargin: 16; spacing: 12
                            UiCheck {
                                objectName: "selectAllTasks"; text: "全选 · " + summary.selectableVisible + " 项"
                                hint: "仅选择当前列表中的可选任务，不影响其他单元或被筛选隐藏的选择"
                                checkState: summary.allChecked ? Qt.Checked : summary.someChecked ? Qt.PartiallyChecked : Qt.Unchecked
                                enabled: !window.busy && summary.selectableVisible > 0; onClicked: workbench.toggleVisible()
                            }
                            Item { Layout.fillWidth: true }
                            ActionButton { objectName: "selectPending"; text: "选择未完成必修"; accented: true; quiet: true; implicitHeight: 32; hint: "只调整当前列表，不影响隐藏任务的选择"; enabled: !window.busy && summary.selectableVisible > 0; onClicked: workbench.selectVisible("pending") }
                            Rectangle { width: 1; height: 16; color: Theme.line }
                            ActionButton { objectName: "clearSelection"; text: "清空全部选择"; hint: "清空所有单元的选择，包括筛选隐藏的任务"; quiet: true; implicitHeight: 32; enabled: !window.busy && summary.selected > 0; onClicked: workbench.clearSelection() }
                        }
                    }
                    Rectangle {
                        Layout.fillWidth: true; Layout.preferredHeight: 34; color: Theme.surface
                        Rectangle { anchors.bottom: parent.bottom; width: parent.width; height: 1; color: Theme.line }
                        RowLayout {
                            anchors.fill: parent; anchors.leftMargin: 60; anchors.rightMargin: 24; spacing: 16
                            UiText { text: "任务名称"; color: Theme.muted; font.pixelSize: 12; Layout.fillWidth: true }
                            UiText { text: "要求"; color: Theme.muted; font.pixelSize: 12; Layout.preferredWidth: 48; horizontalAlignment: Text.AlignHCenter }
                            UiText { text: "计分"; color: Theme.muted; font.pixelSize: 12; Layout.preferredWidth: 64; horizontalAlignment: Text.AlignHCenter }
                            UiText { text: "分数"; color: Theme.muted; font.pixelSize: 12; Layout.preferredWidth: 64; horizontalAlignment: Text.AlignHCenter }
                            UiText { text: "状态"; color: Theme.muted; font.pixelSize: 12; Layout.preferredWidth: 72; horizontalAlignment: Text.AlignHCenter }
                        }
                    }
                    ListView {
                        id: taskList; objectName: "taskList"
                        Layout.fillWidth: true; Layout.fillHeight: true; Layout.minimumHeight: 0; Layout.bottomMargin: 8
                        clip: true; model: taskModel; currentIndex: -1
                        boundsBehavior: Flickable.StopAtBounds
                        delegate: TaskRow { width: taskList.width; editable: !window.busy }
                        ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }
                        ColumnLayout {
                            anchors.centerIn: parent; width: Math.min(400, parent.width - 64); spacing: 12
                            visible: taskList.count === 0
                            UiText { text: summary.total ? "没有匹配的任务" : window.appState.ready ? "还没有课程任务" : "等待 U 校园登录"; font.pixelSize: 18; font.weight: Font.Medium; Layout.fillWidth: true; horizontalAlignment: Text.AlignHCenter }
                            UiText { text: summary.total ? "试试其他关键词，或清除搜索与筛选" : window.appState.ready ? "在课程浏览器中打开目录，然后扫描课程" : "请在课程浏览器中完成登录"; color: Theme.muted; font.pixelSize: 13; Layout.fillWidth: true; horizontalAlignment: Text.AlignHCenter; wrapMode: Text.Wrap }
                            ActionButton {
                                objectName: "resetTaskFilters"; visible: summary.total > 0
                                Layout.alignment: Qt.AlignHCenter; text: "清除搜索与筛选"; hint: "保留当前单元和已选任务"
                                onClicked: window.clearTaskFilters()
                            }
                        }
                    }
                }
            }

            // ───────── 运行日志 ─────────
            Rectangle {
                visible: window.currentPage === 1; Layout.fillWidth: true; Layout.fillHeight: true; Layout.minimumHeight: 0
                color: Theme.surface; radius: Theme.radiusCard; border.color: Theme.line
                LogView { id: activity; objectName: "allActivity"; anchors.fill: parent; anchors.margins: 12; entries: window.appState.logs || [] }
                ActionButton {
                    objectName: "latestLogs"; visible: !activity.followTail && !activity.atYEnd && activity.count > 0
                    anchors.right: parent.right; anchors.bottom: parent.bottom; anchors.margins: 24
                    text: "回到最新"; onClicked: { activity.followTail = true; activity.followLatest() }
                }
            }

            // ───────── 关于 ─────────
            Flickable {
                id: aboutScroll; objectName: "aboutScroll"
                visible: window.currentPage === 2
                Layout.fillWidth: true; Layout.fillHeight: true; Layout.minimumHeight: 0
                contentWidth: width; contentHeight: aboutColumn.implicitHeight + 4
                clip: true; boundsBehavior: Flickable.StopAtBounds
                ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }

                Column {
                    id: aboutColumn
                    width: aboutScroll.width; spacing: 14

                    // 品牌卡
                    Rectangle {
                        width: parent.width; radius: Theme.radiusCard
                        implicitHeight: brandBody.implicitHeight + 40
                        color: Theme.surface; border.color: Theme.line
                        Rectangle {
                            anchors.fill: parent; radius: parent.radius; opacity: 0.12
                            gradient: Gradient {
                                orientation: Gradient.Horizontal
                                GradientStop { position: 0.0; color: Theme.brandFrom }
                                GradientStop { position: 1.0; color: "transparent" }
                            }
                        }
                        RowLayout {
                            id: brandBody
                            x: 22; y: 20; width: parent.width - 44; spacing: 16
                            Rectangle {
                                width: 56; height: 56; radius: 16
                                gradient: Gradient {
                                    GradientStop { position: 0.0; color: Theme.brandFrom }
                                    GradientStop { position: 1.0; color: Theme.brandTo }
                                }
                                Image {
                                    anchors.centerIn: parent; source: "icons/app.svg"
                                    sourceSize.width: 34; sourceSize.height: 34; width: 34; height: 34
                                }
                            }
                            ColumnLayout {
                                Layout.fillWidth: true; Layout.minimumWidth: 0; spacing: 5
                                RowLayout {
                                    Layout.fillWidth: true; spacing: 8
                                    UiText {
                                        objectName: "aboutName"; text: "UnipusAI-Helper"
                                        font.pixelSize: 20; font.weight: Font.DemiBold; Layout.fillWidth: true
                                    }
                                    Rectangle {
                                        implicitWidth: aboutVersion.implicitWidth + 16; implicitHeight: 22; radius: 11
                                        color: Theme.accentSoft; border.color: Theme.accent
                                        UiText {
                                            id: aboutVersion; anchors.centerIn: parent
                                            text: window.versionText; color: Theme.accent; font.pixelSize: 12
                                            font.features: { "tnum": 1 }
                                        }
                                    }
                                }
                                UiText {
                                    Layout.fillWidth: true; wrapMode: Text.Wrap
                                    text: "U 校园桌面刷课助手 · Windows 版 · 二次开发分支（算法层 + 协议直提）"
                                    color: Theme.secondary; font.pixelSize: 13
                                }
                                RowLayout {
                                    Layout.fillWidth: true; spacing: 14
                                    UiText { text: "状态：" + (window.appState.status || "启动中"); color: Theme.muted; font.pixelSize: 12 }
                                    UiText { text: "模型：" + (window.appState.model || "未配置"); color: Theme.muted; font.pixelSize: 12 }
                                    Item { Layout.fillWidth: true }
                                }
                            }
                        }
                    }

                    // 项目地址卡
                    Rectangle {
                        width: parent.width; radius: Theme.radiusCard
                        implicitHeight: addressBody.implicitHeight + 40
                        color: Theme.surface; border.color: Theme.subtleLine
                        ColumnLayout {
                            id: addressBody
                            x: 22; y: 20; width: parent.width - 44; spacing: 10
                            RowLayout {
                                Layout.fillWidth: true; spacing: 8
                                Icon { name: "github"; Layout.preferredWidth: 18; Layout.preferredHeight: 18 }
                                UiText { objectName: "githubLabel"; text: "项目地址"; font.pixelSize: 15; font.weight: Font.DemiBold; Layout.fillWidth: true }
                            }
                            Rectangle {
                                Layout.fillWidth: true; implicitHeight: 42; radius: Theme.radiusControl
                                color: Theme.canvas; border.color: Theme.line
                                TextEdit {
                                    objectName: "githubAddress"
                                    anchors.fill: parent; anchors.leftMargin: 14; anchors.rightMargin: 10
                                    anchors.topMargin: 11
                                    text: window.projectLabel
                                    readOnly: true; selectByMouse: true; textFormat: TextEdit.PlainText
                                    wrapMode: TextEdit.NoWrap
                                    clip: true
                                    font.family: Theme.fontFamily; font.pixelSize: 13; font.weight: Font.Medium
                                    font.hintingPreference: Font.PreferFullHinting; renderType: TextEdit.NativeRendering
                                    color: Theme.accent; selectedTextColor: "white"; selectionColor: Theme.accentFill
                                    Accessible.name: "项目地址：" + text
                                }
                            }
                            RowLayout {
                                Layout.fillWidth: true; spacing: 10
                                ActionButton {
                                    objectName: "copyProjectUrl"; text: "复制地址"; iconName: "copy"; implicitHeight: 34
                                    hint: "把项目地址复制到剪贴板"
                                    onClicked: { workbench.copyText(window.projectUrl); }
                                }
                                ActionButton {
                                    objectName: "openProjectUrl"; text: "在浏览器打开"; iconName: "refresh"; primary: true; implicitHeight: 34
                                    hint: "用系统默认浏览器打开本项目主页"
                                    onClicked: Qt.openUrlExternally(window.projectUrl)
                                }
                                Item { Layout.fillWidth: true }
                                UiText {
                                    objectName: "copyUrlHint"
                                    visible: workbench.notice !== ""
                                    text: workbench.notice; color: Theme.success; font.pixelSize: 12
                                }
                            }
                            UiText {
                                Layout.fillWidth: true; wrapMode: Text.Wrap
                                text: "遇到问题、想提需求，或者想看每次改了什么都从这里进；更新也发在这个仓库。"
                                color: Theme.muted; font.pixelSize: 12
                            }
                        }
                    }

                    // 版本与更新卡
                    Rectangle {
                        width: parent.width; radius: Theme.radiusCard
                        implicitHeight: updateBody.implicitHeight + 40
                        color: Theme.surface; border.color: Theme.subtleLine
                        ColumnLayout {
                            id: updateBody
                            x: 22; y: 20; width: parent.width - 44; spacing: 10
                            UiText { text: "版本与更新"; font.pixelSize: 15; font.weight: Font.DemiBold; Layout.fillWidth: true }
                            GridLayout {
                                Layout.fillWidth: true; columns: 2; columnSpacing: 40; rowSpacing: 8
                                UiText { text: "当前版本"; color: Theme.muted; font.pixelSize: 13 }
                                UiText { objectName: "aboutCurrentVersion"; text: window.versionText; font.pixelSize: 13; font.features: { "tnum": 1 } }
                                UiText { text: "最新版本"; color: Theme.muted; font.pixelSize: 13 }
                                UiText {
                                    objectName: "aboutLatestVersion"
                                    text: window.appState.latestVersion ? "v" + window.appState.latestVersion : "未检查"
                                    color: window.appState.updateAvailable ? Theme.accent : Theme.secondary; font.pixelSize: 13
                                    font.features: { "tnum": 1 }
                                }
                                UiText { text: "运行模式"; color: Theme.muted; font.pixelSize: 13 }
                                UiText { text: window.appState.apiConfigured ? "AI 接口已配置" : "AI 接口未配置"; font.pixelSize: 13; color: window.appState.apiConfigured ? Theme.secondary : Theme.warning }
                            }
                        }
                    }

                    // 致谢与许可
                    Rectangle {
                        width: parent.width; radius: Theme.radiusCard
                        implicitHeight: creditBody.implicitHeight + 40
                        color: Theme.surface; border.color: Theme.subtleLine
                        ColumnLayout {
                            id: creditBody
                            x: 22; y: 20; width: parent.width - 44; spacing: 8
                            UiText { text: "致谢与许可"; font.pixelSize: 15; font.weight: Font.DemiBold; Layout.fillWidth: true }
                            UiText {
                                Layout.fillWidth: true; wrapMode: Text.Wrap
                                text: "本项目基于 UnipusAI-Helper 二次开发，原作者 YSJohnson；在此之上补了算法层（答案对齐 / 提交节流 / 完成度估算）、协议直提与界面改版。"
                                color: Theme.secondary; font.pixelSize: 13; lineHeight: 1.35
                            }
                            UiText {
                                Layout.fillWidth: true; wrapMode: Text.Wrap
                                text: "许可：AGPL-3.0。仅用于个人学习与研究，请遵守所在学校的课程与考试规定，不要用于代刷、代考等用途。"
                                color: Theme.muted; font.pixelSize: 12; lineHeight: 1.35
                            }
                        }
                    }
                    Item { width: parent.width; height: 8 }
                }
            }

            // ───────── 底部操作条 ─────────
            Rectangle {
                objectName: "taskActions"; visible: window.currentPage === 0 || window.busy
                Layout.fillWidth: true; Layout.preferredHeight: window.compactHeight ? 64 : 76
                Layout.topMargin: window.compactHeight ? 12 : 16; Layout.bottomMargin: 16
                radius: Theme.radiusCard; color: Theme.surface; border.color: Theme.subtleLine
                RowLayout {
                    anchors.fill: parent; anchors.leftMargin: 20; anchors.rightMargin: 16; spacing: window.width < 1100 ? 16 : 20
                    Rectangle {
                        visible: window.width >= 1100; width: 30; height: 30; radius: 8
                        gradient: Gradient {
                            GradientStop { position: 0.0; color: Theme.brandFrom }
                            GradientStop { position: 1.0; color: Theme.brandTo }
                        }
                        Icon { anchors.centerIn: parent; name: window.busy ? "play" : "check"; width: 20; height: 20; white: true; visible: window.busy || summary.selected > 0 }
                    }
                    ColumnLayout {
                        Layout.fillWidth: true; Layout.minimumWidth: 0; spacing: 4
                        UiText {
                            text: window.busy ? (window.appState.progress.total > 0 ? "已完成 " + window.appState.progress.completed + " / " + window.appState.progress.total + " 项" : window.appState.status) : summary.selected ? "已选择 " + summary.selected + " 项任务" : "选择需要处理的任务"
                            font.pixelSize: 16; font.weight: Font.DemiBold; Layout.fillWidth: true; elide: Text.ElideRight
                        }
                        UiText {
                            objectName: "selectionDetails"
                            visible: !window.busy
                            text: summary.selectedHidden > 0 ? "当前列表 " + summary.selectedVisible + " 项，另有 " + summary.selectedHidden + " 项已选"
                                  : summary.selectedUnits > 1 ? "来自 " + summary.selectedUnits + " 个单元" : "点击整行勾选 · 空格切换"
                            font.pixelSize: 13; color: summary.selectedHidden > 0 ? Theme.secondary : Theme.muted; Layout.fillWidth: true
                            HoverHandler { id: selectionHint }
                            ToolTip.visible: selectionHint.hovered
                            ToolTip.text: summary.selectedHidden > 0 ? "另有 " + summary.selectedHidden + " 项已选任务位于其他单元或被当前筛选隐藏，开始处理时也会包含这些任务" : "点击整行勾选；↑↓ 移动；空格或回车切换；Ctrl+A 全选当前列表"
                            ToolTip.delay: 650
                        }
                        ProgressTrack {
                            visible: window.busy && window.appState.progress.total > 0
                            Layout.fillWidth: true; Layout.maximumWidth: 240; implicitHeight: 4
                            value: window.appState.progress.completed / Math.max(1, window.appState.progress.total)
                        }
                    }
                    UiCheck { objectName: "excludeUngraded"; visible: window.currentPage === 0; text: "排除不计分题目"; hint: "开启后取消并禁止选择明确不计分的任务，计分待确认的任务仍可选择"; checked: !!window.appState.excludeUngraded; enabled: !window.busy; onClicked: workbench.excludeUngraded(checked) }
                    Rectangle { visible: window.currentPage === 0; width: 1; height: 24; color: Theme.line }
                    ActionButton {
                        objectName: "startTasks"; Layout.preferredWidth: window.width < 1100 ? 136 : 164; implicitHeight: window.compactHeight ? 40 : 44
                        text: window.appState.status === "正在停止" ? "正在停止…" : window.busy ? "停止处理" : "开始处理"
                        iconName: window.busy ? "stop" : "play"; primary: !window.busy; destructive: window.busy
                        enabled: window.appState.status !== "正在停止" && (window.busy || (window.appState.ready && summary.selected > 0))
                        onClicked: window.busy ? workbench.stop() : window.startProcessing("run")
                    }
                }
            }
            Item { visible: window.currentPage === 1 && !window.busy; Layout.preferredHeight: 24 }
        }
    }

    Dialog {
        id: quickDialog; objectName: "quickDialog"; modal: true
        closePolicy: Popup.CloseOnEscape
        onOpened: cancelQuick.forceActiveFocus()
        anchors.centerIn: parent; width: 456; padding: 24
        header: UiText { text: "处理当前页"; font.pixelSize: 20; font.weight: Font.Medium; padding: 24; bottomPadding: 8 }
        onAccepted: window.startProcessing("quick")
        background: Rectangle { color: Theme.surface; radius: 16; border.color: Theme.line }
        ColumnLayout {
            width: parent.width; spacing: 24
            UiText { Layout.fillWidth: true; text: "确认处理浏览器当前打开的题目？"; wrapMode: Text.Wrap; lineHeight: 1.5; color: Theme.secondary }
            RowLayout {
                Layout.fillWidth: true; spacing: 8
                Item { Layout.fillWidth: true }
                ActionButton { id: cancelQuick; objectName: "cancelQuick"; text: "取消"; onClicked: quickDialog.reject() }
                ActionButton { objectName: "confirmQuick"; text: "处理当前页"; primary: true; enabled: window.appState.ready && !window.busy; onClicked: quickDialog.accept() }
            }
        }
    }
}
