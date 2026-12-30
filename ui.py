# -*- coding: utf-8 -*-
"""Windows for choosing options and the mod name. The options window is shared by install time and later changes."""
import collections
import os

from PyQt6 import QtCore, QtGui, QtWidgets

from . import core
from .common import log, log_exc
from .i18n import tr

Qt = QtCore.Qt
ROLE_INDEX = Qt.ItemDataRole.UserRole + 1
ROLE_GROUP = Qt.ItemDataRole.UserRole + 2      # number of the pick-one group (absent if not in a group)
ROLE_EXTRA = Qt.ItemDataRole.UserRole + 3      # folder name part drawn faintly after the name (core.folder_extras)
ROLE_ADDED = Qt.ItemDataRole.UserRole + 4      # added from another archive: a bold "+" is drawn in the room before the name
ADDED_ROOM = "    "                             # room left before the name of such a row for the "+"

# colours handed out to the groups in turn (left bar and circle)
GROUP_COLORS = ("#4fc3f7", "#ffb74d", "#81c784", "#ba68c8", "#e57373", "#fff176", "#4db6ac", "#f48fb1")

PIX_CACHE_MAX = 30                  # images to remember (full size, so many of them use a lot of memory)
_pix_cache = collections.OrderedDict()   # path -> ((mtime, size), QPixmap). The least recently used go first
TEST_HOOK = None        # development testing: function that receives a window just before it opens


class FaintLabel(QtWidgets.QLabel):
    """A label in the grey the option list draws folder name parts in (PlaceholderText of the widget like).
    The colour is read when the label is shown: before that the MO2 theme's style sheet is not applied yet and
    the palette still holds the default (near black on a dark theme)."""

    def __init__(self, like):
        super().__init__()
        self._like = like

    def showEvent(self, event):
        self._like.ensurePolished()
        c = self._like.palette().color(QtGui.QPalette.ColorRole.PlaceholderText)
        # with its see-through part: Qt's faint colour is the text colour at half strength (name() would drop that)
        self.setStyleSheet("QLabel { color: rgba(%d, %d, %d, %d); }" % (c.red(), c.green(), c.blue(), c.alpha()))
        super().showEvent(event)


def faint_label(like):
    return FaintLabel(like)


def bold_title(box):
    """Only the title of the group box: a style sheet's font does not reach the labels and buttons inside."""
    box.setStyleSheet("QGroupBox { font-weight: bold; }")


def added_tip(groups):
    """Hover text for added options: each file with the names of the options added from it
    (groups: core.added_names)."""
    return "\n\n".join(src + "\n" + "\n".join("  " + n for n in names) for src, names in groups)


def update_title(name, versions):
    """Window title while the name replaces (updates) an installed mod, with its versions: "(old → new)",
    "(version)" when they are the same, none when either is unknown. versions(mod name) -> (old, new) or None."""
    title = tr("Update mod - %s") % name
    try:
        old, new = versions(name) if versions is not None else ("", "")
    except Exception:
        log_exc("versions")
        old, new = "", ""
    if old and new:
        same = old.lstrip("vV") == new.lstrip("vV")
        title += " (%s)" % new if same else " (%s \u2192 %s)" % (old, new)
    return title


def show_deleted(label, names, text):
    """Show the deleted options (core.deleted_options) on label: text with their count, their names on hover."""
    label.setText(text % len(names) if names else "")
    label.setToolTip("\n".join(list(names) + ["", tr("To use them again, install this mod again.")]) if names else "")
    label.setVisible(bool(names))


PAK_TIP_MOST = 20       # pak names in the hover text of show_paks


def show_paks(label, paks, stored):
    """Show the paks that go to the game (core.shown_paks) on label: their count, and on hover their names, when they
    are linked and the folder they are kept in (stored; they are not seen at the top of the mod
    folder). Hidden without paks."""
    label.setText(tr("Enabled paks: %d") % len(paks) if paks else "")
    lines = ["%s: %s" % (option, name) if option else name for option, name in paks[:PAK_TIP_MOST]]
    if len(paks) > PAK_TIP_MOST:
        lines.append(tr("and %d more") % (len(paks) - PAK_TIP_MOST))
    lines += ["", tr("They are linked when the game is started from MO2.")]
    if stored:
        lines.append(tr("Kept in: %s") % stored)
    label.setToolTip("\n".join(lines) if paks else "")
    label.setVisible(bool(paks))


def tell_broken(parent, mod_path):
    """Whether the mod's state file cannot be read (core.broken_state); then the user is told, and nothing in the mod
    may be changed."""
    broken = core.broken_state(mod_path)
    if not broken:
        return False
    log("state file cannot be read", broken[0], "|", broken[1])
    QtWidgets.QMessageBox.warning(parent, "Fluffylike", tr("%s cannot be read. Install the mod again.")
                                  % os.path.basename(broken[0]))
    return True


def tell_skipped(parent, skipped):
    """Say which option files were not deployed because a file of the same name was already there."""
    if not skipped:
        return
    names = skipped[0].replace("/", "\\")
    if len(skipped) > 1:
        names = tr("%s and %d more") % (names, len(skipped) - 1)
    QtWidgets.QMessageBox.information(parent, "Fluffylike",
                                      tr("Files that were already there were not overwritten: %s") % names)


def run_dialog(dlg):
    """Show the window; True if it was confirmed."""
    if TEST_HOOK is not None:
        TEST_HOOK(dlg)
    return dlg.exec() == QtWidgets.QDialog.DialogCode.Accepted


_empty_image = []      # [QPixmap or None] once read (empty_image_pixmap)


def empty_image_pixmap():
    """Fluffylike's own picture (empty_image.svg, drawn for it) for a mod or option without an image, rendered at
    1024 px (shown fitted to the cell: drawn at 512 it was blurry in a big one). None if it cannot be read (MO2 reads SVG with its qsvg image plugin); then only the text shows."""
    if not _empty_image:
        pix = None
        try:
            reader = QtGui.QImageReader(os.path.join(os.path.dirname(os.path.abspath(__file__)), "empty_image.svg"))
            reader.setScaledSize(QtCore.QSize(1024, 1024))
            img = reader.read()
            if not img.isNull():
                pix = QtGui.QPixmap.fromImage(img)
        except Exception:
            log_exc("empty image")
            pix = None
        _empty_image.append(pix)
    return _empty_image[0]


def _read_pixmap(path, room):
    """The image, already shrunk to fit into room (a QSize in screen pixels) if it is larger: for a 3840x2160 jpg that
    takes about half the time. Without room, or if its size cannot be told beforehand: as it is."""
    if room is not None:
        reader = QtGui.QImageReader(path)
        size = reader.size()
        if size.isValid() and not room.isEmpty() and (size.width() > room.width() or size.height() > room.height()):
            reader.setScaledSize(size.scaled(room, Qt.AspectRatioMode.KeepAspectRatio).expandedTo(QtCore.QSize(1, 1)))
            pix = QtGui.QPixmap.fromImage(reader.read())
            if not pix.isNull():
                return pix
    return QtGui.QPixmap(path)


def load_pixmap(path, room=None):
    """Load an image (room: _read_pixmap). Only the latest PIX_CACHE_MAX are remembered; a changed file (mtime, size)
    is read again."""
    if not path:
        return None
    try:
        st = os.stat(path)
    except OSError:
        return None
    stamp = (st.st_mtime_ns, st.st_size)
    key = path if room is None else (path, room.width(), room.height())
    hit = _pix_cache.get(key)
    if hit is not None and hit[0] == stamp:
        _pix_cache.move_to_end(key)
        pix = hit[1]
    else:
        pix = _read_pixmap(path, room)
        _pix_cache[key] = (stamp, pix)
        _pix_cache.move_to_end(key)
        while len(_pix_cache) > PIX_CACHE_MAX:
            _pix_cache.popitem(last=False)
    return None if pix.isNull() else pix


