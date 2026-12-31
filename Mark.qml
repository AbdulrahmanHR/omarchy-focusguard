import QtQuick
import QtQuick.Shapes

// FocusGuard's own icon: a peak, for focus, and the water below it, for chill.
// "peak" draws just that, "badge" cuts the same out of a disc. The same drawings
// as assets/*.svg and MARKS in web/app.js.
Item {
  id: root

  property string icon: "peak"
  property color color: "white"
  property real size: 24

  readonly property string peak: "M3.628 14.554A0.506 0.506 0 0 1 3.224 13.743L10.859 3.624A1.426 1.426 0 0 1 13.141 3.624L20.776 13.743A0.506 0.506 0 0 1 20.372 14.554z"
  readonly property string water: "M6.204 16.532H17.796A0.828 0.828 0 0 1 17.796 18.188H6.204A0.828 0.828 0 0 1 6.204 16.532zM9.332 19.476H14.668A0.828 0.828 0 0 1 14.668 21.132H9.332A0.828 0.828 0 0 1 9.332 19.476z"
  readonly property string disc: "M12 0A12 12 0 0 1 12 24A12 12 0 0 1 12 0z"

  implicitWidth: size
  implicitHeight: size
  width: size
  height: size

  // The bar fits an icon by what it paints. This makes that the whole canvas for
  // both icons, so the mountain is as large in one as in the other.
  Rectangle {
    anchors.fill: parent
    color: "transparent"
  }

  component Ink: Shape {
    id: ink
    property string path: ""
    width: 24
    height: 24
    scale: root.size / 24
    transformOrigin: Item.TopLeft
    preferredRendererType: Shape.CurveRenderer
    ShapePath {
      fillRule: ShapePath.OddEvenFill
      fillColor: root.color
      strokeColor: "transparent"
      strokeWidth: -1
      PathSvg { path: ink.path }
    }
  }

  Ink {
    visible: root.icon !== "badge"
    path: root.peak
  }
  Ink {
    visible: root.icon !== "badge"
    path: root.water
    opacity: 0.6
  }
  Ink {
    visible: root.icon === "badge"
    path: root.disc + root.peak + root.water
  }
}
