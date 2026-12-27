"""
Copyright (c) 2026 綦恒智
Email: bmscriptsbox@163.com
SPDX-License-Identifier: MIT
SPDX-License-Identifier: LicenseRef-Commons-Clause
"""
import webbrowser

from PySide6.QtCore import Qt, Signal, QTimer, QUrl, QSize
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QVBoxLayout, QHBoxLayout, QWidget, QFrame, QLabel, \
    QSizePolicy, QListWidgetItem

from app.data import ProjectGlobal
from app.utils import BM_LOG, BmNotify
from app.utils.badge import is_local_badge, badge_label_style, badge_text
from app.utils.tools import BmTools
from xsideui import XCard, XLabel, XImage, XMenu, XPushButton, XButtonVariant, \
    XDialog, XLineEdit, XListWidget, XMessageBox, XI18N, XSize, IconName, XIcon, \
    XColor, tr, theme_manager


class NewCategoryDialog(XDialog):
    """新建 / 重命名脚本分类对话框"""

    def __init__(self, title=None, default='', parent=None):
        super().__init__(parent)
        self.set_title(XI18N.x_tr(title or 'New Category'))
        self.setMinimumWidth(320)
        body = QWidget()
        self.addWidget(body)
        lay = QVBoxLayout(body)
        lay.setContentsMargins(20, 20, 20, 12)
        lay.setSpacing(10)

        self.name_edit = XLineEdit(placeholder=XI18N.x_tr('Category name:'))
        self.name_edit.setText(default or '')
        self.name_edit.returnPressed.connect(self._on_ok)
        lay.addWidget(self.name_edit)

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        cancel_btn = XPushButton(text=XI18N.x_tr('Cancel'),
                                 variant=XButtonVariant.OUTLINED,
                                 color=XColor.SECONDARY)
        cancel_btn.clicked.connect(self.reject)
        ok_btn = XPushButton(text=XI18N.x_tr('OK'))
        ok_btn.clicked.connect(self._on_ok)
        btn_row.addWidget(cancel_btn)
        btn_row.addWidget(ok_btn)
        lay.addLayout(btn_row)

    def _on_ok(self):
        if self.get_name():
            self.accept()

    def get_name(self) -> str:
        return (self.name_edit.text() or '').strip()[:20]


class CategoryManagerDialog(XDialog):
    """管理自定义分类：重命名、删除（脚本移入未分类）"""

    changed = Signal()

    def __init__(self, categories: dict, parent=None):
        super().__init__(parent)
        self._categories = dict(categories or {})  # {分类名: 占位}
        self.set_title(XI18N.x_tr('Manage Categories'))
        self.setMinimumWidth(360)
        body = QWidget()
        self.addWidget(body)
        lay = QVBoxLayout(body)
        lay.setContentsMargins(20, 20, 20, 12)
        lay.setSpacing(10)

        self.list_widget = XListWidget(
            show_border=True, empty_text=XI18N.x_tr('No categories'))
        self.list_widget.currentItemChanged.connect(self._on_selection_changed)
        lay.addWidget(self.list_widget)

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        self.new_btn = XPushButton(text=XI18N.x_tr('New Category'),
                                   icon=IconName.FOLDER_ADD, size=XSize.SMALL)
        self.new_btn.clicked.connect(self._on_new)
        self.rename_btn = XPushButton(text=XI18N.x_tr('Rename'),
                                      size=XSize.SMALL,
                                      variant=XButtonVariant.OUTLINED)
        self.rename_btn.clicked.connect(self._on_rename)
        self.delete_btn = XPushButton(text=XI18N.x_tr('Delete'),
                                      size=XSize.SMALL,
                                      variant=XButtonVariant.OUTLINED,
                                      color=XColor.DANGER)
        self.delete_btn.clicked.connect(self._on_delete)
        btn_row.addWidget(self.new_btn)
        btn_row.addWidget(self.rename_btn)
        btn_row.addWidget(self.delete_btn)
        lay.addLayout(btn_row)
        self._reload()

    def _reload(self, select_name=None):
        self.list_widget.clear()
        for name in sorted(self._categories):
            item = QListWidgetItem(name)
            item.setData(Qt.UserRole, name)
            self.list_widget.addItem(item)
        if self._categories:
            idx = next((i for i in range(self.list_widget.count())
                        if self.list_widget.item(i).data(Qt.UserRole) == select_name), 0)
            self.list_widget.setCurrentRow(idx)
        self._on_selection_changed()

    def _on_selection_changed(self, *args):
        enabled = self.list_widget.currentItem() is not None
        self.rename_btn.setEnabled(enabled)
        self.delete_btn.setEnabled(enabled)

    def _selected_category(self):
        item = self.list_widget.currentItem()
        return item.data(Qt.UserRole) if item else None

    def _on_new(self):
        dlg = NewCategoryDialog(XI18N.x_tr('New Category'), '', self)
        if dlg.exec() != XDialog.Accepted:
            return
        name = dlg.get_name()
        if not name:
            return
        if name in self._categories:
            XMessageBox.information(
                self, XI18N.x_tr('New Category'),
                XI18N.x_tr('Category "%1" already exists').replace('%1', name))
            return
        from app.data import ScriptDatabase
        if not ScriptDatabase.add_category(name):
            return
        self._categories[name] = 0
        self._reload(name)
        self.changed.emit()

    def _on_rename(self):
        old = self._selected_category()
        if not old:
            return
        dlg = NewCategoryDialog(XI18N.x_tr('Rename Category'), old, self)
        if dlg.exec() != XDialog.Accepted:
            return
        new = dlg.get_name()
        if not new or new == old:
            return
        if new in self._categories:
            XMessageBox.information(
                self, XI18N.x_tr('Rename Category'),
                XI18N.x_tr('Category "%1" already exists').replace('%1', new))
            return
        from app.data import ScriptDatabase
        ScriptDatabase.update_category(old, new)
        self._categories[new] = self._categories.pop(old)
        self._reload(new)
        self.changed.emit()

    def _on_delete(self):
        old = self._selected_category()
        if not old:
            return
        text = XI18N.x_tr(
            'Delete category "%1"? Scripts in it will be moved to Uncategorized.'
        ).replace('%1', old)
        if not XMessageBox.ask(self, XI18N.x_tr('Delete Category'), text):
            return
        from app.data import ScriptDatabase
        ScriptDatabase.update_category(old, '')
        self._categories.pop(old)
        self._reload()
        self.changed.emit()