class ImageView(QtWidgets.QGraphicsView):
    """Shows one image fitted to the cell. In place: wheel to zoom, drag to move, double-click to reset."""

    ZOOM_STEP = 1.25
    ZOOM_MAX = 16.0        # how many times the original image size it may grow to

    def __init__(self, parent=None, zoomable=True):
        super().__init__(parent)
        self._zoomable = zoomable       # if False, only shows the image fitted to the cell (preview tab)
        self._pix = None
        self._shrunk = None             # path of the image while only a shrunk one is loaded (set_image with room)
        self._item = None
        self._fitted = True
        self._empty_text = tr("No image")
        self._empty_icon = None         # drawn above the text while there is no image (preview tab: the game icon)
        self._scene = QtWidgets.QGraphicsScene(self)
        self.setScene(self._scene)
        self.setMinimumSize(240, 180)
        self.setSizePolicy(QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Ignored)
        self.setFrameShape(QtWidgets.QFrame.Shape.StyledPanel)
        self.setStyleSheet("QGraphicsView { background: transparent; }")
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setRenderHint(QtGui.QPainter.RenderHint.SmoothPixmapTransform, True)
        self.setTransformationAnchor(QtWidgets.QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

    def set_image(self, path, empty_text=None, empty_icon=None, room=None):
        """empty_icon: a QPixmap fitted to the cell (at most twice its size) above the text when there is no image.
        room: the largest size the cell can have now (not for a zoomable view). The image is read no larger than twice
        that (shrunk to the size itself it looked softer), and in full once the cell grows past it. Only jpg: other formats are read in full anyway, then shrunk."""
        if path and not path.lower().endswith((".jpg", ".jpeg")):
            room = None
        if room is not None:
            room = (QtCore.QSizeF(room) * self.devicePixelRatioF() * 2).toSize()
        self._pix = load_pixmap(path, room)
        self._shrunk = path if room is not None and self._pix is not None else None
        self._empty_text = tr("No image") if empty_text is None else empty_text
        self._empty_icon = empty_icon
        self._scene.clear()
        self._item = None
        if self._pix is None:
            self._scene.setSceneRect(QtCore.QRectF())
            self.setDragMode(QtWidgets.QGraphicsView.DragMode.NoDrag)
            self.setToolTip("")
        else:
            self._item = self._scene.addPixmap(self._pix)
            self._item.setTransformationMode(Qt.TransformationMode.SmoothTransformation)
            self._scene.setSceneRect(QtCore.QRectF(0, 0, self._pix.width(), self._pix.height()))
            if self._zoomable:
                self.setDragMode(QtWidgets.QGraphicsView.DragMode.ScrollHandDrag)
                self.setToolTip(tr("Wheel: zoom / Drag: move / Double-click: reset"))
        self.fit()
        self.viewport().update()

    # ---- scale ----
    def _fit_scale(self):
        """Scale at which the whole image fits in the cell."""
        if self._pix is None or self._pix.width() <= 0 or self._pix.height() <= 0:
            return 1.0
        v = self.viewport().size()
        return max(1e-4, min(float(v.width()) / self._pix.width(), float(v.height()) / self._pix.height()))

    def scale_now(self):
        return self.transform().m11()

    def fit(self):
        """Fit the whole image into the cell (the initial state)."""
        self._fitted = True
        self.resetTransform()
        if self._item is None:
            return
        s = self._fit_scale()
        if self._shrunk is not None and s * self.devicePixelRatioF() > 1.0:     # the cell grew: now the full image
            path, self._shrunk = self._shrunk, None
            self._pix = load_pixmap(path) or self._pix
            self._scene.setSceneRect(QtCore.QRectF(0, 0, self._pix.width(), self._pix.height()))
            s = self._fit_scale()
        self.scale(s, s)
        self._use_small_pixmap(s)
        self.centerOn(self._item)

    def _use_small_pixmap(self, s):
        """While fitted, use a smoothly pre-shrunk image (shrinking a large image on every paint looks rough)."""
        dpr = self.devicePixelRatioF()
        w = max(1, int(round(self._pix.width() * s * dpr)))
        h = max(1, int(round(self._pix.height() * s * dpr)))
        if w >= self._pix.width():
            self._item.setPixmap(self._pix)
            self._item.setScale(1.0)
            return
        small = self._pix.scaled(w, h, Qt.AspectRatioMode.IgnoreAspectRatio,
                                 Qt.TransformationMode.SmoothTransformation)
        self._item.setPixmap(small)
        self._item.setScale(float(self._pix.width()) / small.width())     # size in the scene stays the original

    def zoom(self, factor):
        """Multiply the current scale by factor. Never below the fitted size, never above ZOOM_MAX."""
        if self._item is None or not self._zoomable:
            return
        now = self.scale_now()
        low = self._fit_scale()
        want = max(low, min(max(low, self.ZOOM_MAX), now * factor))
        if want <= low * 1.0001:
            self.fit()
            return
        if self._fitted:
            self._item.setPixmap(self._pix)      # switch to the original image when zooming in, for sharpness
            self._item.setScale(1.0)
            self._fitted = False
        if abs(want - now) > 1e-9:
            self.scale(want / now, want / now)

    # ---- mouse ----
    def wheelEvent(self, ev):
        if self._item is None or not self._zoomable:
            ev.ignore()
            return
        self.zoom(self.ZOOM_STEP if ev.angleDelta().y() > 0 else 1.0 / self.ZOOM_STEP)
        ev.accept()

    def mouseDoubleClickEvent(self, ev):
        self.fit()

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        if self._fitted:
            self.fit()

    def paintEvent(self, ev):
        super().paintEvent(ev)
        if self._pix is None:
            p = QtGui.QPainter(self.viewport())
            p.setPen(self.palette().color(QtGui.QPalette.ColorRole.PlaceholderText))
            rect = self.viewport().rect()
            icon = self._empty_icon
            if icon is not None and not icon.isNull():
                line = p.fontMetrics().lineSpacing()
                # fitted like an image, but at most twice its own size: the game icon is 256 px, more is blurry
                side = min(rect.width(), max(0, rect.height() - line * 3), icon.width() * 2, icon.height() * 2)
                if side > 0:
                    p.setRenderHint(QtGui.QPainter.RenderHint.SmoothPixmapTransform, True)
                    top = rect.top() + (rect.height() - side - line * 2) // 2
                    p.drawPixmap(QtCore.QRect(rect.left() + (rect.width() - side) // 2, top, side, side), icon)
                    rect = QtCore.QRect(rect.left(), top + side + line // 2, rect.width(), line * 2)
            p.drawText(rect, int(Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap), self._empty_text)
            p.end()


class GroupDelegate(QtWidgets.QStyledItemDelegate):
    """Rows of a pick-one group: a circle instead of the check box, and a bar in the group colour on the left.

    The place to click stays the original check box (only the drawing changes).
    Any row may also get the folder name part (ROLE_EXTRA) drawn faintly after its name.
    """

    def paint(self, painter, option, index):
        gi = index.data(ROLE_GROUP)
        if gi is None:
            super().paint(painter, option, index)
            self._paint_added(painter, option, index)
            self._paint_extra(painter, option, index)
            return
        opt = QtWidgets.QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        widget = opt.widget
        style = widget.style() if widget is not None else QtWidgets.QApplication.style()
        SE = QtWidgets.QStyle.SubElement
        check = style.subElementRect(SE.SE_ItemViewItemCheckIndicator, opt, widget)
        text_with = style.subElementRect(SE.SE_ItemViewItemText, opt, widget)
        # draw without the check box, but shift so the text stays where it was
        plain = QtWidgets.QStyleOptionViewItem(opt)
        plain.features &= ~QtWidgets.QStyleOptionViewItem.ViewItemFeature.HasCheckIndicator
        text_without = style.subElementRect(SE.SE_ItemViewItemText, plain, widget)
        style.drawPrimitive(QtWidgets.QStyle.PrimitiveElement.PE_PanelItemViewItem, opt, painter, widget)
        plain.rect.setLeft(opt.rect.left() + text_with.left() - text_without.left())
        style.drawControl(QtWidgets.QStyle.ControlElement.CE_ItemViewItem, plain, painter, widget)

        color = QtGui.QColor(GROUP_COLORS[int(gi) % len(GROUP_COLORS)])
        painter.save()
        painter.fillRect(QtCore.QRect(opt.rect.left(), opt.rect.top(), 3, opt.rect.height()), color)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
        d = max(8, min(check.width(), check.height(), opt.rect.height() - 6))
        c = QtCore.QPointF(check.center().x() + 0.5, opt.rect.center().y() + 0.5)
        checked = index.data(Qt.ItemDataRole.CheckStateRole) in (Qt.CheckState.Checked, Qt.CheckState.Checked.value)
        painter.setPen(QtGui.QPen(color, 1.6))
        # picked: the whole circle filled in the group colour with a white dot (a dot of the same colour inside the
        # ring was hard to tell from an empty ring)
        painter.setBrush(color if checked else Qt.BrushStyle.NoBrush)
        painter.drawEllipse(c, d / 2.0 - 1, d / 2.0 - 1)
        if checked:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QtGui.QColor("white"))
            painter.drawEllipse(c, d / 2.0 - 4.5, d / 2.0 - 4.5)
        painter.restore()
        self._paint_added(painter, option, index)
        self._paint_extra(painter, option, index)

    def _paint_added(self, painter, option, index):
        """A bold "+" before the name of an option added from another archive, in the faint colour of the folder name
        part (no group circle uses it)."""
        if not index.data(ROLE_ADDED):
            return
        opt = QtWidgets.QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        widget = opt.widget
        style = widget.style() if widget is not None else QtWidgets.QApplication.style()
        rect = style.subElementRect(QtWidgets.QStyle.SubElement.SE_ItemViewItemText, opt, widget)
        font = QtGui.QFont(opt.font)
        font.setBold(True)
        painter.save()
        painter.setFont(font)
        painter.setPen(opt.palette.color(QtGui.QPalette.ColorRole.PlaceholderText))
        painter.drawText(QtCore.QRect(rect.left() + 4, rect.top(), rect.width(), rect.height()),
                         int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft), "+")
        painter.restore()

    def _paint_extra(self, painter, option, index):
        extra = index.data(ROLE_EXTRA)
        if not extra:
            return
        opt = QtWidgets.QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        widget = opt.widget
        style = widget.style() if widget is not None else QtWidgets.QApplication.style()
        rect = style.subElementRect(QtWidgets.QStyle.SubElement.SE_ItemViewItemText, opt, widget)
        fm = opt.fontMetrics
        left = rect.left() + 4 + fm.horizontalAdvance(opt.text) + fm.horizontalAdvance("   ")
        width = rect.right() - left
        if width < fm.horizontalAdvance("…") * 3:
            return
        painter.save()
        painter.setFont(opt.font)
        painter.setPen(opt.palette.color(QtGui.QPalette.ColorRole.PlaceholderText))
        painter.drawText(QtCore.QRect(left, rect.top(), width, rect.height()),
                         int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft),
                         fm.elidedText(extra, Qt.TextElideMode.ElideRight, width))
        painter.restore()


NOTE_WARN = "#e0a000"       # amber: readable on MO2's dark and light themes


def html_escape(text):
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


ARMOR_COLOR = "#5aa9e6"     # light blue: the armor names (information, not a warning)
ARMOR_GREY = "#909090"      # the other mods that change the same armor, and how many more
MOVED_COLOR = "#8fd16a"     # light green: an armor, weapon or hairstyle that was moved here (what it was: ArmorLabel)
BY_COLOR = "#b39ddb"        # light purple: the version and the author in the preview tab


# the colours of the parts of a line of a "move" window's list: the name, what is only to know, what may break,
# what fits
PART_NAME, PART_INFO, PART_WARN, PART_GOOD = ARMOR_COLOR, ARMOR_GREY, NOTE_WARN, MOVED_COLOR


PART_DOT = " \u00b7 "       # between the parts of a list line; a row's label has two spaces (ROW_GAP)
ROW_GAP = "  "


def by_html(version, author):
    """"Version v1.0 · Author Name" as rich text, the two values in their colour; what is not known is left out."""
    return PART_DOT.join(html_escape(tr(label)) % ('<span style="color:%s">%s</span>' % (BY_COLOR, html_escape(value)))
                         for label, value in (("Version %s", version), ("Author %s", author)) if value)


def parts_text(parts, sep=PART_DOT):
    """"Zoh Rafel · no physics · in use: Yamato" of [(text, colour)]."""
    return sep.join(text for text, _color in parts)


def parts_html(parts, sep=PART_DOT):
    """parts_text as rich text, each part in its colour (what is before it too)."""
    return "".join('<span style="color:%s">%s%s</span>' % (color, sep if n else "", html_escape(text))
                   for n, (text, color) in enumerate(parts))


def draw_html(painter, rect, html, font, color):
    """Draw a line of rich text in rect, vertically centred, clipped; color: of the text without a colour."""
    doc = QtGui.QTextDocument()
    doc.setDefaultFont(font)
    doc.setDocumentMargin(0)
    doc.setHtml('<p style="margin:0;white-space:pre;color:%s">%s</p>' % (color.name(), html))
    painter.save()
    painter.setClipRect(rect)
    painter.translate(rect.left(), rect.top() + max(0.0, (rect.height() - doc.size().height()) / 2))
    doc.drawContents(painter)
    painter.restore()


class _PartsDelegate(QtWidgets.QStyledItemDelegate):
    """Draws the lines of a PartsCombo's list that have colours; the line under the mouse stays plain (its
    background is the highlight colour)."""

    def __init__(self, combo, parent=None):
        super().__init__(parent if parent is not None else combo)
        self._combo = combo         # what has html_of() and no_colors(): a PartsCombo or a PartsMap

    def paint(self, painter, option, index):
        try:
            html = self._combo.html_of(index.data(Qt.ItemDataRole.DisplayRole))
            if html and not (option.state & QtWidgets.QStyle.StateFlag.State_Selected):
                opt = QtWidgets.QStyleOptionViewItem(option)
                self.initStyleOption(opt, index)
                opt.text = ""
                style = opt.widget.style() if opt.widget is not None else QtWidgets.QApplication.style()
                style.drawControl(QtWidgets.QStyle.ControlElement.CE_ItemViewItem, opt, painter, opt.widget)
                rect = style.subElementRect(QtWidgets.QStyle.SubElement.SE_ItemViewItemText, opt, opt.widget)
                margin = style.pixelMetric(QtWidgets.QStyle.PixelMetric.PM_FocusFrameHMargin, None, opt.widget) + 1
                draw_html(painter, rect.adjusted(margin, 0, -margin, 0), html, opt.font,
                          opt.palette.color(QtGui.QPalette.ColorRole.Text))
                return
        except Exception:       # an error in a paint call would close MO2
            log_exc("parts list: paint")
            self._combo.no_colors()
        super().paint(painter, option, index)


class PartsMap:
    """{a cell's text: its rich text} for a table column drawn in colours (parts_column)."""

    def __init__(self, html):
        self._html = html

    def html_of(self, text):
        return self._html.get(text) if isinstance(text, str) else None

    def no_colors(self):
        self._html = {}


def parts_column(table, column, html):
    """Draw the cells of a table's column whose text is in html ({text: rich text}, parts_html) in their colours:
    a row's name blue, what follows it ("[original: ...]") grey. The cells keep their plain text (the width, the
    hover text)."""
    table.setItemDelegateForColumn(column, _PartsDelegate(PartsMap(html), table))


class PartsCombo(QtWidgets.QComboBox):
    """A list whose lines can have coloured parts: the name blue, the notes after it grey or amber, in the open
    list and in the closed box. html: {a line's text: its rich text (parts_html)}, shared by the lists of a window;
    a line not in it is drawn as any other."""

    def __init__(self, html, parent=None):
        super().__init__(parent)
        self._html = html
        self.setItemDelegate(_PartsDelegate(self))

    def html_of(self, text):
        return self._html.get(text) if isinstance(text, str) else None

    def no_colors(self):
        self._html = {}

    def paintEvent(self, event):
        try:
            html = self.html_of(self.currentText())
            if html and self.isEnabled():
                painter = QtWidgets.QStylePainter(self)
                try:
                    opt = QtWidgets.QStyleOptionComboBox()
                    self.initStyleOption(opt)
                    opt.currentText = ""
                    painter.drawComplexControl(QtWidgets.QStyle.ComplexControl.CC_ComboBox, opt)
                    rect = self.style().subControlRect(QtWidgets.QStyle.ComplexControl.CC_ComboBox, opt,
                                                       QtWidgets.QStyle.SubControl.SC_ComboBoxEditField, self)
                    draw_html(painter, rect.adjusted(1, 0, -1, 0), html, self.font(),
                              self.palette().color(QtGui.QPalette.ColorRole.Text))
                finally:
                    painter.end()       # before the plain drawing below, should this one fail
                return
        except Exception:       # an error in a paint call would close MO2
            log_exc("parts list: paint box")
            self.no_colors()
        super().paintEvent(event)


def name_brush():
    """The colour of the names in a "move" window's rows: the armor line's blue."""
    return QtGui.QBrush(QtGui.QColor(PART_NAME))


def shared_labels(shared, names):
    """["Dual Blades shared sound", "Long Sword shared effects"] of core.weapon_shared, sorted; names from
    core.weapon_display_names (the types)."""
    texts = {core.EFFECTS: tr("%s shared effects"), core.SOUND: tr("%s shared sound")}
    return sorted(texts[what] % names.get("it" + kind, "it" + kind) for kind, what in shared)


def original_text(names):
    """"[original: Chata (F-F)]": the armors a mod's files were for before they were moved (core.original_names)."""
    return tr("[original: %s]") % ", ".join(names)


def hair_texts():
    """core.HAIR_TEXTS in the language shown: "No. 30", "NPC 524", "Model 0525", 'No. 46 "Hero's Topknot"'."""
    return tr("No. %d"), tr("NPC %s"), tr("Model %s"), tr('%s "%s"')


def armor_html(items, rest, weapons=False, hairs=False, originals=False, title=None):
    """The armor line: "Armor files: Conga (F-F) · also changed by Turbo, ..." (items, rest from core.armor_line);
    the weapon line ("Weapon files: ...") with weapons, the hairstyle line ("Hairstyles: No. 30 (F)") with hairs. An
    armor, weapon or hairstyle that was moved is in MOVED_COLOR; what it was follows in grey with originals (ArmorLabel
    picks: three moved weapons with their names would not fit the line) and is always in the hover text (armor_tip)."""
    parts = []
    for label, others, *was in items:
        part = '<span style="color:%s">%s</span>' % (MOVED_COLOR if was else ARMOR_COLOR, html_escape(label))
        if was and originals:
            part += ' <span style="color:%s">%s</span>' % (ARMOR_GREY, html_escape(original_text(was[0])))
        if others:
            part += '<span style="color:%s"> \u00b7 %s</span>' % (
                ARMOR_GREY, html_escape(tr("also changed by %s") % ", ".join(others)))
        parts.append(part)
    if rest:
        parts.append('<span style="color:%s">%s</span>' % (ARMOR_GREY, html_escape(tr("and %d more") % rest)))
    title = title or (tr("Hairstyles: %s") if hairs else tr("Weapon files: %s") if weapons else tr("Armor files: %s"))
    return html_escape(title % "\x00").replace("\x00", ", ".join(parts))


def armor_tip(items):
    """Every armor of the line on its own line (the hover text)."""
    return "\n".join(label + (" " + original_text(was[0]) if was else "")
                     + (" \u00b7 " + tr("also changed by %s") % ", ".join(others) if others else "")
                     for label, others, *was in items)


def show_armors(label, spots, names, others, weapons=False, before=None, hairs=False, shared=()):
    """Fill an armor line label (rich text) for these (armor, body); hidden when there are none. weapons: the weapon
    line (spots of weapons), hairs: the hairstyle line. before (core.armor_originals): the armors that were moved name what they were.
    shared (core.weapon_shared): the weapon types whose effects or sound are changed, named after the weapons."""
    if not spots and not shared:
        label.setVisible(False)
        return
    more = [(text, []) for text in shared_labels(shared, names)]
    items, rest = core.armor_line(spots, names, others, color_text=tr("%d colors"), before=before)
    line = (items + more if not rest else items, rest + (len(more) if rest else 0), weapons, hairs)
    label.set_line(armor_html(*line), armor_html(*line, originals=True))
    label.setToolTip(armor_tip(core.armor_line(spots, names, others, len(spots), group=False, before=before)[0]
                               + more))
    label.setVisible(True)


def show_outfits(label, outfits, names):
    """Fill the line of the characters' outfits ("NPC outfits: Alma "...""); hidden when there are none to name."""
    names = core.outfit_labels(outfits, names)
    if names:
        shown = [(n, []) for n in names]
        html = armor_html(shown[:core.ARMOR_LINE_MOST], max(len(shown) - core.ARMOR_LINE_MOST, 0),
                          title=tr("NPC outfits: %s"))
        label.set_line(html, html)
        label.setToolTip(armor_tip(shown))
    label.setVisible(bool(names))


def new_equipment_label():
    """The line under the armor, weapon and hairstyle lines when the tables do not have one of them."""
    label = QtWidgets.QLabel(tr("Some equipment has no known name. Update the equipment list from the Tools menu."))
    label.setWordWrap(True)
    label.setStyleSheet("QLabel { color: %s; }" % NOTE_WARN)
    label.setVisible(False)
    return label


_new_equipment_mod = None       # name of the mod the line above was first shown for since MO2 started


def tell_new_equipment(mod_name, spots, names):
    """Whether to show new_equipment_label for this mod: once per MO2 run, as what to do is the same for every mod. It
    stays with the mod it was first shown for, so it does not vanish while that mod is looked at."""
    global _new_equipment_mod
    key = mod_name.strip().lower()
    if _new_equipment_mod not in (None, key) or not core.has_new_equipment(spots, names):
        return False
    _new_equipment_mod = key
    return True


def originals_fit(short, long):
    """Whether a line of long rows of text may take the place of one of short rows: no row more."""
    return long <= short


class ArmorLabel(QtWidgets.QLabel):
    """An armor, weapon or hairstyle line. What moved ones were ("[original: ...]") shows only while it makes the line
    no row longer at the label's width; checked again when the width changes."""

    def __init__(self):
        super().__init__()
        self._short = self._long = ""
        self._shown = None

    def set_line(self, short, long):
        """short: the line without the originals, long: with them (the same when nothing was moved)."""
        self._short, self._long = short, long
        self._shown = None
        self._fit()

    def _rows(self, html, width):
        """How many rows html takes when wrapped at width."""
        doc = QtGui.QTextDocument()
        doc.setDocumentMargin(0)
        doc.setDefaultFont(self.font())
        doc.setHtml(html)
        doc.setTextWidth(width)
        doc.size()                      # lays the text out
        return doc.firstBlock().layout().lineCount()

    def _fit(self):
        text = self._short
        try:
            width = self.contentsRect().width()
            if self._long != self._short and width > 0 and originals_fit(
                    self._rows(self._short, width), self._rows(self._long, width)):
                text = self._long
        except Exception:
            log_exc("armor line: originals")
        if text != self._shown:
            self._shown = text
            self.setText(text)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._long != self._short:
            self._fit()


def armor_label():
    label = ArmorLabel()
    label.setTextFormat(Qt.TextFormat.RichText)
    label.setWordWrap(True)
    label.setVisible(False)
    return label


ADD_BAND_STYLE = ("#fluffylikeNameRow { background: #1f4e79; border-radius: 4px; }"
                  " #fluffylikeNameRow > QLabel, #fluffylikeNameRow > QCheckBox { color: white; }")


class NameRow(QtWidgets.QWidget):
    """Row for setting the name to install a mod under: pick a candidate or type one.

    candidates: suggested names (the first is the default). installed: names of installed mods.
    adds: (mod names, default, note[, guess[, title]]) to offer adding the options to an installed mod instead (see
    add_to): the mods to pick from, the one to start with (None: the check box starts off), note(mod name),
    the hint to show for it, the mod to show first otherwise and title(mod name), the window title while adding to
    it. None: not offered.
    """
    changed = QtCore.pyqtSignal()

    def __init__(self, candidates, installed, parent=None, adds=None, added=None, moved=None):
        super().__init__(parent)
        self._added = added         # added(installed mod name) -> core.added_names of it, or None
        self._moved = moved         # moved(installed mod name) -> armor_move.changed of it, or None
        self._moved_seen = {}       # its answers: the hint is written again with every click in the window
        candidates = core.name_candidates(candidates)
        self._installed = dict((n.lower(), n) for n in installed)
        self.box = QtWidgets.QComboBox()
        self.box.setEditable(True)
        self.box.setInsertPolicy(QtWidgets.QComboBox.InsertPolicy.NoInsert)
        self.box.setSizePolicy(QtWidgets.QSizePolicy.Policy.Expanding, QtWidgets.QSizePolicy.Policy.Fixed)
        self.box.setMinimumContentsLength(30)
        self.box.addItems(candidates)
        shown = set(n.lower() for n in candidates)
        rest = sorted((n for n in installed if n.lower() not in shown), key=core.natural_key)
        if rest:
            if candidates:
                self.box.insertSeparator(self.box.count())
            # a title line, so it is clear the names below are other mods already installed (picking one updates it)
            self.box.addItem("\u2500 %s \u2500" % tr("Installed mods"))
            model = self.box.model()
            title = model.item(self.box.count() - 1) if hasattr(model, "item") else None
            if title is not None:
                title.setFlags(Qt.ItemFlag.NoItemFlags)       # cannot be picked
            self.box.addItems(rest)
        # typed text is completed from the names only (not from the title line)
        comp = QtWidgets.QCompleter(candidates + rest, self.box)
        comp.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        comp.setFilterMode(Qt.MatchFlag.MatchContains)
        comp.setCompletionMode(QtWidgets.QCompleter.CompletionMode.PopupCompletion)
        self.box.setCompleter(comp)
        self.box.setEditText(candidates[0] if candidates else "")
        self.box.setToolTip(tr("Pick a suggested name or the name of an installed mod, or type one.\n"
                               "Picking the name of an installed mod updates that mod."))
        self.note = QtWidgets.QLabel()
        self.note.setWordWrap(True)
        self.note.setTextFormat(Qt.TextFormat.RichText)     # one line may be coloured (set_note); text is escaped
        self.label = QtWidgets.QLabel(tr("Mod name"))
        top = QtWidgets.QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.addWidget(self.label)
        top.addWidget(self.box, 1)
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addLayout(top)
        self._lay = lay
        self.setObjectName("fluffylikeNameRow")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)     # so the band colour is painted
        self.add_box = None
        self.target = None
        self._add_note = None
        self.title_for = None
        if adds is not None and adds[0]:
            targets, default, self._add_note = adds[:3]
            guess = adds[3] if len(adds) > 3 else None
            self.title_for = adds[4] if len(adds) > 4 else None
            self.target = QtWidgets.QComboBox()
            self.target.setSizePolicy(QtWidgets.QSizePolicy.Policy.Expanding, QtWidgets.QSizePolicy.Policy.Fixed)
            self.target.addItems(sorted(targets, key=core.natural_key))
            # nothing picked unless suggested or guessed: the first mod by name is not shown as if chosen
            self.target.setPlaceholderText(tr("Pick a mod"))
            self.target.setCurrentIndex(-1)
            if default or guess:
                self.target.setCurrentText(default or guess)
            top.addWidget(self.target, 1)
            self.add_box = QtWidgets.QCheckBox(tr("Add as options to an installed mod"))
            self.add_box.setChecked(bool(default))
            tip = tr("Puts this archive's options into the chosen mod. No new mod is made.\n"
                     "Installing the same archive again replaces only the options it put in before with this version.")
            self.add_box.setToolTip(tip)
            self.target.setToolTip(tip)
            lay.addWidget(self.add_box)
            self.add_box.toggled.connect(lambda _on: self._mode_changed())
            self.target.currentTextChanged.connect(lambda _t: self.changed.emit())
            self._mode_changed(emit=False)
        lay.addWidget(self.note)
        # the options added to the replaced mod: one short line, which files and what the buttons do on hover
        self.added_label = QtWidgets.QLabel()
        self.added_label.setTextFormat(Qt.TextFormat.RichText)
        self.added_label.setVisible(False)
        lay.addWidget(self.added_label)
        self.moved_label = QtWidgets.QLabel('<span style="color:%s">%s</span>' % (NOTE_WARN, html_escape(
            tr("The armor, weapons and hairstyles you changed go back to the original."))))
        self.moved_label.setTextFormat(Qt.TextFormat.RichText)
        self.moved_label.setWordWrap(True)
        self.moved_label.setVisible(False)
        lay.addWidget(self.moved_label)
        self.box.editTextChanged.connect(lambda _t: self.changed.emit())

    def _mode_changed(self, emit=True):
        adding = self.add_box.isChecked()
        self.box.setVisible(not adding)
        self.target.setVisible(adding)
        self.label.setText(tr("Add to") if adding else tr("Mod name"))
        # while adding, a blue band around the row and a bold hint: this is not an ordinary installation
        self.setStyleSheet(ADD_BAND_STYLE if adding else "")
        m = 8 if adding else 0
        self._lay.setContentsMargins(m, m, m, m)
        f = self.note.font()
        f.setBold(adding)
        self.note.setFont(f)
        if emit:
            self.changed.emit()

    def add_to(self):
        """The installed mod to add the options to, or None to install as a mod of its own."""
        if self.add_box is None or not self.add_box.isChecked():
            return None
        return self.target.currentText() or None

    def mod_name(self):
        """The cleaned name, or '' if it is unusable. While adding to an installed mod, that mod's name
        ('' until one is picked)."""
        if self.add_box is not None and self.add_box.isChecked():
            return self.add_to() or ""
        return core.clean_mod_name(self.box.currentText())

    def existing(self):
        """Real name of the installed mod that equals the typed name (case-insensitive), or None.
        None while adding to an installed mod (add_to)."""
        if self.add_to():
            return None
        return self._installed.get(self.mod_name().lower())

    def added_here(self):
        """[(file, [option names])] added from other archives to the installed mod this name replaces, or []."""
        name = self.existing()
        if not name or self._added is None:
            return []
        try:
            return list(self._added(name) or [])
        except Exception:
            return []

    def moved_here(self):
        """Whether the installed mod this name replaces has armor, weapons or hairstyles moved to another place."""
        name = self.existing()
        if not name or self._moved is None:
            return False
        if name not in self._moved_seen:
            try:
                self._moved_seen[name] = bool(self._moved(name))
            except Exception:
                log_exc("moved here")
                self._moved_seen[name] = False
        return self._moved_seen[name]

    def set_note(self, extra=""):
        """Update the hint under the name for the current name."""
        lines = []          # (text, colour or None)
        if self.add_to():
            note = self._add_note(self.add_to()) if self._add_note is not None else ""
            if note:
                lines.append((note, None))
        elif self.add_box is not None and self.add_box.isChecked():
            lines.append((tr("Pick the mod to add the options to."), None))
        elif not self.mod_name():
            lines.append((tr("Type a mod name to be able to install."), None))
        elif self.existing():
            # the installed mod is removed and installed again (the OK button says so, and the installer answers
            # MO2's question with Replace): the first sentence in amber
            lines.append([(tr("This mod is already installed."), NOTE_WARN),
                          (tr("It is removed and installed again. To install it separately, change the name."), None)])
        added = self.added_here() if self.existing() and not self.add_to() else []
        if added:
            # not in this archive: options put into the installed mod from other files
            text = html_escape(tr("+ %d added to the installed mod") % sum(len(names) for _s, names in added))
            tip = added_tip(added)
            tip += "\n\n" + tr("%s: the added options are removed too.") % tr("Replace") + "\n" \
                + tr("%s: the added options are kept.") % tr("Keep added options and replace")
            self.added_label.setText(text)
            self.added_label.setToolTip(tip)
        self.added_label.setVisible(bool(added))
        self.moved_label.setVisible(self.moved_here())
        if extra:
            lines.extend((x, None) for x in extra.split("\n"))
        html = []
        for line in lines:
            parts = []
            for text, colour in (line if isinstance(line, list) else [line]):
                t = html_escape(text)
                parts.append('<span style="color:%s">%s</span>' % (colour, t) if colour else t)
            html.append(" ".join(parts))
        self.note.setText("<br>".join(html))
        self.note.setVisible(bool(lines))


