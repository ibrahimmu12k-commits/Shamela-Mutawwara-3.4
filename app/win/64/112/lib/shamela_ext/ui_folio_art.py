"""Folio's original gilt bindings and perspective hardcover renderer."""
import hashlib
import math

from qtpy import QtCore as C, QtGui as G

Point = C.QPointF
Rect = C.QRectF
Qt = C.Qt
NO_INK = Qt.NoPen
_BINDINGS = ("#00554C", "#841F37", "#304281", "#99502D", "#173550", "#4A5628",
             "#68294A", "#0F555E", "#39265C", "#884128")


def arabic_font(px, bold=False):
    f = G.QFont()
    f.setFamilies(["Amiri", "Vazirmatn Shamela", "Traditional Arabic", "Sakkal Majalla",
                   "Noto Naskh Arabic", "Times New Roman"])
    f.setPixelSize(max(1, int(px)))
    f.setBold(bold)
    f.setStyleStrategy(G.QFont.PreferAntialias)
    f.setHintingPreference(G.QFont.PreferNoHinting)
    return f


def _gilt(p, rect, text, size, bold):
    flags = int(Qt.AlignCenter | Qt.TextWordWrap)
    for px in range(size, 19, -2):
        f = arabic_font(px, bold)
        metrics = G.QFontMetricsF(f)
        bounds = metrics.boundingRect(rect, flags, text)
        if bounds.height() <= rect.height() and bounds.width() <= rect.width():
            break
    else:
        text = metrics.elidedText(text, Qt.ElideRight, rect.width() * 2)
    p.setFont(f)
    p.setPen(G.QColor(0, 0, 0, 180))
    p.drawText(rect.translated(1, 3), flags, text)
    p.setPen(G.QColor("#FFF0C0" if bold else "#EED197"))
    p.drawText(rect, flags, text)


def _rosette(p, x, y, radius, count=8):
    p.save()
    p.translate(x, y)
    p.scale(radius, radius)
    p.setBrush(Qt.NoBrush)
    p.setPen(G.QPen(G.QColor("#E6BC72"), 1.7 / radius))
    for i in range(count):
        p.drawPolygon(G.QPolygonF([Point(0, .15), Point(-.20, .54), Point(0, 1),
                                   Point(.20, .54)]))
        p.drawEllipse(Point(0, .57), .065, .14)
        p.rotate(360 / count)
    p.setBrush(G.QColor("#F8DB96"))
    p.drawEllipse(Point(0, 0), .105, .105)
    p.restore()


def binding(book):
    """Paint in detached image storage, including when the machine is offline."""
    seed = hashlib.sha256(str(book.id).encode("ascii")).digest()
    base = G.QColor(_BINDINGS[seed[0] % len(_BINDINGS)])
    image = G.QImage(600, 900, G.QImage.Format_RGB32)
    image.fill(base)
    p = G.QPainter(image)
    try:
        p.setRenderHints(G.QPainter.Antialiasing | G.QPainter.TextAntialiasing)
        light = G.QRadialGradient(235, 285, 670)
        light.setColorAt(0, base.lighter(137))
        light.setColorAt(1, base.darker(165))
        p.fillRect(image.rect(), light)
        # Woven eight-point tiles under the inlaid frame.
        tile = 42 + (seed[1] % 3) * 8
        p.setPen(G.QPen(G.QColor(255, 232, 166, 23), 1.2))
        for x in range(0, 630, tile):
            for y in range(0, 945, tile):
                r = tile / 2.0
                p.drawPolygon(G.QPolygonF([Point(x-r, y), Point(x, y-r),
                                           Point(x+r, y), Point(x, y+r)]))
                p.drawRect(Rect(x-r*.7, y-r*.7, r*1.4, r*1.4))
        gold = G.QLinearGradient(0, 0, 560, 810)
        for stop, color in ((0, "#B5834D"), (.25, "#FFE6A4"), (.52, "#BB874C"),
                            (.83, "#FFDF95"), (1, "#A1774B")):
            gold.setColorAt(stop, G.QColor(color))
        for margin, stroke in ((20, 2), (29, 6), (39, 1.6), (65, 2.5), (70, 1)):
            p.setPen(G.QPen(G.QBrush(gold), stroke))
            p.drawRect(Rect(margin, margin, 600 - 2*margin, 900 - 2*margin))
        for x in (64, 536):
            for y in (65, 835):
                p.setBrush(base.darker(120))
                p.drawEllipse(Point(x, y), 42, 42)
                _rosette(p, x, y, 39)
        p.setBrush(Qt.NoBrush)
        for x in (52, 548):
            for y in range(116, 802, 22):
                p.drawPolygon(G.QPolygonF([Point(x, y-10), Point(x-6, y),
                                           Point(x, y+10), Point(x+6, y)]))
        for y in (52, 848):
            for x in range(116, 500, 16):
                p.drawEllipse(Point(x, y), 3, 3)
        # Scalloped cartouche, with a different finial on alternate bindings.
        p.setBrush(base.darker(128))
        p.setPen(G.QPen(G.QBrush(gold), 4))
        plaque = G.QPainterPath(Point(300, 188))
        plaque.cubicTo(245, 261, 100, 195, 82, 330)
        plaque.lineTo(82, 493)
        plaque.cubicTo(100, 622, 245, 550, 300, 625)
        plaque.cubicTo(355, 550, 500, 622, 518, 493)
        plaque.lineTo(518, 330)
        plaque.cubicTo(500, 195, 355, 261, 300, 188)
        p.drawPath(plaque)
        p.setBrush(Qt.NoBrush)
        p.setPen(G.QPen(G.QBrush(gold), 1.5))
        p.drawRoundedRect(Rect(94, 273, 412, 271), 43, 43)
        _rosette(p, 300, 139, 60, 8 if seed[2] % 2 else 12)
        _rosette(p, 300, 769, 48)
        for x in (164, 436):
            p.drawLine(Point(x-67, 769), Point(x+67, 769))
        _gilt(p, Rect(107, 278, 386, 260), book.title, 92, True)
        _gilt(p, Rect(89, 623, 422, 100), book.author, 45, False)
    finally:
        p.end()
    return image


