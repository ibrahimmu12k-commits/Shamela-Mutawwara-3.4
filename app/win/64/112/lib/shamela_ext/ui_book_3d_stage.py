"""Transparent Folio foreground. All pixmap work and interaction live on the Qt thread."""
import math
import time
from collections import namedtuple

from qtpy import QtCore as C, QtGui as G, QtWidgets as W

from . import ui_motion
from .ui_folio_art import BOUNDS, OUTLINE, Point, Rect, Qt, hardcover

Pose = namedtuple("Pose", "index transform polygon center size")
FRAME_MS = 16


def ease(t):
    return 1.0 - (1.0 - max(0., min(t, 1.))) ** 3


def _interior(outline):
    """Conservative opaque rectangle inside the next projected hardcover."""
    a, e, f, h, c, d = outline
    left = max(a.x(), e.x(), d.x())
    right = min(f.x(), h.x(), c.x())
    top = max(a.y(), e.y(), f.y())
    bottom = min(h.y(), c.y(), d.y())
    return Rect(left, top, right-left, bottom-top).toAlignedRect().adjusted(3, 3, -3, -3)


def spring(value, velocity, target, dt):
    step = min(dt, .064) / 4.
    for _ in range(4):
        velocity += (70.0 * (target - value) - 12.5 * velocity) * step
        value += velocity * step
    if abs(target - value) < .02 and abs(velocity) < .05:
        return target, 0.
    return value, velocity


class Volume:
    def __init__(self, book, image):
        self.book = book
        self.height = self.velocity = 0.
        self.texture = G.QPixmap.fromImage(image)
        self.sprite = self.previous = None
        self.resolution = 0
        self.changed = 0.
        self.drawn_height = 0.

    def prepare(self, resolution):
        if self.sprite is None or self.resolution != resolution:
            self.sprite = hardcover(self.texture, resolution)
            self.resolution = resolution

    def replace(self, image, animate):
        self.previous = self.sprite if animate else None
        self.texture = G.QPixmap.fromImage(image)
        self.sprite = None
        self.changed = time.monotonic()