def keep_button(dialog, buttons):
    """The "keep added options and replace" button (shown by update_keep), placed before OK. The dialog's
    _keep_pressed tells which accept button closed it."""
    keep = buttons.addButton(tr("Keep added options and replace"), QtWidgets.QDialogButtonBox.ButtonRole.AcceptRole)
    keep.setVisible(False)
    dialog._keep_pressed = False
    keep.clicked.connect(lambda: setattr(dialog, "_keep_pressed", True))
    return keep


KEY_OK, KEY_CANCEL = "Enter", "Esc"         # Qt's own keys of a window, shown on hover


def update_keep(keep, ok, row):
    """Show the keep button (as the default) only while the name replaces an installed mod with added options."""
    show = bool(row.added_here())
    keep.setVisible(show)
    keep.setEnabled(bool(row.mod_name()))
    keep.setDefault(show)
    ok.setDefault(not show)
    keep.setToolTip(KEY_OK if show else "")
    ok.setToolTip("" if show else KEY_OK)


def ok_text(row):
    """OK button text for the name row: 'Replace' while the name is an installed mod (it is removed and installed
    again), 'OK' otherwise."""
    return tr("Replace") if row is not None and row.existing() else tr("OK")


def shows_list_tools(options):
    """Whether the option window shows Enable all, Disable all and "pick one per colour": only with two or more
    options (cover and header rows do not count), since with one they have nothing to act on."""
    return sum(1 for o in options if o.kind == "option") > 1


