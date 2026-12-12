pragma Singleton
import QtQuick

// 2026-12 视觉改版：深墨底 + 青瓷强调色，卡片圆角与层次统一走这里的令牌。
// 老的令牌名一个都没删（TaskRow/ConfigEditor/AccountSummary 等都还在用），
// 新增的是 brandFrom/brandTo/radiusCard/radiusControl/accentSoft。
QtObject {
    readonly property bool dark: true
    readonly property string fontFamily: Qt.application.font.family

    // 底色与层次
    readonly property color canvas: "#0d1014"
    readonly property color surface: "#151a20"
    readonly property color sidebar: "#10151a"
    readonly property color raised: "#1c232b"
    readonly property color hover: "#232c36"
    readonly property color line: "#2a3340"
    readonly property color subtleLine: "#222a34"

    // 文字
    readonly property color ink: "#eef2f7"
    readonly property color secondary: "#c6d0dc"
    readonly property color muted: "#8b97a6"

    // 强调色（青瓷）
    readonly property color accent: "#6fe3c9"
    readonly property color accentFill: "#16b39b"
    readonly property color accentPressed: "#0f8f7d"
    readonly property color accentSoft: "#0f2b28"
    readonly property color brandFrom: "#1ac7ab"
    readonly property color brandTo: "#0e7c8f"

    // 选中/导航
    readonly property color navigation: "#10322f"
    readonly property color selection: "#123a36"
    readonly property color selectionHover: "#17453f"
    readonly property color selectionLine: "#1e5a52"
    readonly property color track: "#333d4a"

    // 语义色
    readonly property color success: "#86e6c0"
    readonly property color successSurface: "#103528"
    readonly property color error: "#ff9d9d"
    readonly property color warning: "#f0c274"
    readonly property color compulsory: "#ffab5e"
    readonly property color requiredInk: "#241a0c"

    // 圆角
    readonly property int radiusCard: 14
    readonly property int radiusControl: 9
}
