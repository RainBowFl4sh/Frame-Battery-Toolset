"""About tab: author avatar & links, update checker/installer, donation link, and changelog."""

from __future__ import annotations

import threading
import time
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QRectF, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QFont, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import (
    QComboBox,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from .. import __app_name__, __author__, __donate_url__, __github_user__, __repo__, __version__, config
from ..updater import (
    ReleaseInfo,
    avatar_cache_path,
    check_latest,
    compare_versions,
    fetch_avatar,
    install_release,
    is_check_due,
    load_changelog_text,
    platform_label,
)
from .widgets import ACCENT, BAD, GOOD, MUTED, TEXT, ToggleSwitch

REPO_URL = f"https://github.com/{__repo__}"
AUTHOR_URL = f"https://github.com/{__github_user__}"

FREQ_ITEMS = [
    ("every_start", "at every start"),
    ("daily", "once a day"),
    ("weekly", "once a week"),
    ("monthly", "once a month"),
]

# Interactive avatar hotspots (same Easter egg as RainBowFl4sh's other repos)
_AVATAR_SPOTS = [
    (0.22, 0.075, 0.74, 0.36, "pat", 0.48, 0.30, 12.0),
    (0.30, 0.44, 0.66, 0.75, "boop!", 0.485, 0.64, 18.0),
]
_FX_DURATION_S = 1.1


def _link_label(text: str, url: str, align_right: bool = False) -> QLabel:
    lbl = QLabel(f'<a href="{url}" style="color:{ACCENT}; text-decoration:none;">{text}</a>')
    lbl.setOpenExternalLinks(True)
    lbl.setTextInteractionFlags(Qt.TextBrowserInteraction)
    lbl.setCursor(Qt.PointingHandCursor)
    if align_right:
        lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
    return lbl


class AvatarWidget(QWidget):
    """Rounded GitHub profile picture with subtle click animation."""

    def __init__(self, size: int = 84, parent=None):
        super().__init__(parent)
        self._size = size
        self.setFixedSize(size, size)
        self._pixmap: QPixmap | None = None
        self._fx_text = ""
        self._fx_anchor = (0.5, 0.5)
        self._fx_rise = 12.0
        self._fx_start = 0.0
        self._fx_timer = QTimer(self)
        self._fx_timer.setInterval(30)
        self._fx_timer.timeout.connect(self._tick_fx)
        self.load_from_path(avatar_cache_path())

    def load_from_path(self, path: Path | None) -> bool:
        if path and path.is_file():
            pm = QPixmap(str(path))
            if not pm.isNull():
                self._pixmap = pm
                self.update()
                return True
        return False

    def mousePressEvent(self, event):  # noqa: N802
        if event.button() == Qt.LeftButton and self._size > 0:
            nx = event.position().x() / self._size
            ny = event.position().y() / self._size
            for x0, y0, x1, y1, text, ax, ay, rise in _AVATAR_SPOTS:
                if x0 <= nx <= x1 and y0 <= ny <= y1:
                    self._fx_text = text
                    self._fx_anchor = (ax, ay)
                    self._fx_rise = rise
                    self._fx_start = time.monotonic()
                    self._fx_timer.start()
                    self.update()
                    return
        super().mousePressEvent(event)

    def _tick_fx(self) -> None:
        if time.monotonic() - self._fx_start >= _FX_DURATION_S:
            self._fx_text = ""
            self._fx_timer.stop()
        self.update()

    def paintEvent(self, _):  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        rect = QRectF(0, 0, self.width(), self.height())
        path = QPainterPath()
        path.addRoundedRect(rect, 14, 14)
        p.setClipPath(path)

        if self._pixmap is not None:
            scaled = self._pixmap.scaled(self.size(), Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
            x = (self.width() - scaled.width()) // 2
            y = (self.height() - scaled.height()) // 2
            p.drawPixmap(x, y, scaled)
        else:
            p.fillRect(rect, QColor("#2a3746"))
            p.setPen(QColor(TEXT))
            f = QFont(p.font())
            f.setBold(True)
            f.setPointSize(20)
            p.setFont(f)
            p.drawText(rect, Qt.AlignCenter, "RF")

        if self._fx_text:
            prog = min(1.0, (time.monotonic() - self._fx_start) / _FX_DURATION_S)
            alpha = int(255 * max(0.0, 1.0 - prog))
            ax = self._fx_anchor[0] * self.width()
            ay = self._fx_anchor[1] * self.height() - self._fx_rise * prog
            f = QFont(p.font())
            f.setBold(True)
            f.setPointSize(11)
            p.setFont(f)
            tx = QRectF(ax - 32, ay - 12, 64, 24)
            p.setPen(QColor(0, 0, 0, int(alpha * 0.75)))
            p.drawText(tx.translated(1, 1), Qt.AlignCenter, self._fx_text)
            p.setPen(QColor(255, 255, 255, alpha))
            p.drawText(tx, Qt.AlignCenter, self._fx_text)


class AboutTab(QWidget):
    _avatarReady = Signal(str)
    _checkFinished = Signal(object, object, bool)  # (ReleaseInfo | None, error | None, auto)
    _installFinished = Signal(bool, str, object)  # (ok, message, Path | None)

    def __init__(self, settings: config.Settings | None = None, auto_start: bool = True, parent=None):
        super().__init__(parent)
        self.settings = settings if settings is not None else config.load()
        self._release: ReleaseInfo | None = None
        self._downloaded_path: Path | None = None
        self._busy = False
        self._checked_this_session = False

        inner = QWidget()
        lay = QVBoxLayout(inner)
        lay.setContentsMargins(24, 12, 24, 24)
        lay.setSpacing(10)

        # --- Header card (avatar, title, author, donation, links) ---------
        header_box = QGroupBox("About")
        hl = QVBoxLayout(header_box)
        hl.setSpacing(14)

        top = QHBoxLayout()
        top.setSpacing(18)
        self.avatar = AvatarWidget(84)
        top.addWidget(self.avatar, 0, Qt.AlignTop)

        info = QVBoxLayout()
        info.setSpacing(4)
        self.lbl_title = QLabel(__app_name__)
        self.lbl_title.setStyleSheet("font-size: 22px; font-weight: 700;")
        self.lbl_version = QLabel(f"Version {__version__} – {platform_label()}")
        self.lbl_version.setStyleSheet(f"color: {MUTED}; font-size: 16px;")

        author_row = QHBoxLayout()
        author_row.setContentsMargins(0, 4, 0, 0)
        self.lnk_author = _link_label(f"by {__author__} ({__github_user__} on GitHub)", AUTHOR_URL)
        self.lnk_donate = _link_label("Support this tool", __donate_url__, align_right=True)
        author_row.addWidget(self.lnk_author)
        author_row.addStretch()
        author_row.addWidget(self.lnk_donate)

        info.addWidget(self.lbl_title)
        info.addWidget(self.lbl_version)
        info.addLayout(author_row)
        top.addLayout(info, 1)
        hl.addLayout(top)

        links_row = QHBoxLayout()
        links_row.setContentsMargins(0, 4, 0, 0)
        self.lnk_github = _link_label("GitHub page", REPO_URL)
        self.lnk_releases = _link_label("All releases", f"{REPO_URL}/releases")
        self.lnk_issues = _link_label("Report a problem", f"{REPO_URL}/issues")
        links_row.addWidget(self.lnk_github)
        links_row.addStretch()
        links_row.addWidget(self.lnk_releases)
        links_row.addStretch()
        links_row.addWidget(self.lnk_issues)
        hl.addLayout(links_row)
        lay.addWidget(header_box)

        # --- Updates card -------------------------------------------------
        upd_box = QGroupBox("Updates")
        ul = QVBoxLayout(upd_box)
        ul.setSpacing(12)

        row_check = QHBoxLayout()
        row_check.setSpacing(12)
        self.sw_update_check = ToggleSwitch(self.settings.update_check)
        row_check.addWidget(self.sw_update_check)
        row_check.addWidget(QLabel("Check for updates:"))
        self.cmb_freq = QComboBox()
        for key, label in FREQ_ITEMS:
            self.cmb_freq.addItem(label, key)
        idx = self.cmb_freq.findData(self.settings.update_frequency)
        self.cmb_freq.setCurrentIndex(idx if idx >= 0 else 3)
        self.cmb_freq.setMinimumWidth(190)
        row_check.addWidget(self.cmb_freq)
        row_check.addStretch()
        self.btn_check = QPushButton("Check now")
        row_check.addWidget(self.btn_check)
        ul.addLayout(row_check)

        row_auto = QHBoxLayout()
        row_auto.setSpacing(12)
        self.sw_update_auto = ToggleSwitch(self.settings.update_auto)
        row_auto.addWidget(self.sw_update_auto)
        row_auto.addWidget(QLabel("Install updates automatically"))
        row_auto.addStretch()
        ul.addLayout(row_auto)

        row_status = QHBoxLayout()
        row_status.setSpacing(12)
        self.lbl_status = QLabel(self._initial_status_text())
        self.lbl_status.setWordWrap(True)
        self.lbl_status.setStyleSheet(f"color: {MUTED}; font-size: 15px;")
        row_status.addWidget(self.lbl_status, 1)

        actions = QVBoxLayout()
        actions.setSpacing(4)
        self.btn_install = QPushButton("Install")
        self.btn_install.setVisible(False)
        self.lnk_notes = _link_label("What's new?", f"{REPO_URL}/releases/latest", align_right=True)
        self.lnk_notes.setVisible(False)
        self.lnk_file = QLabel(f'<a href="file" style="color:{ACCENT}; text-decoration:none;">Show file</a>')
        self.lnk_file.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.lnk_file.setCursor(Qt.PointingHandCursor)
        self.lnk_file.setVisible(False)
        self.lnk_file.linkActivated.connect(self._open_downloaded_folder)
        actions.addWidget(self.btn_install)
        actions.addWidget(self.lnk_notes)
        actions.addWidget(self.lnk_file)
        row_status.addLayout(actions)
        ul.addLayout(row_status)
        lay.addWidget(upd_box)

        # --- Changelog card -----------------------------------------------
        chg_box = QGroupBox("Changelog")
        cl = QVBoxLayout(chg_box)
        self.txt_changelog = QPlainTextEdit()
        self.txt_changelog.setReadOnly(True)
        self.txt_changelog.setMinimumHeight(240)
        self.txt_changelog.setPlainText(load_changelog_text(__version__))
        cl.addWidget(self.txt_changelog)
        lay.addWidget(chg_box, 1)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(inner)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(scroll)

        # Signals
        self.sw_update_check.toggled.connect(self._save_update_settings)
        self.sw_update_auto.toggled.connect(self._save_update_settings)
        self.cmb_freq.currentIndexChanged.connect(self._save_update_settings)
        self.btn_check.clicked.connect(lambda: self.check_for_updates(auto=False))
        self.btn_install.clicked.connect(self.install_available_update)
        self._avatarReady.connect(lambda p: self.avatar.load_from_path(Path(p)))
        self._checkFinished.connect(self._on_check_finished)
        self._installFinished.connect(self._on_install_finished)
        self._sync_update_controls()

        if auto_start:
            self.start_background_tasks()

    def _initial_status_text(self) -> str:
        if self.settings.update_last_check > 0:
            ts = datetime.fromtimestamp(self.settings.update_last_check).strftime("%Y-%m-%d %H:%M")
            return f"You have the latest version (last check: {ts})."
        return "Not checked yet."

    def _sync_update_controls(self) -> None:
        enabled = self.sw_update_check.isChecked()
        self.cmb_freq.setEnabled(enabled)
        self.sw_update_auto.setEnabled(enabled)

    def _save_update_settings(self, *_) -> None:
        self.settings.update_check = self.sw_update_check.isChecked()
        self.settings.update_frequency = str(self.cmb_freq.currentData() or "monthly")
        self.settings.update_auto = self.sw_update_auto.isChecked()
        config.save(self.settings)
        self._sync_update_controls()

    def start_background_tasks(self) -> None:
        """Fetch GitHub avatar in background and run scheduled update check if due."""
        def _load_avatar():
            p = fetch_avatar()
            if p is not None:
                self._avatarReady.emit(str(p))

        threading.Thread(target=_load_avatar, daemon=True).start()
        if is_check_due(self.settings, self._checked_this_session):
            self._checked_this_session = True
            self.check_for_updates(auto=True)

    def check_for_updates(self, auto: bool = False) -> None:
        if self._busy:
            return
        self._busy = True
        self.btn_check.setEnabled(False)
        self.btn_install.setVisible(False)
        self.lnk_notes.setVisible(False)
        self.lnk_file.setVisible(False)
        self.lbl_status.setStyleSheet(f"color: {MUTED}; font-size: 15px;")
        self.lbl_status.setText("Checking for updates…")

        def _worker():
            rel, err = check_latest()
            self._checkFinished.emit(rel, err, auto)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_check_finished(self, rel: ReleaseInfo | None, err: str | None, auto: bool) -> None:
        self._busy = False
        self.btn_check.setEnabled(True)
        if err:
            self.lbl_status.setStyleSheet(f"color: {BAD}; font-size: 15px;")
            self.lbl_status.setText(f"Update check failed: {err}")
            return
        assert rel is not None
        now = time.time()
        self.settings.update_last_check = now
        config.save(self.settings)
        self._release = rel

        if compare_versions(rel.version, __version__) > 0:
            self.lbl_status.setStyleSheet(f"color: {GOOD}; font-size: 15px;")
            self.lbl_status.setText(f"Version {rel.version} is available.")
            self.btn_install.setText(f"Install {rel.version}")
            self.btn_install.setVisible(True)
            self.lnk_notes.setText(
                f'<a href="{rel.html_url}" style="color:{ACCENT}; text-decoration:none;">What\'s new?</a>'
            )
            self.lnk_notes.setVisible(True)
            if auto and self.settings.update_auto:
                self.install_available_update()
        else:
            ts = datetime.fromtimestamp(now).strftime("%Y-%m-%d %H:%M")
            self.lbl_status.setStyleSheet(f"color: {MUTED}; font-size: 15px;")
            self.lbl_status.setText(f"You have the latest version (last check: {ts}).")

    def install_available_update(self) -> None:
        if self._busy or self._release is None:
            return
        rel = self._release
        self._busy = True
        self.btn_check.setEnabled(False)
        self.btn_install.setEnabled(False)
        self.lbl_status.setStyleSheet(f"color: {MUTED}; font-size: 15px;")
        self.lbl_status.setText(f"Downloading version {rel.version}…")

        def _worker():
            ok, msg, path = install_release(rel)
            self._installFinished.emit(ok, msg, path)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_install_finished(self, ok: bool, msg: str, path: Path | None) -> None:
        self._busy = False
        self.btn_check.setEnabled(True)
        self.btn_install.setEnabled(True)
        self._downloaded_path = path
        if ok:
            self.lbl_status.setStyleSheet(f"color: {GOOD}; font-size: 15px;")
            self.lbl_status.setText(msg)
            self.btn_install.setVisible(False)
        else:
            self.lbl_status.setStyleSheet(f"color: {BAD}; font-size: 15px;")
            self.lbl_status.setText(f"Update failed: {msg}")
            if path and path.exists():
                self.lnk_file.setVisible(True)

    def _open_downloaded_folder(self) -> None:
        if self._downloaded_path:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self._downloaded_path.parent)))