def window_title(row, versions, default):
    """Title of a window with a name row: adding options (add_title), updating an installed mod (update_title), else
    default."""
    title = add_title(row)
    if not title and row.existing():
        title = update_title(row.existing(), versions)
    return title or default


def add_title(row):
    """Window title while the name row adds the options to an installed mod, '' otherwise."""
    target = row.add_to() if row is not None else None
    if not target:
        return ""
    if getattr(row, "title_for", None) is not None:
        try:
            return row.title_for(target)
        except Exception:
            log_exc("add title")
    return tr("Add options - %s") % target


class NameDialog(QtWidgets.QDialog):
    """Window that asks only for the name when a mod without options is installed."""

    def __init__(self, candidates, installed, parent=None, adds=None, added=None, versions=None, moved=None):
        super().__init__(parent)
        self._title = tr("Choose mod name")
        self._versions = versions
        self.setWindowTitle(self._title)
        self.name_row = NameRow(candidates, installed, adds=adds, added=added, moved=moved)
        buttons = QtWidgets.QDialogButtonBox()
        self._keep = keep_button(self, buttons)
        self._ok = buttons.addButton(tr("OK"), QtWidgets.QDialogButtonBox.ButtonRole.AcceptRole)
        self._ok.clicked.connect(lambda: setattr(self, "_keep_pressed", False))
        self._ok.setToolTip(KEY_OK)
        buttons.addButton(tr("Cancel"), QtWidgets.QDialogButtonBox.ButtonRole.RejectRole).setToolTip(KEY_CANCEL)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay = QtWidgets.QVBoxLayout(self)
        lay.addWidget(QtWidgets.QLabel(tr("This mod has no options to choose. Set the name to install it under.")))
        lay.addWidget(self.name_row)
        lay.addStretch(1)
        lay.addWidget(buttons)
        self._ok.setDefault(True)       # only once it is in the window (see OptionsDialog)
        self.name_row.changed.connect(self._name_changed)
        self._name_changed()
        self.setMinimumWidth(520)
        self.name_row.box.lineEdit().selectAll()

    def mod_name(self):
        return self.name_row.mod_name()

    def add_to(self):
        return self.name_row.add_to()

    def keep_added(self):
        """Whether "keep added options and replace" closed the window."""
        return bool(self._keep_pressed and self.name_row.added_here())

    def _name_changed(self):
        self._ok.setEnabled(bool(self.name_row.mod_name()))
        self._ok.setText(ok_text(self.name_row))
        update_keep(self._keep, self._ok, self.name_row)
        self.name_row.set_note()
        self.setWindowTitle(window_title(self.name_row, self._versions, self._title))