class BookStage(W.QWidget):
    activate = C.Signal(object)

    def __init__(self, parent):
        super().__init__(parent)
        # Pointer events go through to the real filter buttons and to our host.
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setAccessibleName("رفّ كتبي الأخيرة")
        self.setAccessibleDescription("تنقّل بالسهمين واضغط إدخال لفتح الكتاب")
        self.items = []
        self.poses = []
        self.selected = self.pressed = -1
        self.quiet_wave = False
        self.pointer = None
        self.motion = ui_motion.animations_enabled()
        self.started = self.last_input = self.last_tick = time.monotonic()
        self.timer = C.QTimer(self)
        self.timer.setTimerType(Qt.PreciseTimer)
        self.timer.timeout.connect(self.advance)
        self.idle = C.QTimer(self)
        self.idle.setSingleShot(True)
        self.idle.timeout.connect(self.wake)
        self.window().installEventFilter(self)

    def display(self, items):
        self.items = items
        for item in items:
            item.height = item.velocity = 0.
        self.poses = []
        self.selected = self.pressed = -1
        self.pointer = None
        self.parentWidget().unsetCursor()
        self.started = self.last_input = time.monotonic()
        self.quiet_wave = False
        self.wake()
        self.update()

    def active(self):
        return self.isVisible() and not self.window().isMinimized() and bool(self.items)

    def wake(self):
        self.idle.stop()
        if self.active() and self.motion:
            if not self.timer.isActive():
                self.last_tick = time.monotonic()
                self.timer.start(FRAME_MS)
        else:
            self.timer.stop()
        self.update()

    def eventFilter(self, obj, event):
        if event.type() == C.QEvent.WindowStateChange:
            self.wake()
        return False

    def showEvent(self, event):
        self.motion = ui_motion.animations_enabled()
        self.wake()

    def hideEvent(self, event):
        self.timer.stop()
        self.idle.stop()
        self.selected = self.pressed = -1
        self.pointer = None
        self.parentWidget().unsetCursor()
        for item in self.items:
            item.height = item.velocity = 0.
            item.previous = None

    def layout_positions(self):
        w, h, n = self.width(), self.height(), len(self.items)
        width = min(h*.292, w*.232)
        distance = min(width*1.18, max(0., (w*.928 - width*1.09) / max(1, n-1)))
        diagonal = min(.135, .014 * (n-1))
        for i, item in enumerate(self.items):
            position = (n-1)*.5 - i
            depth = position / max(1, n-1)
            yield (w*.5 + position*distance, h*(.737 + depth*diagonal),
                   width*(1. + depth*min(.31, (n-1)*.039)))

    def advance(self):
        if not self.active():
            self.wake()
            return
        now = time.monotonic()
        dt = now - self.last_tick
        self.last_tick = now
        elapsed = now - self.started
        quiet = now - self.last_input
        idle = quiet >= 4. and self.selected < 0
        previous_wave = self.quiet_wave
        self.quiet_wave = idle and all(abs(item.height) < self.height()*.06 for item in self.items)
        moving = idle or elapsed < 1.1 + .035*len(self.items)
        layout = list(self.layout_positions())
        if self.selected >= 0:
            ax, ay, _ = layout[self.selected]
            mx, my = (self.pointer.x(), self.pointer.y()) if self.pointer is not None else (ax, ay)
        for i, (sx, sy, size) in enumerate(layout):
            book = self.items[i]
            target = 0.
            if self.selected >= 0:
                # Anchor the wave to the resting row while the chosen book rises.
                s = max(size*.72, self.width()*.072)
                influence = math.exp(-((sx-mx)**2 + ((sy-my)*.55)**2) / (s*s))
                if i == self.selected:
                    target = sy - self.height()*.349
                else:
                    target = self.height()*.17 * influence
            elif idle:
                x = self.width()*(.5 + .56*math.sin((quiet-4.)*.45))
                target = self.height()*.038 * math.exp(-((sx-x) / (size*1.25))**2)
            book.height, book.velocity = spring(book.height, book.velocity, target, dt)
            moving |= bool(book.velocity or book.previous is not None or quiet < .2)
        if previous_wave and self.quiet_wave and not any(item.previous for item in self.items):
            # Repaint only the band swept by the sine wave. The rest of the page,
            # especially the large shaped title, remains in Qt's backing store.
            dirty = C.QRect()
            for item, (x, y, size) in zip(self.items, layout):
                if abs(item.height - item.drawn_height)*self.devicePixelRatioF() >= .5:
                    dirty = dirty.united(Rect(x-size*.65, y-size*.99-self.height()*.06,
                                               size*1.39, size*2.06+self.height()*.06).toAlignedRect())
                    item.drawn_height = item.height
            if not dirty.isEmpty():
                self.update(dirty)
        else:
            self.update()
        if not moving:
            self.timer.stop()
            if self.selected < 0:
                self.idle.start(max(1, math.ceil((4. - quiet)*1000)))

    def _poses(self, elapsed):
        poses = []
        for i, (x, y, size) in enumerate(self.layout_positions()):
            item = self.items[i]
            if self.motion:
                y += self.height()*.83 * (1 - ease((elapsed-.035*i)/1.02))
                y -= item.height
                if not self.quiet_wave:
                    size *= 1. + .49 * item.height / max(1, self.height())
            transform = G.QTransform()
            transform.translate(x, y)
            if self.motion and not self.quiet_wave:
                transform.rotate(max(-7., min(7., -item.velocity*.012)))
            transform.scale(size, size)
            poses.append(Pose(i, transform, transform.map(OUTLINE), Point(x, y), size))
        # The first (most recent) book is the nearest in right-to-left order.
        poses.reverse()
        if self.selected >= 0 and self.motion:
            poses.append(poses.pop(len(poses)-1-self.selected))
        return poses

    def hit(self, point):
        for pose in reversed(self.poses):
            if pose.polygon.containsPoint(Point(point), Qt.OddEvenFill):
                return pose.index
        return -1

    def point_at(self, point):
        index = self.hit(point) if point is not None else -1
        # Retain the original click target where the lifted cover left the row.
        if self.motion and self.selected >= 0 and point is not None and index != self.selected:
            layout = list(self.layout_positions())
            x, y, size = layout[self.selected]
            left = x - size*.48
            right = x + size*.54
            if self.selected > 0:
                right = min(right, layout[self.selected-1][0] - size*.46)
            stationary = self.pointer is not None and (Point(point)-self.pointer).manhattanLength() < .5
            if stationary or (left <= point.x() <= right and self.height()*.32 <= point.y() <= y + size*.72):
                index = self.selected
        if index != self.selected or point != self.pointer:
            self.last_input = time.monotonic()
            self.pointer = Point(point) if point is not None else None
            self._select(index)

    def _select(self, index):
        self.selected = index
        if index >= 0:
            self.parentWidget().setCursor(Qt.PointingHandCursor)
            self.setAccessibleName(self.items[index].book.title)
        else:
            self.parentWidget().unsetCursor()
            self.setAccessibleName("رفّ كتبي الأخيرة")
        self.wake()

    def press(self, point):
        self.point_at(point)
        self.pressed = self.selected

    def release(self, point):
        self.point_at(point)
        before, self.pressed = self.pressed, -1
        if before >= 0 and before == self.selected:
            self.activate.emit(self.items[before].book)

    def keyPressEvent(self, event):
        if self.items and event.key() in (Qt.Key_Left, Qt.Key_Right, Qt.Key_Home, Qt.Key_End):
            i = max(0, self.selected)
            i = {Qt.Key_Left: i+1, Qt.Key_Right: i-1,
                 Qt.Key_Home: 0, Qt.Key_End: -1}[event.key()]
            self.pointer = None
            self.last_input = time.monotonic()
            self._select(i % len(self.items))
        elif self.selected >= 0 and event.key() in (Qt.Key_Enter, Qt.Key_Return, Qt.Key_Space):
            self.activate.emit(self.items[self.selected].book)
        else:
            super().keyPressEvent(event)

    def focusInEvent(self, event):
        if self.items and self.selected < 0:
            self._select(0)

    def focusOutEvent(self, event):
        self.point_at(None)

    def paintEvent(self, event):
        if not self.items:
            return
        p = G.QPainter(self)
        try:
            p.setRenderHints(G.QPainter.Antialiasing | G.QPainter.SmoothPixmapTransform)
            now = time.monotonic()
            self.poses = self._poses(now - self.started)
            selected = None
            ratio = self.devicePixelRatioF()
            layout = list(self.layout_positions())
            for order, pose in enumerate(self.poses):
                item = self.items[pose.index]
                if pose.index == self.selected:
                    selected = pose
                if not pose.polygon.boundingRect().intersects(Rect(self.rect())):
                    item.previous = None
                    continue
                bounds = pose.transform.mapRect(BOUNDS).toAlignedRect()
                if not event.rect().intersects(bounds):
                    continue
                # On a dense shelf most of each texture is hidden. Skip that
                # region even while the books move past one another.
                if len(self.poses) > 10:
                    if order+1 < len(self.poses):
                        cover = _interior(self.poses[order+1].polygon)
                        p.setClipRegion(G.QRegion(bounds.adjusted(-2, -2, 2, 2)) - G.QRegion(cover))
                    else:
                        p.setClipping(False)
                resolution = min(850, int(round(layout[pose.index][2] * ratio)))
                item.prepare(resolution)
                if (item.previous is None and (self.quiet_wave or
                        (abs(item.velocity) < .05 and abs(item.height) < .1))
                        and abs(resolution - pose.size*ratio) < 1.):
                    # Pixel-aligned blits in the common case. Only animated lifts
                    # need resampling. The cached pixmap already includes perspective.
                    item.sprite.setDevicePixelRatio(ratio)
                    p.drawPixmap(pose.transform.map(BOUNDS.topLeft()), item.sprite)
                    continue
                p.setTransform(pose.transform)
                alpha = ease((now - item.changed)/.40)
                if item.previous is not None and alpha < 1. and self.motion:
                    p.drawPixmap(BOUNDS, item.previous, Rect(item.previous.rect()))
                    p.setOpacity(alpha)
                else:
                    item.previous = None
                p.drawPixmap(BOUNDS, item.sprite, Rect(item.sprite.rect()))
                p.setOpacity(1.)
                p.resetTransform()
            if selected and (not self.motion or now - self.last_input >= .16 or self.hasFocus()):
                self._metadata(p, selected)
        finally:
            p.end()

    def _metadata(self, p, pose):
        book = self.items[pose.index].book
        width = min(360., self.width()*.48)
        x = max(12., min(pose.center.x() - width/2, self.width()-width-12.))
        top = min(self.height()-105., max(self.height()*.61, pose.center.y()+pose.size*.81))
        rect = Rect(x, top, width, 92.)
        p.setPen(G.QPen(G.QColor("#796950"), 1.))
        p.setBrush(G.QColor(19, 18, 17, 245))
        p.drawRoundedRect(rect, 19, 19)
        source = "الكتب المضافة" if book.id >= 500000 else "المكتبة"
        info = "ج {}   ·   ص {}    /    {}".format(book.part or "—", book.page or book.page_id, source)
        for i, line in enumerate((book.title, book.author or "المؤلف غير مذكور", info)):
            font = self.font()
            font.setBold(i == 0)
            font.setPixelSize(16 if not i else 13)
            p.setFont(font)
            p.setPen(G.QColor(("#FFFFFF", "#DFD9D1", "#CEB895")[i]))
            text = G.QFontMetricsF(font).elidedText(line, Qt.ElideRight, width-32)
            p.drawText(Rect(x+16, top+6+i*26, width-32, 27), int(Qt.AlignCenter), text)