class CardTitleLabel(XLabel):
    def resizeEvent(self, event):
        QLabel.resizeEvent(self, event)
        if (self._elide_mode
                and event.oldSize().width() != event.size().width()):
            QTimer.singleShot(0, self.update_elided_text)


class _SelectionIndicator(QLabel):
    """批量编辑勾选框：未选空框、选中主色底白色勾（鼠标穿透给卡片）"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(18, 18)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self._checked = False

    def set_checked(self, checked: bool):
        self._checked = bool(checked)
        self.update()

    def paintEvent(self, event):
        from PySide6.QtCore import QRectF
        from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen

        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        rect = QRectF(1.5, 1.5, 15, 15)
        if self._checked:
            painter.setBrush(QColor(theme_manager.color('primary')))
            painter.setPen(Qt.NoPen)
            painter.drawRoundedRect(rect, 4, 4)
            pen = QPen(QColor('#ffffff'), 2.0, Qt.SolidLine,
                       Qt.RoundCap, Qt.RoundJoin)
            painter.setPen(pen)
            path = QPainterPath()
            path.moveTo(5.2, 9.2)
            path.lineTo(7.8, 11.8)
            path.lineTo(12.8, 6.2)
            painter.drawPath(path)
        else:
            painter.setBrush(Qt.NoBrush)
            painter.setPen(
                QPen(QColor(theme_manager.color('border.default')), 1.4))
            painter.drawRoundedRect(rect, 4, 4)


class ScriptCard(XCard):
    """
    脚本卡片
    """

    MIN_CARD_W = 140

    uninstalled = Signal(str)
    started = Signal(str)
    updated = Signal(dict)
    selection_changed = Signal(str, bool)

    def __init__(self, script_info):
        super().__init__()
        self.set_clickable(True)
        self.script_info = script_info
        self._icon_source = None
        self._pin_label = None
        self._badge_label = None
        self._check_label = None
        self._selected = False
        self._selection_mode = False
        self._setup_ui()
        self._setup_badges()
        theme_manager.theme_changed.connect(self._refresh_badges)

    def _card_border_color(self, hovered=None):
        if self._selected:
            return theme_manager.color('primary')
        return super()._card_border_color(hovered)

    def set_selection_mode(self, enabled: bool):
        """进入/退出批量编辑：显示或隐藏未勾选的空框提示"""
        self._selection_mode = bool(enabled)
        if self._selection_mode:
            if self._check_label is None:
                self._check_label = _SelectionIndicator(self)
            self._check_label.set_checked(self._selected)
            self._check_label.show()
        elif self._check_label is not None:
            self._check_label.hide()
        self._position_badges()

    def set_selected(self, selected: bool):
        """切换批量编辑勾选态（不影响单击运行等原有行为）"""
        selected = bool(selected)
        if self._selected == selected:
            return
        self._selected = selected
        if self._check_label is not None:
            self._check_label.set_checked(selected)
        self._position_badges()
        if hasattr(self, '_border_overlay'):
            self._border_overlay.update()
        self.selection_changed.emit(self.script_info.id, selected)

    def update_data(self, script_info):
        """就地更新卡片数据（复用卡片实例，避免整表重建导致图标重载）"""
        old = self.script_info
        if (old.id, old.name, old.icon, old.badge, old.pin, old.version) == \
                (script_info.id, script_info.name, script_info.icon,
                 script_info.badge, script_info.pin, script_info.version):
            return
        name_changed = old.name != script_info.name
        self.script_info = script_info

        icon = script_info.icon or BmTools.get_language_icon_path(script_info.language)
        if icon != self._icon_source:
            self._icon_source = icon
            self.img.set_source(icon)

        if name_changed:
            self.title_label.setText(script_info.name)

        self._refresh_badges()

    @staticmethod
    def preferred_height(dpi_y: float) -> int:
        """按 DPI 计算卡片建议高度，供流式布局与窗口尺寸共用"""
        return max(60, int(80 * (dpi_y / 96.0)))

    def sizeHint(self):
        return QSize(self.MIN_CARD_W, ScriptCard.preferred_height(self.logicalDpiY()))

    def minimumSizeHint(self):
        # 最小宽度与建议宽度一致，长文本不得撑开流式布局
        return self.sizeHint()

    def _setup_ui(self):
        """初始化 UI 组件"""
        context_widget = QFrame()
        self.content_layout = QVBoxLayout(context_widget)
        self.content_layout.setContentsMargins(0, 0, 0, 0)
        self.content_layout.setSpacing(11)
        self.content_layout.addStretch()
        self._layout.addWidget(context_widget)
        self._add_icon()
        self._add_central()
        self.content_layout.addStretch()  # 前后各一个 stretch → icon/标题垂直居中

        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(self._add_menu)

    def _add_icon(self):
        """添加脚本图标"""
        icon = self.script_info.icon
        if not icon:
            icon = BmTools.get_language_icon_path(self.script_info.language)
        self._icon_source = icon
        self.img = XImage(source=icon, fit=XImage.FitMode.COVER, lazy=True, min_size=28)

        self.img.setContextMenuPolicy(Qt.NoContextMenu)  # 禁用右键菜单
        self.img.setAttribute(Qt.WA_TransparentForMouseEvents, True)  # 禁用鼠标事件
        self.img.setFixedSize(28, 28)
        self.content_layout.addWidget(self.img, alignment=Qt.AlignCenter)

    def _add_central(self):
        """添加中央布局"""
        # 不能给 addWidget 传 alignment：那会让标签按 sizeHint 摆放（构造时被省略成 ...，sizeHint 塌缩）
        # 改为标签填满卡片宽（Ignored），文本在标签内部居中
        self.title_label = CardTitleLabel(
            self.script_info.name, elide_mode=True, alignment=Qt.AlignCenter)
        self.title_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.content_layout.addWidget(self.title_label)
        self.title_label.setContextMenuPolicy(Qt.NoContextMenu)  # 禁用右键菜单
        self.title_label.setAttribute(Qt.WA_TransparentForMouseEvents, True)  # 禁用鼠标事件


    def _setup_badges(self):
        """创建徽章子控件（随卡片裁剪，无浮动问题）"""
        # 清除旧徽章，支持就地重建
        if self._pin_label:
            self._pin_label.deleteLater()
            self._pin_label = None
        if self._badge_label:
            self._badge_label.deleteLater()
            self._badge_label = None

        # 置顶图标
        if self.script_info.pin:
            pixmap = XIcon.get(name=IconName.PIN_FILL, color=XColor.TERTIARY, size=14).pixmap()
            self._pin_label = QLabel(self)
            self._pin_label.setPixmap(pixmap)
            self._pin_label.setFixedSize(14, 14)
            self._pin_label.setAttribute(Qt.WA_TransparentForMouseEvents, True)
            self._pin_label.show()  # 手动定位子控件：在已可见卡片上动态创建须显式 show

        # 文本徽章
        label_text = badge_text(self.script_info.badge)
        if label_text:
            self._badge_label = QLabel(label_text, self)
            self._badge_label.setStyleSheet(badge_label_style(self.script_info.badge))
            self._badge_label.adjustSize()
            self._badge_label.setAttribute(Qt.WA_TransparentForMouseEvents, True)
            self._badge_label.show()  # 同上：动态创建须显式 show

        self._position_badges()

    def _refresh_badges(self, *args):
        """数据更新或主题切换后刷新角标/徽章"""
        self._setup_badges()

    def _position_badges(self):
        show_check = (self._selection_mode and self._check_label is not None
                      and self._check_label.isVisible())
        if show_check:
            self._check_label.move(6, 6)
            self._check_label.update()
        if self._pin_label:
            self._pin_label.move(28 if show_check else 10, 8)
        if self._badge_label:
            self._badge_label.move(self.width() - self._badge_label.width() - 6, 6)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._position_badges()

    def _add_menu(self, pos):
        """
        添加右键菜单
        :return:
        """
        menu = XMenu(self)
        menu.add_action(icon=XIcon(IconName.PLAY, color=XColor.SUCCESS).icon(), text=tr('Run'),
                        triggered=self._start_script)
        menu.add_action(icon=XIcon(IconName.DELETE, color=XColor.DANGER).icon(), text=tr('Uninstall'),
                        triggered=self.uninstall_script)
        if self.script_info.pin:
            menu.add_action(text=tr('Unpin'),triggered=self._pinned_top)
        else:
            menu.add_action(icon=XIcon(IconName.PIN_FILL).icon(), text=tr('Pin'), triggered=self._pinned_top)
        cat_menu = menu.add_submenu(XI18N.x_tr('Category'))
        cat_menu.add_action(text=XI18N.x_tr('Uncategorized'),
                            triggered=lambda _checked=False: self._set_category(''))
        for name in self._existing_categories():
            cat_menu.add_action(
                text=name,
                triggered=lambda _checked=False, n=name: self._set_category(n))
        cat_menu.add_action(icon=XIcon(IconName.FOLDER_ADD).icon(),
                            text=XI18N.x_tr('New Category'),
                            triggered=self._new_category)
        menu.add_action(text=tr('Details'), icon=XIcon(IconName.INFO).icon(), triggered=self._show_info)
        if not is_local_badge(self.script_info.badge):
            menu.add_action(text=tr('Star'), icon=XIcon(IconName.STAR).icon(), triggered=self._show_info)
            menu.add_action(text=tr('Report'), icon=XIcon(IconName.REPORT).icon(), triggered=self._show_info)
        menu.add_action(text=tr('Open Location'), icon=XIcon(IconName.FOLDER).icon(), triggered=self._show_folder)
        menu.exec(self.mapToGlobal(pos))

    def _show_folder(self):
        """显示脚本目录"""
        path = BmTools.get_base_scripts_path() / self.script_info.id
        if path.exists():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.absolute())))

    def _show_info(self):
        """
        显示脚本详情,访问url
        :return:
        """
        script_id = self.script_info.id
        webbrowser.open_new_tab(ProjectGlobal.API_GATEWAY + '/detail/' + script_id)

    def _pinned_top(self):
        """
        设置脚本置顶 / 取消置顶
        :return:
        """
        try:
            new_pin = not self.script_info.pin
            from app.data import ScriptDatabase
            self.db = ScriptDatabase()
            self.db.update_status(self.script_info.id, 'pin', new_pin)
            # 不再就地改 self.script_info：否则复用分支的 update_data 会误判为“无变化”而跳过角标刷新
            self.updated.emit({'state': True})
        except Exception as e:
            BM_LOG.error(f"设置脚本置顶失败: {e}")

    @staticmethod
    def _existing_categories():
        """读取所有自定义分类（含暂为空的分类）"""
        try:
            from app.data import ScriptDatabase
            return ScriptDatabase.get_categories()
        except Exception as exc:
            BM_LOG.warning(f"读取脚本分类失败: {exc}")
            return []

    def _new_category(self):
        dialog = NewCategoryDialog(parent=self.window())
        if dialog.exec() == XDialog.Accepted:
            name = dialog.get_name()
            if name:
                self._set_category(name)

    def _set_category(self, category: str):
        if not isinstance(category, str):
            category = ''
        try:
            from app.data import ScriptDatabase
            ScriptDatabase().update_status(self.script_info.id, 'category', category)
            self.updated.emit({'state': True})
        except Exception as exc:
            BM_LOG.error(f"设置脚本分类失败: {exc}")



    def uninstall_script(self) -> None:
        """卸载脚本(转发信号)"""
        BmNotify().show_info_notify(tr('Uninstalling...'), in_window=True)
        self.uninstalled.emit(self.script_info.id)


    def _start_script(self):
        """点击卡片启动脚本(转发信号)"""
        self.started.emit(self.script_info.id)