# the option window's keys for the current row (with_keys shows them in its right-click menu)
KEY_UP, KEY_DOWN, KEY_TOP, KEY_BOTTOM, KEY_DELETE = "Ctrl+Up", "Ctrl+Down", "Ctrl+Home", "Ctrl+End", "Del"
KEY_OPTIONS = "F4"              # opens the option window of the selected mod, and closes it again as Cancel does


def window_key(window, keys, does):
    """A key that works anywhere in that window, once per press."""
    short = QtGui.QShortcut(QtGui.QKeySequence(keys), window)
    short.setAutoRepeat(False)
    short.activated.connect(does)


def with_keys(text, keys):
    """A menu text with its keys at the right. Only shown: as the entry's own shortcut they would be there twice."""
    return "%s\t%s" % (text, QtGui.QKeySequence(keys).toString(QtGui.QKeySequence.SequenceFormat.NativeText))


class TextBox(QtWidgets.QScrollArea):
    """A label as high as its text, at least `least` and at most `most` lines; more scrolls. The height is worked out
    again whenever the width or the text changes (call fit after setText)."""

    def __init__(self, label, least, most):
        super().__init__()
        self._label, self._least, self._most = label, least, most
        self.setWidgetResizable(True)
        self.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setWidget(label)

    def fit(self):
        border = 2 * self.frameWidth()                      # MO2's themes draw one
        need = self._label.heightForWidth(self.width() - border)
        line = self._label.fontMetrics().lineSpacing() + 1  # some lines are a pixel higher (signs from other fonts)
        most = self._most * line
        # only for a long text: a bar that came up once would stay, as the text gets higher in the width it leaves
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded if need > most
                                        else Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setFixedHeight(max(self._least * line, min(need, most)) + border)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if event.size().width() != event.oldSize().width():
            QtCore.QTimer.singleShot(0, self.fit)   # in the middle of a resize the inside would keep its old height


def keep_panes(split, pane):
    """Dragging the divider to the end stops at the panes' least widths instead of hiding one."""
    pane.setMinimumWidth(PANE_LEAST)
    split.setChildrenCollapsible(False)