def _project(x, y, z):
    # Unit width, 3:2 height, 1:5 depth. Rotate around Y, then pitch the camera.
    yaw, pitch = math.radians(21), math.radians(16)
    u = math.cos(yaw)*x + math.sin(yaw)*z
    d = math.cos(yaw)*z - math.sin(yaw)*x
    v = math.cos(pitch)*y - math.sin(pitch)*d
    scale = 6.2 / (6.2 + math.cos(pitch)*d + math.sin(pitch)*y)
    return Point(u * scale, v * scale)


_FRONT = G.QPolygonF([_project(x, y, 0) for x, y in
                      ((-.5, -.75), (.5, -.75), (.5, .75), (-.5, .75))])
_A, _B, _C, _D = _FRONT
_E, _F, _H = (_project(-.5, -.75, .2), _project(.5, -.75, .2), _project(.5, .75, .2))
OUTLINE = G.QPolygonF([_A, _E, _F, _H, _C, _D])
BOUNDS = Rect(-.63, -.96, 1.34, 1.92)


def _shade(start, end, stops):
    grad = G.QLinearGradient(start, end)
    for offset, color in stops:
        grad.setColorAt(offset, G.QColor(color))
    return G.QBrush(grad)


def _cover(p, texture):
    src = G.QPolygonF([Point(0, 0), Point(600, 0), Point(600, 900), Point(0, 900)])
    transform = G.QTransform()
    if not G.QTransform.quadToQuad(src, _FRONT, transform):
        return
    p.save()
    p.setTransform(transform, True)
    rect = Rect(0, 0, 600, 900)
    p.drawPixmap(rect, texture, Rect(texture.rect()))
    p.fillRect(rect, _shade(Point(0, 0), Point(125, 820), [
        (0, "#29FFFFFF"), (.22, "#05FFFFFF"), (.42, "#13FFFFFF"),
        (.55, "#00FFFFFF"), (1, "#39000000")]))
    p.fillRect(rect, _shade(Point(0, 0), Point(600, 0), [
        (0, "#50FFFFFF"), (.008, "#10FFFFFF"), (.05, "#00000000"),
        (.88, "#00000000"), (.92, "#23000000"), (.936, "#70000000"),
        (.944, "#32FFFFFF"), (.968, "#07FFFFFF"), (1, "#52000000")]))
    p.restore()


def hardcover(texture, width):
    """Preproject once per size/texture, keeping all spring frames affine and cheap."""
    width = max(64, min(int(width), 850))
    result = G.QPixmap(math.ceil(BOUNDS.width()*width), math.ceil(BOUNDS.height()*width))
    result.fill(Qt.transparent)
    average = texture.toImage().scaled(1, 1, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
    spine = average.pixelColor(0, 0).darker(161)
    p = G.QPainter(result)
    try:
        p.setRenderHints(G.QPainter.Antialiasing | G.QPainter.SmoothPixmapTransform)
        p.scale(width, width)
        p.translate(-BOUNDS.topLeft())
        p.setPen(NO_INK)
        # A soft contact shadow follows the silhouette over the preceding volume.
        p.save()
        p.translate(-.036, .028)
        for size in (.17, .13, .085, .042):
            p.setPen(G.QPen(G.QColor(0, 0, 0, 35), size, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            p.drawPolygon(OUTLINE)
        p.restore()
        p.setPen(NO_INK)
        p.setBrush(_shade(_A, _E, [(0, "#BFAF94"), (.12, "#EFE7D6"),
                                   (.82, "#FFF9ED"), (1, "#CBBDA8")]))
        p.drawPolygon(G.QPolygonF([_A, _B, _F, _E]))
        for i in range(1, 13):
            z = .2*i/13
            p.setPen(G.QPen(G.QColor(120, 100, 70, 21 + i % 4*7), .0018))
            p.drawLine(_project(-.5, -.75, z), _project(.5, -.75, z))
        p.setPen(G.QPen(spine, .008))
        p.drawLine(_E, _F)
        p.setPen(NO_INK)
        p.setBrush(_shade(_B, _F, [(0, spine.darker(150)), (.32, spine.lighter(160)),
                                    (.82, spine), (1, spine.darker(135))]))
        p.drawPolygon(G.QPolygonF([_B, _F, _H, _C]))
        p.setPen(G.QPen(G.QColor("#C7A774"), .005))
        for y in (-.65, -.62, -.42, .46, .61, .65):
            p.drawLine(_project(.5, y, .02), _project(.5, y, .18))
        p.drawLine(_project(.5, -.34, .1), _project(.5, .36, .1))
        _cover(p, texture)
    finally:
        p.end()
    return result