class OptionsDialog(QtWidgets.QDialog):
    """options: list of core.Option sorted by name. enabled: option folder names to turn on.

    At install time, pass names=(suggested names, installed mod names[, adds]) to get the name row (adds: see NameRow).
    previous(mod name, adding) returns what was enabled in that installed mod (folder and display names, matched with
    core.match_enabled), or None if this plugin does not manage that mod. adding: the options are being added to that
    mod (only what was enabled from this same file counts).
    sources: {option folder: file it was added from} (core.option_sources): those rows get a "+" and say so on hover.
    """

    def __init__(self, title, options, enabled, parent=None, other_paks=0, names=None, previous=None, sources=None,
                 added=None, mod_path=None, deleted=None, versions=None, armors=None, moved=None):
        super().__init__(parent)
        # armors: (names, others) for the armor line of the option shown: names from core.armor_display_names,
        # others {(armor, body): [other enabled mods that change it]}. None: no line
        self._armors = armors
        # deleted(installed mod name) -> its deleted options (core.deleted_options); versions(name) -> (installed,
        # new) version, for the title while updating
        self._deleted_of = deleted
        self._versions = versions
        self._again_names = []                 # deleted options of the replaced mod that this version has again
        self._again_for = None
        # mod_path: the installed mod, when changing its options. Its turned-off options can then be deleted from
        # the right-click menu (core.delete_options, at once); the deleted names end up in self.deleted
        self._mod_path = mod_path
        self._saved_on = set(enabled)          # enabled in the mod now: their files are deployed, not deletable
        self._gone = set()                     # options deleted while the window is open
        self._order_before = [o.folder for o in options if o.kind != "skip"]
        self.deleted = []
        self._mod_name = title
        # the window opened later from "Change options" has no name row
        self._title = (tr("Choose options - %s") if names is not None else tr("Change options - %s")) % title
        self.setWindowTitle(self._title)
        self._default_enabled = list(enabled)
        self._previous = previous
        self._loaded_from = None               # lowercase name of the installed mod the choices were loaded from
        self._touched = False                  # whether the user changed a check box
        self._loading = False
        self._loaded_count = 0
        self.name_row = NameRow(names[0], names[1], adds=names[2] if len(names) > 2 else None, added=added,
                                moved=moved) \
            if names is not None else None
        self._options = [o for o in options if o.kind != "skip"]
        self._other_paks = other_paks          # paks already used by other mods
        self._cover = core.pick_cover(self._options)
        # a hair mod: the hair adjust files of its options are not armors, also in an option without the hair itself
        self._hair_mod = any(o.kind == "option" and core.has_hair(o.loose) for o in self._options)
        self._groups = core.exclusive_groups(self._options)
        self._group_of = {}
        for gi, g in enumerate(self._groups):
            for o in g:
                self._group_of[o.folder] = gi

        self.list = QtWidgets.QTreeWidget()
        self.list.setHeaderHidden(True)
        self.list.setRootIsDecorated(False)
        self.list.setUniformRowHeights(True)
        self.list.setItemDelegate(GroupDelegate(self.list))
        bold = self.list.font()
        bold.setBold(True)
        on = set(enabled)
        extras = core.folder_extras(self._options)
        sources = sources or {}
        self._sources = sources
        for i, o in enumerate(self._options):
            source = sources.get(o.folder) if o.kind == "option" else None   # only option rows get the "+"
            it = QtWidgets.QTreeWidgetItem([ADDED_ROOM + o.name if source else o.name])
            it.setData(0, ROLE_INDEX, i)
            if source:
                it.setData(0, ROLE_ADDED, True)
            tip = o.folder + ("\n" + tr("Added from %s") % source if source else "")
            it.setToolTip(0, tip)
            if o.folder in extras:
                it.setData(0, ROLE_EXTRA, extras[o.folder])
            if o.kind == "option":
                it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                it.setCheckState(0, Qt.CheckState.Checked if o.folder in on else Qt.CheckState.Unchecked)
                gi = self._group_of.get(o.folder)
                if gi is not None:
                    it.setData(0, ROLE_GROUP, gi)
                    it.setToolTip(0, "%s\n%s" % (tip, tr("same-colour group (of %d), usually only one is picked") % len(self._groups[gi])))
            elif o.kind == "header":
                it.setFont(0, bold)
                it.setText(0, "── %s ──" % o.name)
                it.setFlags(Qt.ItemFlag.ItemIsEnabled)
            else:
                it.setText(0, "ⓘ %s" % o.name)
            self.list.addTopLevelItem(it)

        self.image = ImageView()
        self.title = QtWidgets.QLabel()
        f = self.title.font()
        f.setBold(True)
        f.setPointSizeF(f.pointSizeF() * 1.15)
        self.title.setFont(f)
        self.title.setWordWrap(True)
        self.desc = QtWidgets.QLabel()
        self.desc.setWordWrap(True)
        self.desc.setTextFormat(Qt.TextFormat.PlainText)
        self.desc.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self.desc.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        # not lower than DESC_LINES[0] lines, or the image would change its size with every option picked
        self.desc_scroll = TextBox(self.desc, *DESC_LINES)
        self.warn = QtWidgets.QLabel()
        self.warn.setWordWrap(True)
        self.warn.setTextFormat(Qt.TextFormat.PlainText)
        self.warn.setStyleSheet("QLabel { color: #ffb347; }")
        # many warnings (every option turned on) would push the image down to nothing: they scroll in a box of at
        # most WARN_LINES lines, as high as the text when it is shorter
        self.warn_scroll = TextBox(self.warn, 1, WARN_LINES)
        self.warn_scroll.setVisible(False)
        self.status = QtWidgets.QLabel()
        self.gone_label = faint_label(self.list)    # options deleted before and in this window, left of the status
        self._before = core.deleted_options(mod_path) if mod_path is not None else []
        self.added_count = faint_label(self.list)   # options added from other files, between the two
        # when updating: delete again the options deleted from the old version (off at first, not remembered)
        self.again_box = QtWidgets.QCheckBox()
        self.again_box.setStyleSheet("QCheckBox { color: %s; font-weight: bold; }" % NOTE_WARN)
        self.again_box.setVisible(False)

        right = QtWidgets.QWidget()
        rl = QtWidgets.QVBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.addWidget(self.image, 1)
        rl.addWidget(self.title)
        self.armor = armor_label()
        rl.addWidget(self.armor)
        self.weapon = armor_label()
        rl.addWidget(self.weapon)
        self.hair = armor_label()
        rl.addWidget(self.hair)
        self.outfit = armor_label()
        rl.addWidget(self.outfit)
        self.new_equipment = new_equipment_label()
        rl.addWidget(self.new_equipment)
        rl.addWidget(self.desc_scroll)
        rl.addWidget(self.warn_scroll)

        split = QtWidgets.QSplitter(Qt.Orientation.Horizontal)
        split.addWidget(self.list)
        split.addWidget(right)
        split.setStretchFactor(0, 2)
        split.setStretchFactor(1, 3)
        keep_panes(split, self.list)
        self._split = split
        split.handle(1).setToolTip(tr("Drag: resize the panes / Double-click (title bar too): window back to its first size"))
        split.handle(1).installEventFilter(self)

        all_on = QtWidgets.QPushButton(tr("Enable all"))
        all_off = QtWidgets.QPushButton(tr("Disable all"))
        all_on.clicked.connect(lambda: self._set_all(True))
        all_off.clicked.connect(lambda: self._set_all(False))
        # shown only while options are out of their default order, so moving one by mistake is noticed
        self.reset_order = QtWidgets.QPushButton(tr("Reset order"))
        self.reset_order.clicked.connect(lambda: self._reorder(sorted(self._options, key=lambda o: o.place)))
        self.reset_order.setVisible(mod_path is not None and not self._in_default_order())
        for b in (all_on, all_off, self.reset_order):   # a click leaves the focus in the list, so Enter is OK after it
            b.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.one_colour = QtWidgets.QCheckBox(tr("Pick one per colour"))
        self.one_colour.setToolTip(tr("Rows with circles of the same colour are options that overwrite the same files.\n"
                                      "While this is on, turning one on turns off the others of its colour.\n"
                                      "While it is off, Enable all turns them all on too."))
        self.one_colour.setChecked(load_one_colour())
        self.one_colour.toggled.connect(save_one_colour)
        if not shows_list_tools(options):
            for w in (all_on, all_off, self.one_colour):
                w.setVisible(False)
        buttons = QtWidgets.QDialogButtonBox()
        self._keep = keep_button(self, buttons)
        ok = buttons.addButton(tr("OK"), QtWidgets.QDialogButtonBox.ButtonRole.AcceptRole)
        ok.clicked.connect(lambda: setattr(self, "_keep_pressed", False))
        ok.setToolTip(KEY_OK)
        buttons.addButton(tr("Cancel"), QtWidgets.QDialogButtonBox.ButtonRole.RejectRole).setToolTip(KEY_CANCEL)
        self._ok = ok
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        if mod_path is not None:                # not while installing: it would cancel the install
            window_key(self, KEY_OPTIONS, self.reject)
        # left: what acts on the list; right: the result and the buttons that end the window
        bottom = QtWidgets.QHBoxLayout()
        bottom.addWidget(all_on)
        bottom.addWidget(all_off)
        bottom.addWidget(self.reset_order)
        bottom.addSpacing(16)
        bottom.addWidget(self.one_colour)
        bottom.addStretch(1)
        bottom.addWidget(self.gone_label)
        bottom.addSpacing(8)
        bottom.addWidget(self.added_count)
        bottom.addSpacing(8)
        bottom.addWidget(self.status)
        bottom.addSpacing(8)
        bottom.addWidget(buttons)

        lay = QtWidgets.QVBoxLayout(self)
        if self.name_row is not None:
            lay.addWidget(self.name_row)
            lay.addWidget(self.again_box)
        lay.addWidget(split, 1)
        lay.addLayout(bottom)
        ok.setDefault(True)         # only once it is in the window: before, Enter pressed the first button (Enable all)

        self.list.currentItemChanged.connect(lambda cur, _prev: self._show(cur))
        self.list.itemChanged.connect(self._on_item_changed)
        if mod_path is not None:
            self.list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            self.list.customContextMenuRequested.connect(self._menu)
            for keys, how in ((KEY_UP, "up"), (KEY_DOWN, "down"), (KEY_TOP, "top"), (KEY_BOTTOM, "bottom")):
                self._key(keys, lambda rows, how=how: self._rearrange(rows, self._moved(rows, how)))
            self._key(KEY_DELETE, self._delete_picked, repeat=False)
            # Ctrl and Shift+click pick several options, to move or delete them at once
            self.list.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.ExtendedSelection)
        self._restore_geometry()
        self._show(None)
        self._update_warnings()
        if self.name_row is not None:
            self.name_row.changed.connect(self._name_changed)
            self._name_changed()
            self.list.setFocus()
        for i in range(self.list.topLevelItemCount()):
            it = self.list.topLevelItem(i)
            if self._options[i].kind != "header":
                self.list.setCurrentItem(it)
                break

    # ---- result ----
    def mod_name(self):
        """The cleaned name from the name row, or None if there is no name row."""
        return self.name_row.mod_name() if self.name_row is not None else None

    def add_to(self):
        """The installed mod to add the options to, or None."""
        return self.name_row.add_to() if self.name_row is not None else None

    def keep_added(self):
        """Whether "keep added options and replace" closed the window."""
        return bool(self._keep_pressed and self.name_row is not None and self.name_row.added_here())

    def delete_again(self):
        """Whether to delete again the options deleted from the replaced mod (the check box was on)."""
        return bool(self._again_names and self.again_box.isChecked())

    def order(self):
        """The options (names) in the order the user moved them into, [] for the default order. None if not moved."""
        names = [o.folder for o in self._options]
        if names == self._order_before:
            return None
        return [] if self._in_default_order() else names

    def enabled(self):
        out = []
        for i in range(self.list.topLevelItemCount()):
            it = self.list.topLevelItem(i)
            if self._options[i].kind == "option" and it.checkState(0) == Qt.CheckState.Checked:
                out.append(self._options[i].folder)
        return out

    # ---- behaviour ----
    def _set_checked(self, folders):
        """Turn on only the options in folders. Returns how many were turned on."""
        on = set(folders)
        n = 0
        self._loading = True
        self.list.blockSignals(True)
        try:
            for i in range(self.list.topLevelItemCount()):
                if self._options[i].kind == "option":
                    hit = self._options[i].folder in on
                    n += hit
                    self.list.topLevelItem(i).setCheckState(
                        0, Qt.CheckState.Checked if hit else Qt.CheckState.Unchecked)
        finally:
            self.list.blockSignals(False)
            self._loading = False
        self.list.viewport().update()
        self._update_warnings()
        return n

    def _set_all(self, on):
        """Disable all turns everything off. Enable all turns on the rest; while "only one of overlapping options"
        is on, it leaves the pick-one groups alone."""
        self._touched = True
        skip_groups = on and self.one_colour.isChecked()
        self.list.blockSignals(True)
        for i in range(self.list.topLevelItemCount()):
            o = self._options[i]
            if o.kind != "option" or o.folder in self._gone or (skip_groups and o.folder in self._group_of):
                continue
            self.list.topLevelItem(i).setCheckState(
                0, Qt.CheckState.Checked if on else Qt.CheckState.Unchecked)
        self.list.blockSignals(False)
        self.list.viewport().update()
        self._update_warnings()

    def _on_item_changed(self, item, _col):
        if self._loading:
            return
        self._touched = True
        # with "one per colour" on, turning an option on turns off the others of its colour. With it off, options of
        # one colour may be on together and only the warning line tells that they overlap
        if self.one_colour.isChecked() and item.checkState(0) == Qt.CheckState.Checked:
            o = self._options[item.data(0, ROLE_INDEX)]
            off = set(core.same_colour_others(self._groups, self.enabled(), o.folder))
            if off:
                self.list.blockSignals(True)
                for i in range(self.list.topLevelItemCount()):
                    if self._options[i].folder in off:
                        self.list.topLevelItem(i).setCheckState(0, Qt.CheckState.Unchecked)
                self.list.blockSignals(False)
                self.list.viewport().update()
        self._update_warnings()

    def _name_changed(self):
        """If the name equals an installed mod, load the options that were enabled in that mod.

        Nothing is touched once the user has changed a check box.
        """
        row = self.name_row
        self._ok.setEnabled(bool(row.mod_name()))
        self._ok.setText(ok_text(row))
        update_keep(self._keep, self._ok, row)
        self.setWindowTitle(window_title(row, self._versions, self._title))
        self._update_again(row)
        adding = row.add_to()
        existing = adding or row.existing()
        prev = None
        if existing and self._previous is not None:
            try:
                prev = self._previous(existing, bool(adding))
            except Exception:
                log_exc("previous options")
                prev = None
        key = ("+" if adding else "") + existing.lower() if prev is not None else None
        if key != self._loaded_from and not self._touched:
            self._loaded_from = key
            want = core.match_enabled(prev, self._options) if prev is not None else self._default_enabled
            self._loaded_count = self._set_checked(want)
        row.set_note()

    def _update_again(self, row):
        """Show "delete the options deleted before again" while the name replaces a mod, or the options are added
        to a mod, that has deleted options this archive has again. It starts off each time the mod it is for changes."""
        adding = row.add_to()
        existing = adding or row.existing()
        names = []
        if existing and self._deleted_of is not None:
            try:
                gone = set((self._deleted_of(existing, True) if adding else self._deleted_of(existing)) or [])
            except Exception:
                log_exc("deleted options")
                gone = set()
            names = sorted((o.folder for o in self._options if o.kind in ("option", "header") and o.folder in gone),
                           key=core.natural_key)
        key = ("+" if adding else "") + existing if existing else None
        if key != self._again_for:
            self._again_for = key
            self.again_box.setChecked(False)
        self._again_names = names
        self.again_box.setText(tr("Delete the options deleted before again (%d)") % len(names))
        self.again_box.setToolTip("\n".join(names))
        self.again_box.setVisible(bool(names))

    def _show(self, item):
        o = self._options[item.data(0, ROLE_INDEX)] if item is not None else self._cover
        if o is None:
            self.image.set_image(None, empty_icon=empty_image_pixmap())
            self.title.setText("")
            self.desc.setText("")
            self.desc_scroll.fit()
            self.armor.setVisible(False)
            self.weapon.setVisible(False)
            self.hair.setVisible(False)
            self.outfit.setVisible(False)
            self.new_equipment.setVisible(False)
            return
        try:
            spots = (core.equip_spots_of_files(o.loose, self._hair_mod) if o.kind == "option" and self._armors
                     else set())
            info = self._armors or ({}, {})
            show_armors(self.armor, {s for s in spots if core.is_armor(s)}, *info)
            show_armors(self.weapon, {s for s in spots if core.is_weapon(s)}, *info, weapons=True,
                        shared=core.weapon_shared(o.loose) if o.kind == "option" and self._armors else ())
            show_armors(self.hair, {s for s in spots if core.is_hair(s)}, *info, hairs=True)
            show_outfits(self.outfit, core.outfits_of_files(o.loose) if o.kind == "option" and self._armors else (),
                         info[0])
            self.new_equipment.setVisible(tell_new_equipment(self._mod_name, spots, info[0]))
        except Exception:
            log_exc("armor line")
            self.armor.setVisible(False)
            self.weapon.setVisible(False)
            self.hair.setVisible(False)
            self.outfit.setVisible(False)
            self.new_equipment.setVisible(False)
        path = o.image
        fallback = False
        if not path and self._cover is not None:
            path, fallback = self._cover.image, True
        self.image.set_image(path, empty_icon=None if path else empty_image_pixmap())
        self.title.setText(o.name)
        lines = []
        if o.description:
            lines.append(o.description)
        extra = []
        for k, label in (("version", "Version %s"), ("author", "Author %s")):
            if o.info.get(k, "").strip():
                extra.append(tr(label) % o.info[k].strip())
        if o.kind == "option":
            n = len(o.loose)
            if o.paks:
                extra.append(tr("paks: %d") % len(o.paks))
            if n:
                extra.append(tr("files: %d") % n)
        if fallback and o.kind == "option":
            extra.append(tr("This option has no image, so the cover is shown"))
        if extra:
            lines.append(" · ".join(extra))
        self.desc.setText("\n".join(lines))
        self.desc_scroll.fit()

    def _update_warnings(self):
        on = set(self.enabled())
        msgs = []
        for g in self._groups:
            picked = [o for o in g if o.folder in on]
            if len(picked) > 1:
                msgs.append(tr("⚠ Options of one colour enabled: %d (files they share come from '%s', the lowest in the list): %s")
                            % (len(picked), picked[-1].name, ", ".join(o.name for o in picked)))
        paks = sum(len(o.paks) for o in self._options if o.folder in on)
        total = self._other_paks + paks
        if paks and total >= core.pak_warn():
            msgs.append(tr("⚠ Paks enabled in total: %d. Paks beyond %d are not loaded.")
                        % (total, core.pak_limit()))
        self.warn.setText("\n".join(msgs))
        self.warn_scroll.setVisible(bool(msgs))
        self.warn_scroll.fit()
        n_opt = sum(1 for o in self._options if o.kind == "option" and o.folder not in self._gone)
        text = tr("Enabled options %d / %d") % (len(on), n_opt)
        if paks:
            text += " · " + tr("paks: %d") % paks
        self.status.setText(text)
        names = sorted(set(self._before) | set(self.deleted), key=core.natural_key)
        show_deleted(self.gone_label, names, tr("\u2212 %d deleted"))
        if self._mod_path is not None:
            by = {}
            for o in self._options:
                src = self._sources.get(o.folder) if o.kind == "option" and o.folder not in self._gone else None
                if src:
                    by.setdefault(src, []).append(o.folder)
            groups = sorted(((s, sorted(n, key=core.natural_key)) for s, n in by.items()),
                            key=lambda g: (-len(g[1]), g[0].lower()))
            n = sum(len(g[1]) for g in groups)
            self.added_count.setText(tr("+ %d added") % n if n else "")
            self.added_count.setToolTip(added_tip(groups))
            self.added_count.setVisible(bool(n))
        else:
            self.added_count.setVisible(False)

    # ---- moving options (right-click or keys, when changing an installed mod; kept when the window ends with OK) ----
    def _key(self, keys, does, repeat=True):
        """Keys that work on the picked rows (or the current one) while the list has the focus."""
        def pressed():
            rows = self._picked()
            item = self.list.currentItem()
            if len(rows) < 2:           # a divider can be the current row, but not a picked one
                rows = [item.data(0, ROLE_INDEX)] if item is not None and not item.isHidden() else []
            if rows:
                does(rows)
        short = QtGui.QShortcut(QtGui.QKeySequence(keys), self.list)
        short.setContext(Qt.ShortcutContext.WidgetShortcut)
        short.setAutoRepeat(repeat)
        short.activated.connect(pressed)

    def _picked(self):
        """The rows picked in the list. Dividers cannot be, so the current one is none of them."""
        rows = [it.data(0, ROLE_INDEX) for it in self.list.selectedItems()]
        return sorted(i for i in rows if self._options[i].folder not in self._gone)

    def _set_current(self, item):
        """Make this the current row and the only picked one, also while Ctrl or Shift is held."""
        flags = QtCore.QItemSelectionModel.SelectionFlag
        self.list.setCurrentItem(item, 0, flags.ClearAndSelect | flags.Rows)

    def _in_default_order(self):
        places = [o.place for o in self._options if o.folder not in self._gone]
        return places == sorted(places)

    def _swap_with(self, i, step):
        """The row that row i changes places with when moved up (step -1) or down (1), over deleted rows; or None."""
        i += step
        while 0 <= i < len(self._options):
            if self._options[i].folder not in self._gone:
                return i
            i += step
        return None

    def _reorder(self, options):
        """Show the rows in the order of options (the same ones). The picked ones stay picked."""
        bar = self.list.verticalScrollBar()
        picked = self.list.selectedItems()
        at, cur = bar.value(), self.list.currentItem()
        self.list.blockSignals(True)
        try:
            items = dict((o.folder, it) for o, it in zip(self._options, [
                self.list.takeTopLevelItem(0) for _ in range(self.list.topLevelItemCount())]))
            self._options = list(options)
            for i, o in enumerate(self._options):
                it = items[o.folder]
                it.setData(0, ROLE_INDEX, i)
                self.list.addTopLevelItem(it)
                it.setHidden(o.folder in self._gone)
            if cur is not None:
                self._set_current(cur)
                cur.setSelected(cur in picked)
            for it in picked:
                it.setSelected(True)
        finally:
            self.list.blockSignals(False)
        bar.setValue(at)
        rank = dict((o.folder, i) for i, o in enumerate(self._options))
        self._groups = [sorted(g, key=lambda o: rank[o.folder]) for g in self._groups]
        self.reset_order.setVisible(not self._in_default_order())
        self.list.viewport().update()
        self._update_warnings()

    def _moved(self, rows, how):
        """The new order of the rows once these are moved (core.moved_rows, or "home": core.home_rows); None: as is."""
        gone = set(i for i, o in enumerate(self._options) if o.folder in self._gone)
        if how == "home":
            return core.home_rows([None if i in gone else o.place for i, o in enumerate(self._options)], rows)
        return core.moved_rows(len(self._options), rows, how, gone)

    def _rearrange(self, rows, order):
        """Show the rows in this order of theirs (_moved) and scroll to the moved ones."""
        if order is None:
            return
        cur = self.list.currentItem()
        shown = cur if cur is not None and cur.data(0, ROLE_INDEX) in rows else self.list.topLevelItem(rows[0])
        self._reorder([self._options[i] for i in order])
        self.list.scrollToItem(shown)

    # ---- deleting turned-off options and dividers (right-click or Delete, when changing an installed mod) ----
    def _deletable(self, i):
        """Whether row i is an option that is off in the mod and in the window, so its folder can be deleted."""
        o = self._options[i]
        return o.kind == "option" and o.folder not in self._gone and o.folder not in self._saved_on \
            and self.list.topLevelItem(i).checkState(0) == Qt.CheckState.Unchecked

    def _menu(self, pos):
        item = self.list.itemAt(pos)
        rows = [i for i in range(self.list.topLevelItemCount()) if self._deletable(i)]
        row = item.data(0, ROLE_INDEX) if item is not None else None
        menu = QtWidgets.QMenu(self)
        picks = self._picked()
        many = [i for i in picks if self._deletable(i)] if len(picks) > 1 else None     # None: one row, not several
        moving = picks if many is not None else [row] if row is not None else []
        order = menu.addMenu(tr("Change order"))
        places = {}                 # menu entry -> the new order of the rows
        for text, keys, how in ((tr("Up"), KEY_UP, "up"), (tr("Down"), KEY_DOWN, "down"), (tr("To top"), KEY_TOP, "top"),
                                (tr("To bottom"), KEY_BOTTOM, "bottom"), (tr("Original position"), None, "home")):
            if keys is None:
                order.addSeparator()
            entry = order.addAction(with_keys(text, keys) if keys else text)
            places[entry] = self._moved(moving, how) if moving else None
            entry.setEnabled(places[entry] is not None)
        order.setEnabled(any(places.values()))
        menu.addSeparator()
        if many is None:
            one = menu.addAction(with_keys(tr("Delete this option"), KEY_DELETE))
            one.setEnabled(row is not None and self._can_delete(row))
        else:
            one = menu.addAction(with_keys(tr("Delete the selected options (%d)") % len(many), KEY_DELETE))
            one.setEnabled(bool(many))
        every = menu.addAction(tr("Delete all turned-off options (%d)") % len(rows))
        every.setEnabled(bool(rows))
        picked = menu.exec(self.list.viewport().mapToGlobal(pos))
        if picked is None:
            return
        if picked in places:
            self._rearrange(moving, places[picked])
        elif picked is one:
            self._delete_picked(moving)
        elif picked is every:
            self._delete_options(rows)

    def _delete_picked(self, rows):
        """Delete one row (also a divider), or the turned-off options of several."""
        if len(rows) > 1:
            self._delete_options(rows)
        elif self._can_delete(rows[0]):
            self._delete(rows)

    def _delete_options(self, rows):
        """Delete the turned-off options of these rows, and the dividers left without an option."""
        rows = [i for i in rows if self._deletable(i)]
        if not rows:
            return
        left = [o for o in self._options if o.folder not in self._gone]
        empty = core.emptied_headers(left, [self._options[i].folder for i in rows])
        self._delete(rows + [i for i, o in enumerate(self._options) if o.folder in empty])

    def _can_delete(self, i):
        """Whether row i can be deleted by itself: a turned-off option or a divider."""
        o = self._options[i]
        return self._deletable(i) or (o.kind == "header" and o.folder not in self._gone)

    def _delete(self, rows):
        names = [self._options[i].folder for i in rows]
        size = "%.1f" % (core.options_size(self._mod_path, names) / (1024.0 * 1024.0))
        count = sum(1 for i in rows if self._options[i].kind == "option")    # dividers that go along are not counted
        more = sum(1 for i in rows[10:] if self._options[i].kind == "option")
        shown = [self._options[i].name for i in rows[:10]]
        if len(rows) > 10:
            shown.append("… (+%d)" % more if more else "…")
        ask = tr("Delete these %d options?") % count if count > 1 else tr("Delete these options?")
        text = "%s\n\n%s\n\n%s" % (ask + (" (%s MB)" % size if size != "0.0" else ""),
                                   "\n".join(shown),
                                   tr("To use them again, install this mod again."))
        if QtWidgets.QMessageBox.question(self, "Fluffylike", text) != QtWidgets.QMessageBox.StandardButton.Yes:
            return
        try:
            done, locked = core.delete_options(self._mod_path, names)
        except Exception:
            log_exc("delete options")
            QtWidgets.QMessageBox.warning(self, "Fluffylike", tr("Something went wrong while changing options. "
                                                                 "Check fluffylike.log in the plugin folder."))
            return
        if locked:
            QtWidgets.QMessageBox.warning(self, "Fluffylike", tr(
                "A file of this mod is in use by another program (usually the game). Close it and try again."))
            return
        gone = set(done)
        for i in range(self.list.topLevelItemCount()):
            if self._options[i].folder in gone:
                self.list.topLevelItem(i).setHidden(True)
        self._gone |= gone
        self.reset_order.setVisible(not self._in_default_order())
        self.deleted += done
        cur = self.list.currentItem()
        if cur is not None and cur.isHidden():      # on to the row below, or the one above the last
            row = self.list.indexOfTopLevelItem(cur)
            near = self._swap_with(row, 1)
            near = self._swap_with(row, -1) if near is None else near
            cur = self.list.topLevelItem(near) if near is not None else None
        if cur is not None:
            self._set_current(cur)
        self._show(cur)
        self._update_warnings()

    # ---- remember window size ----
    def _restore_geometry(self):
        geo = load_geometry()
        if geo is None or not self.restoreGeometry(geo):
            self.resize(*FIRST_SIZE)

    def _first_size(self):
        """The window, its panes and its place as they are the first time: in the middle of MO2's window. Size and
        place are remembered, so a user who changed them once could not find the first ones again."""
        if self.isMaximized():
            self.showNormal()
        self.resize(*FIRST_SIZE)
        self._split.setSizes(FIRST_PANES)
        over = self.parentWidget().window() if self.parentWidget() is not None else self
        frame = self.frameGeometry()
        frame.moveCenter(over.frameGeometry().center())
        self.move(frame.topLeft())
        screen = over.screen().availableGeometry() if over.screen() is not None else None
        if screen is not None:              # not out of the screen with MO2's window at its edge
            self.move(max(screen.left(), min(frame.left(), screen.right() + 1 - frame.width())),
                      max(screen.top(), min(frame.top(), screen.bottom() + 1 - frame.height())))

    def eventFilter(self, obj, event):
        if event.type() == QtCore.QEvent.Type.MouseButtonDblClick:      # only the divider is watched
            self._first_size()
            return True
        return super().eventFilter(obj, event)

    def event(self, event):
        # The window's whole frame sends this: only above the content is the title bar. PyQt gives a plain QEvent for
        # it, without the button and the place.
        if event.type() == QtCore.QEvent.Type.NonClientAreaMouseButtonDblClick \
                and self.mapFromGlobal(QtGui.QCursor.pos()).y() < 0:
            self._first_size()
            return True
        return super().event(event)

    def done(self, r):
        save_geometry(self.saveGeometry())
        super().done(r)


class ImageDialog(QtWidgets.QDialog):
    """Choose the image of the preview tab: the images in the mod at the left, the one picked at the right. Nothing
    changes until OK (picked)."""

    THUMB = QtCore.QSize(200, 150)

    def __init__(self, name, images, now, own, changed, parent=None, can_hide=True, lost=False):
        """images: core.mod_images. now: the image the tab shows. own: the mod's own one. changed: now was chosen by
        the user. Fluffylike's own picture (no image) comes first, unless the mod has no image anyway or
        cannot note that choice (can_hide: a mod Fluffylike installed). lost: say that the image does not outlast an
        update of the mod."""
        super().__init__(parent)
        images = ([(core.NO_PREVIEW, "")] if own and can_hide else []) + list(images)
        self.setWindowTitle(tr("Change image - %s") % name)
        self._images, self._now, self._own = images, now, own
        self._picked = None         # None: as it is; "": the mod's own image; else a path
        self.list = QtWidgets.QListWidget()
        self.list.setViewMode(QtWidgets.QListView.ViewMode.IconMode)
        self.list.setResizeMode(QtWidgets.QListView.ResizeMode.Adjust)
        self.list.setMovement(QtWidgets.QListView.Movement.Static)
        self.list.setIconSize(self.THUMB)
        self.list.setGridSize(QtCore.QSize(self.THUMB.width() + 14, self.THUMB.height() + 14))
        self.list.setUniformItemSizes(True)
        start = None
        for i, (path, text) in enumerate(images):
            it = QtWidgets.QListWidgetItem()
            it.setSizeHint(self.list.gridSize())
            it.setToolTip(text)
            it.setData(ROLE_INDEX, i)
            self.list.addItem(it)
            if start is None and self._is_now(path):
                start = it
        self.image = ImageView()
        split = QtWidgets.QSplitter(Qt.Orientation.Horizontal)
        split.addWidget(self.list)
        split.addWidget(self.image)
        split.setStretchFactor(0, 0)
        split.setStretchFactor(1, 1)
        split.setSizes([470, 610])          # two images side by side and the scroll bar
        keep_panes(split, self.list)
        from_file = QtWidgets.QPushButton(tr("Choose a file"))
        from_file.setToolTip(tr("The image is copied into the mod. The original file can be deleted."))
        from_file.setAutoDefault(False)
        from_file.clicked.connect(self._from_file)
        back = QtWidgets.QPushButton(tr("Original image"))
        back.setAutoDefault(False)
        back.setEnabled(bool(changed))
        back.clicked.connect(self._back)
        buttons = QtWidgets.QDialogButtonBox()
        ok = buttons.addButton(tr("OK"), QtWidgets.QDialogButtonBox.ButtonRole.AcceptRole)
        ok.setToolTip(KEY_OK)
        buttons.addButton(tr("Cancel"), QtWidgets.QDialogButtonBox.ButtonRole.RejectRole).setToolTip(KEY_CANCEL)
        ok.setDefault(True)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        bottom = QtWidgets.QHBoxLayout()
        bottom.addWidget(from_file)
        bottom.addWidget(back)
        bottom.addStretch(1)
        bottom.addWidget(buttons)
        about = QtWidgets.QLabel(
            tr("Choose the image shown in the Preview tab.\nNo state file was found. If you reinstall or update the mod, "
               "you need to choose the image again.") if lost else
            tr("Choose the image shown in the Preview tab. You can use an image in the mod or another image file."))
        about.setWordWrap(True)
        lay = QtWidgets.QVBoxLayout(self)
        lay.addWidget(about)
        lay.addWidget(split, 1)
        lay.addLayout(bottom)
        self.resize(1100, 700)
        self._show(now)
        if start is not None:
            self.list.setCurrentItem(start)
        self.list.currentItemChanged.connect(lambda cur, _prev: self._on_item(cur))
        self.list.itemClicked.connect(self._on_item)        # the current one again, after a file was shown
        self.list.itemDoubleClicked.connect(lambda _it: self.accept())
        # the window opens at once and the small images fill in one by one
        self._next = 0
        self._timer = QtCore.QTimer(self)
        self._timer.setInterval(0)
        self._timer.timeout.connect(self._thumb)
        self._timer.start()

    def picked(self):
        """None: nothing changed; "": back to the mod's own image; else the image to use."""
        return self._picked

    def stop(self):
        self._timer.stop()

    def _is_now(self, path):
        """Whether path (NO_PREVIEW: no image) is what the tab shows."""
        if path == core.NO_PREVIEW:
            return not self._now
        return bool(self._now) and core.same_content(path, self._now)

    def _show(self, path):
        path = None if path == core.NO_PREVIEW else path
        # without "No image" when the picture was chosen: the mod has images
        self.image.set_image(path, "" if self._own else None, empty_icon=None if path else empty_image_pixmap())

    def _on_item(self, item):
        if item is None:
            return
        path = self._images[item.data(ROLE_INDEX)][0]
        self._picked = None if self._is_now(path) else path
        self._show(path)

    def _unselect(self):
        self.list.blockSignals(True)
        self.list.setCurrentItem(None)
        self.list.clearSelection()
        self.list.blockSignals(False)
        self.list.viewport().update()

    def _from_file(self):
        path, _filter = QtWidgets.QFileDialog.getOpenFileName(
            self, tr("Choose a file"), "", "%s (%s)" % (tr("Images"), " ".join("*" + e for e in core.IMAGE_EXTS)))
        if not path:
            return
        if not path.lower().endswith(core.IMAGE_EXTS) or load_pixmap(path) is None:
            QtWidgets.QMessageBox.warning(self, "Fluffylike", tr("This file cannot be read as an image."))
            return
        self._picked = path
        self._unselect()
        self._show(path)

    def _back(self):
        self._picked = ""
        self._unselect()
        self._show(self._own)

    def _thumb(self):
        """Fill in the next small image."""
        if self._next >= len(self._images):
            self._timer.stop()
            return
        i, self._next = self._next, self._next + 1
        try:
            dpr = self.devicePixelRatioF()
            if self._images[i][0] == core.NO_PREVIEW:
                own = empty_image_pixmap()
                img = QtGui.QImage() if own is None else own.toImage().scaled(
                    self.THUMB * dpr, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
            else:
                reader = QtGui.QImageReader(self._images[i][0])
                reader.setDecideFormatFromContent(True)
                size = reader.size()
                if size.isValid():
                    reader.setScaledSize(size.scaled(self.THUMB * dpr, Qt.AspectRatioMode.KeepAspectRatio))
                img = reader.read()
            if img.isNull():
                self.list.item(i).setText(tr("No image"))
                return
            icon = QtGui.QIcon()
            for mode in (QtGui.QIcon.Mode.Normal, QtGui.QIcon.Mode.Selected):
                # in the middle of the cell; the selected one with a frame instead of Qt's tint
                pix = QtGui.QPixmap(self.THUMB * dpr)
                pix.fill(Qt.GlobalColor.transparent)
                x, y = (pix.width() - img.width()) // 2, (pix.height() - img.height()) // 2
                p = QtGui.QPainter(pix)
                p.drawImage(x, y, img)
                if mode == QtGui.QIcon.Mode.Selected:
                    w = max(1, int(round(4 * dpr)))
                    p.setPen(QtGui.QPen(QtGui.QColor(GROUP_COLORS[0]), w, Qt.PenStyle.SolidLine,
                                        Qt.PenCapStyle.SquareCap, Qt.PenJoinStyle.MiterJoin))
                    p.drawRect(x + w // 2, y + w // 2, img.width() - w, img.height() - w)
                p.end()
                pix.setDevicePixelRatio(dpr)
                icon.addPixmap(pix, mode)
            self.list.item(i).setIcon(icon)
        except Exception:
            log_exc("small image")


# ---- window size store: the hidden per-plugin storage MO2 provides (persistent). Nothing is left outside MO2 ----
FIRST_SIZE = (1100, 700)    # of the option window
FIRST_PANES = [446, 627]    # the widths Qt gives the list and the image at that size
PANE_LEAST = 200            # the list's least width; the image has its own
DESC_LINES = (3, 6)  # the description takes at least and at most this many lines; more scroll inside
WARN_LINES = 6      # the warnings of the option window take at most this many lines; more scroll inside
GEOMETRY_KEY = "options_dialog_geometry"
_organizer = None
_plugin_name = None


def set_store(organizer, plugin_name):
    """Called once when the plugin starts."""
    global _organizer, _plugin_name
    _organizer, _plugin_name = organizer, plugin_name


ONE_COLOUR_KEY = "one_per_colour"


def load_one_colour():
    """The "one per colour" check box of the options window. On unless the user turned it off."""
    try:
        if _organizer is None:
            return True
        return _organizer.persistent(_plugin_name, ONE_COLOUR_KEY, True) not in (False, "false", 0)
    except Exception:
        log_exc("load_one_colour")
        return True


def save_one_colour(on):
    try:
        if _organizer is not None:
            _organizer.setPersistent(_plugin_name, ONE_COLOUR_KEY, bool(on), True)
    except Exception:
        log_exc("save_one_colour")


PREVIEW_TAB_KEY = "preview_tab_open"


def load_preview_tab():
    """Whether MO2 was closed while the preview tab was open (then it is opened again at start)."""
    try:
        if _organizer is None:
            return False
        return _organizer.persistent(_plugin_name, PREVIEW_TAB_KEY, False) in (True, "true", 1)
    except Exception:
        log_exc("load_preview_tab")
        return False


def save_preview_tab(on):
    try:
        if _organizer is not None:
            _organizer.setPersistent(_plugin_name, PREVIEW_TAB_KEY, bool(on), True)
    except Exception:
        log_exc("save_preview_tab")


def load_geometry():
    try:
        if _organizer is None:
            return None
        text = _organizer.persistent(_plugin_name, GEOMETRY_KEY, "")
        if not isinstance(text, str) or not text:
            return None
        return QtCore.QByteArray.fromBase64(text.encode("ascii"))
    except Exception:
        log_exc("load_geometry")
        return None


def save_geometry(geo):
    try:
        if _organizer is not None:
            _organizer.setPersistent(_plugin_name, GEOMETRY_KEY, bytes(geo.toBase64()).decode("ascii"), True)
    except Exception:
        log_exc("save_geometry")
