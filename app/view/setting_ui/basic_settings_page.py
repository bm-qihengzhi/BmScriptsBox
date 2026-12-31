"""
Copyright (c) 2026 綦恒智
Email: bmscriptsbox@163.com
SPDX-License-Identifier: MIT
SPDX-License-Identifier: LicenseRef-Commons-Clause

基础设置页：启动、唤醒、主题、语言、代理、日志与资源清理。
"""
from functools import partial

from PySide6.QtCore import QTimer, Signal
from PySide6.QtWidgets import QFileDialog, QFrame, QVBoxLayout, QHBoxLayout, QWidget
from click import style

from xsideui import (IconName, XButtonVariant, XCheckBox, XColor, XComboBox, XGroupCard,
                     XLabel, XLineEdit, XLoadingMask, XMessageBox, XPopover, XPushButton,
                     XScrollArea, XSize, XSpinBox, XSwitch, XTabWidget, tr, XI18N, theme_manager)

from app.data import ProjectGlobal
from app.utils import BM_LOG, BmNotify, BmTools
from app.utils.thread_utils import stop_qthread

from .setting_pr import CleanResourceThread, ScanResourceThread


class BasicSettingsPage(QWidget):
    language_changed = Signal()

    def __init__(self, presenter, parent=None, has_script_update=True):
        super().__init__(parent)
        self.presenter = presenter
        self._has_script_update = has_script_update
        self._loading = None
        self._scan_thread = None
        self._clean_thread = None
        self._restore_work = None
        self._restore_loading = None
        self._migration_dialog = None
        self._wake_hotkey = ''
        self._setup_ui()
        self._connect_signals()

    def _make_help_button(self, content: str) -> XPushButton:
        btn = XPushButton(icon=IconName.HELP, variant=XButtonVariant.TEXT,
                          color=XColor.SECONDARY, size=XSize.MINI)
        try:
            XPopover.show_popover(
                btn, content, placement=XPopover.Placement.TOP,
                trigger=XPopover.Trigger.HOVER)
        except Exception as exc:
            BM_LOG.warning(f"创建帮助气泡失败: {exc}")
        return btn

    def _make_label_with_help(self, label_text: str, help_text: str):
        row = QWidget()
        lay = QHBoxLayout(row)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        lay.addWidget(XLabel(label_text), 0)
        help_btn = self._make_help_button(help_text)
        lay.addWidget(help_btn, 0)
        lay.addStretch(1)
        return row, help_btn

    @staticmethod
    def _make_scroll_tab():
        page = QWidget()
        page_layout = QVBoxLayout(page)
        page_layout.setContentsMargins(0, 11, 0, 0)
        page_layout.setSpacing(0)
        setting_area = XScrollArea()
        setting_area.setWidgetResizable(True)
        setting_area.set_scrollbar_visible(False, False)
        frame = QFrame()
        setting_area.setWidget(frame)
        frame_layout = QVBoxLayout(frame)
        frame_layout.setContentsMargins(0, 0, 0, 0)
        frame_layout.setSpacing(10)
        page_layout.addWidget(setting_area, 1)
        return page, frame_layout

    def _setup_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(11, 11, 11, 11)
        layout.setSpacing(20)

        self.settings_tabs = XTabWidget()
        basic_tab, basic_layout = self._make_scroll_tab()
        data_tab, data_layout = self._make_scroll_tab()
        self.settings_tabs.addTab(basic_tab, tr('Basic Config'))
        self.settings_tabs.addTab(data_tab, tr('Data Management'))
        self._data_layout = data_layout
        layout.addWidget(self.settings_tabs, 0)

        frame_layout = basic_layout
        self.basic_setting_card = XGroupCard(title=tr('Launch on Startup'))
        frame_layout.addWidget(self.basic_setting_card)
        self.auto_start_switch = XSwitch(size=XSize.SMALL, text_on='',
                                         text_off='')
        self.auto_start_switch.setObjectName('follow_start')
        self.basic_setting_card.addWidget(
            self.auto_start_switch, target=XGroupCard.CardPosition.HEADER, stretch=0)



        theme_group = self.basic_setting_card.add_group()
        self.basic_setting_card.addWidget(
            XLabel(tr('Theme Settings')), group_index=theme_group.index,
            stretch=1)
        self.theme_combo = XComboBox(size=XSize.SMALL)
        self.theme_combo.addItems(['light', 'dark'])
        self.theme_combo.setMinimumWidth(100)
        self.basic_setting_card.addWidget(
            self.theme_combo, group_index=theme_group.index, stretch=0)

        language_group = self.basic_setting_card.add_group()
        self.basic_setting_card.addWidget(
            XLabel(tr('Language Settings')), group_index=language_group.index,
            stretch=1)
        self.language_combo = XComboBox(size=XSize.SMALL)
        self.language_combo.addItems(['Chinese', 'English'])
        self.language_combo.setMinimumWidth(100)
        self.basic_setting_card.addWidget(
            self.language_combo, group_index=language_group.index, stretch=0)

        mouse_group = self.basic_setting_card.add_group()
        self.basic_setting_card.addWidget(
            XLabel(tr('Middle-Click Wake-up')), group_index=mouse_group.index,
            stretch=1)
        self.middle_click_switch = XSwitch(size=XSize.SMALL, text_on='',
                                           text_off='')
        self.middle_click_switch.setObjectName('mouse_middle')
        self.basic_setting_card.addWidget(
            self.middle_click_switch, group_index=mouse_group.index, stretch=0)

        start_tray_group = self.basic_setting_card.add_group()
        self.basic_setting_card.addWidget(
            XLabel(tr('Start Minimized to Tray')), group_index=start_tray_group.index,
            stretch=1)
        self.start_tray_switch = XSwitch(size=XSize.SMALL, text_on='',
                                         text_off='')
        self.start_tray_switch.setObjectName('start_to_tray')
        self.basic_setting_card.addWidget(
            self.start_tray_switch, group_index=start_tray_group.index,
            stretch=0)

        default_panel_group = self.basic_setting_card.add_group()
        default_panel_label_row, _ = self._make_label_with_help(
            tr('Default Panel on Startup'),
            tr('Applies on startup and when waking the panel via hotkey, '
               'double-click or tray click. "Start Minimized to Tray" takes priority on startup.'))
        self.basic_setting_card.addWidget(
            default_panel_label_row, group_index=default_panel_group.index,
            stretch=1)
        self.default_panel_combo = XComboBox(size=XSize.SMALL)
        self.default_panel_combo.addItems([tr('Search Panel'), tr('Config Panel')])
        self.default_panel_combo.setMinimumWidth(100)
        self.basic_setting_card.addWidget(
            self.default_panel_combo, group_index=default_panel_group.index,
            stretch=0)

        hotkey_group = self.basic_setting_card.add_group()
        self.basic_setting_card.addWidget(
            XLabel(tr('Hotkey Wake-up (Double-Press)')),
            group_index=hotkey_group.index, stretch=1)
        self.hotkey_combo = XComboBox(size=XSize.SMALL)
        self.hotkey_combo.addItems(['ctrl', 'alt', 'shift', 'f11', 'f12'])
        self.hotkey_combo.setMinimumWidth(100)
        self.basic_setting_card.addWidget(
            self.hotkey_combo, group_index=hotkey_group.index, stretch=0)

        wake_group = self.basic_setting_card.add_group()
        self.basic_setting_card.addWidget(
            XLabel(tr('Hotkey Wake-up (Combination)')),
            group_index=wake_group.index, stretch=1)
        self.wake_hotkey_label = XLabel(tr('Not set'))
        self.wake_record_btn = XPushButton(
            text=tr('Record'), size=XSize.SMALL, color=XColor.PRIMARY,
            variant=XButtonVariant.FILLED, icon=IconName.KEYBOARD)
        self.wake_clear_btn = XPushButton(
            text=tr('Clear'), size=XSize.SMALL, color=XColor.DANGER,
            variant=XButtonVariant.FILLED, icon=IconName.CLEAR)
        wake_controls = QWidget()
        wake_lay = QHBoxLayout(wake_controls)
        wake_lay.setContentsMargins(0, 0, 0, 0)
        wake_lay.setSpacing(8)
        wake_lay.addWidget(self.wake_hotkey_label)
        wake_lay.addWidget(self.wake_record_btn)
        wake_lay.addWidget(self.wake_clear_btn)
        self.basic_setting_card.addWidget(
            wake_controls, group_index=wake_group.index, stretch=0)



        port_group = self.basic_setting_card.add_group()
        port_label_row, self.port_help_btn = self._make_label_with_help(
            tr('Local HTTP Service Port'),
            tr('Local HTTP API port is fixed at 9527 because the Explorer context menu depends on it.\nScripts should read api_base from injected parameters.'))
        self.basic_setting_card.addWidget(
            port_label_row, group_index=port_group.index, stretch=1)
        self.http_port_spin = XSpinBox(size=XSize.SMALL)
        self.http_port_spin.setRange(1024, 65535)
        self.http_port_spin.setValue(9527)
        self.http_port_spin.setMinimumWidth(90)
        self.http_port_spin.setEnabled(False)
        self.http_port_btn = XPushButton(
            text=tr('Save and Restart'), size=XSize.SMALL, color=XColor.PRIMARY,
            variant=XButtonVariant.FILLED)
        self.http_port_btn.setVisible(False)
        port_controls = QWidget()
        port_lay = QHBoxLayout(port_controls)
        port_lay.setContentsMargins(0, 0, 0, 0)
        port_lay.setSpacing(8)
        port_lay.addWidget(self.http_port_spin)
        port_lay.addWidget(self.http_port_btn)
        self.basic_setting_card.addWidget(
            port_controls, group_index=port_group.index, stretch=0)

        if self._has_script_update:
            auto_update_group = self.basic_setting_card.add_group()
            auto_update_label_row, self.auto_update_help_btn = self._make_label_with_help(
                tr('Auto Update Scripts'),
                tr('Silently update market scripts when a new version is available; update prompts are hidden.\nRunning scripts are skipped and local scripts are never updated.'))
            self.basic_setting_card.addWidget(
                auto_update_label_row, group_index=auto_update_group.index,
                stretch=1)
            self.script_auto_update_switch = XSwitch(
                size=XSize.SMALL, text_on='', text_off='')
            self.script_auto_update_switch.setObjectName('script_auto_update')
            self.basic_setting_card.addWidget(
                self.script_auto_update_switch,
                group_index=auto_update_group.index, stretch=0)

        proxy_group = self.basic_setting_card.add_group()
        proxy_label_row, self.proxy_help_btn = self._make_label_with_help(
            tr('Proxy Settings'),
            tr('Configure mirror proxy URLs used when downloading scripts and external binaries from GitHub, not for package dependencies.'))
        self.basic_setting_card.addWidget(
            proxy_label_row, group_index=proxy_group.index, stretch=1)
        self.proxy_btn = XPushButton(
            text=tr('Edit'), size=XSize.SMALL, color=XColor.PRIMARY,
            variant=XButtonVariant.FILLED, icon=IconName.EDIT)
        self.basic_setting_card.addWidget(
            self.proxy_btn, group_index=proxy_group.index, stretch=0)

        debug_group = self.basic_setting_card.add_group()
        debug_label_row, self.debug_help_btn = self._make_label_with_help(
            tr('Debug Mode'),
            tr('Record INFO-level logs for troubleshooting, including routine '
               'operations, network requests and download progress. When off, '
               'only warnings and errors are recorded.'))
        self.basic_setting_card.addWidget(
            debug_label_row, group_index=debug_group.index, stretch=1)
        self.debug_mode_switch = XSwitch(size=XSize.SMALL, text_on='',
                                         text_off='')
        self.debug_mode_switch.setObjectName('debug_mode')
        self.basic_setting_card.addWidget(
            self.debug_mode_switch, group_index=debug_group.index, stretch=0)

        basic_layout.addStretch(1)


    def _connect_signals(self):
        presenter = self.presenter
        self.middle_click_switch.clicked.connect(
            partial(presenter.update_setting, name='mouse_middle'))
        self.start_tray_switch.clicked.connect(
            partial(presenter.update_setting, name='start_to_tray'))
        self.start_tray_switch.clicked.connect(self._sync_default_panel_enabled)
        self.default_panel_combo.currentIndexChanged.connect(
            self._on_default_panel_changed)
        self.auto_start_switch.clicked.connect(presenter.add_to_startup)
        if getattr(self, 'script_auto_update_switch', None) is not None:
            self.script_auto_update_switch.clicked.connect(
                partial(presenter.update_setting, name='script_auto_update'))
        self.hotkey_combo.currentIndexChanged.connect(presenter.update_hotkey)
        self.wake_record_btn.clicked.connect(self._record_wake_hotkey)
        self.wake_clear_btn.clicked.connect(self._clear_wake_hotkey)
        self.http_port_btn.clicked.connect(self._apply_http_port)
        self.debug_mode_switch.clicked.connect(self._on_debug_mode_clicked)
        self.proxy_btn.clicked.connect(self._open_proxy_win)
        self.language_combo.currentIndexChanged.connect(
            presenter.update_language)
        self.language_combo.currentIndexChanged.connect(
            lambda _: self.language_changed.emit())
        self.theme_combo.currentIndexChanged.connect(presenter.update_theme)
        self.settings_tabs.currentChanged.connect(self._on_tab_changed)

    def update_setting(self, config):
        config = config or {}
        self.middle_click_switch.setChecked(bool(config.get('mouse_middle')))
        self.start_tray_switch.setChecked(bool(config.get('start_to_tray')))
        self.auto_start_switch.setChecked(bool(config.get('follow_start')))
        if 'debug_mode' in config:
            debug_mode = bool(config['debug_mode'])
            self.debug_mode_switch.setChecked(debug_mode)
            from app.utils.log_manager import async_logger_manager
            async_logger_manager.set_debug_mode(debug_mode)
        self.default_panel_combo.blockSignals(True)
        self.default_panel_combo.setCurrentIndex(
            1 if config.get('default_panel') == 'config' else 0)
        self.default_panel_combo.blockSignals(False)
        self._sync_default_panel_enabled()
        if getattr(self, 'script_auto_update_switch', None) is not None:
            self.script_auto_update_switch.setChecked(
                bool(config.get('script_auto_update', True)))
        self._model_storage_dir = str(config.get('model_storage_dir') or '').strip()
        self._update_model_dir_display()
        self._last_config = dict(config)
        if getattr(self, '_data_built', False):
            self._apply_data_settings(config)

        self.hotkey_combo.blockSignals(True)
        hotkey = config.get('shortcut_key_rouse') or ['ctrl']
        self.hotkey_combo.setCurrentText(hotkey[0])
        self.hotkey_combo.blockSignals(False)

        self._set_wake_hotkey_display(config.get('shortcut_key_wake') or '')

        self.http_port_spin.blockSignals(True)
        self.http_port_spin.setValue(9527)
        self.http_port_spin.blockSignals(False)

        self.language_combo.blockSignals(True)
        self.language_combo.setCurrentIndex(
            0 if ProjectGlobal.LANGUAGE == 'zh_CN' else 1)
        self.language_combo.blockSignals(False)

        self.theme_combo.blockSignals(True)
        self.theme_combo.setCurrentIndex(
            0 if theme_manager.theme_name == 'light' else 1)
        self.theme_combo.blockSignals(False)

    def _on_tab_changed(self, index):
        if index == 1:
            self._ensure_data_tab()

    def _ensure_data_tab(self):
        if getattr(self, '_data_built', False):
            return
        self._build_data_tab(getattr(self, '_last_config', None))

    def _build_data_tab(self, config=None):
        """延迟构建「数据管理」标签页内容（首次切到该页时才创建）"""
        if getattr(self, '_data_built', False):
            return
        self._data_built = True
        data_layout = self._data_layout
        self.data_setting_card = XGroupCard(title=tr('Data Backup'))
        data_layout.addWidget(self.data_setting_card)

        self.export_backup_btn = XPushButton(
            text=tr('Export Backup'), size=XSize.SMALL, color=XColor.PRIMARY,
            variant=XButtonVariant.FILLED)
        self.include_script_data_check = XCheckBox(
            tr('Include script data'), checked=True)
        backup_controls = QWidget()
        backup_lay = QHBoxLayout(backup_controls)
        backup_lay.setContentsMargins(0, 0, 0, 0)
        backup_lay.setSpacing(8)
        backup_lay.addWidget(self.include_script_data_check)
        backup_lay.addWidget(self.export_backup_btn)
        self.backup_help_btn = self._make_help_button(
            tr('Export settings, hotkeys, scheduled tasks, context menu and script data\nto a zip archive. You can save it to a cloud sync folder for manual transfer.'))
        self.data_setting_card.header_layout.insertWidget(1, self.backup_help_btn)
        self.data_setting_card.addWidget(
            backup_controls, target=XGroupCard.CardPosition.HEADER, stretch=0)

        auto_backup_group = self.data_setting_card.add_group()
        auto_label_row, self.auto_help_btn = self._make_label_with_help(
            tr('Auto Backup'),
            tr('Automatically back up after settings, hotkeys, context menu, script or task changes.\nAlso runs once daily on startup. Choose a folder such as a WebDAV sync directory.'))
        self.data_setting_card.addWidget(
            auto_label_row, group_index=auto_backup_group.index, stretch=1)
        self.auto_backup_dir_btn = XPushButton(
            text='', size=XSize.SMALL, color=XColor.PRIMARY,
            variant=XButtonVariant.TEXT)
        self.auto_backup_dir_btn.setMaximumWidth(320)
        self.data_setting_card.addWidget(
            self.auto_backup_dir_btn, group_index=auto_backup_group.index, stretch=0)
        self.auto_backup_switch = XSwitch(size=XSize.SMALL, text_on='', text_off='')
        self.auto_backup_switch.setObjectName('auto_backup_enabled')
        self.data_setting_card.addWidget(
            self.auto_backup_switch, group_index=auto_backup_group.index, stretch=0)
        self._update_auto_backup_dir_display()

        restore_group = self.data_setting_card.add_group()
        restore_label_row, self.restore_help_btn = self._make_label_with_help(
            tr('Data Restore'),
            tr('Restore settings and script data from a backup archive.\nMarket scripts are installed or uninstalled by script ID automatically; local scripts are kept.\nThe current state is backed up first; the app will restart automatically after restoring.'))
        self.data_setting_card.addWidget(
            restore_label_row, group_index=restore_group.index, stretch=1)
        self.restore_backup_btn = XPushButton(
            text=tr('Restore Backup'), size=XSize.SMALL, color=XColor.PRIMARY,
            variant=XButtonVariant.FILLED)
        self.data_setting_card.addWidget(
            self.restore_backup_btn, group_index=restore_group.index, stretch=0)

        db_check_group = self.data_setting_card.add_group()
        self.data_setting_card.addWidget(
            XLabel(tr('Database Integrity')), group_index=db_check_group.index,
            stretch=1)
        self.check_db_btn = XPushButton(
            text=tr('Check Database'), size=XSize.SMALL, color=XColor.PRIMARY,
            variant=XButtonVariant.FILLED)
        self.data_setting_card.addWidget(
            self.check_db_btn, group_index=db_check_group.index, stretch=0)

        cache_group = self.data_setting_card.add_group()
        clean_label_row, self.clean_help_btn = self._make_label_with_help(
            tr('Resource Cleanup'),
            tr('Clean unused caches, external binaries and downloaded models.\nUser scripts and script data (BmData/script_data) are not deleted.'))
        self.data_setting_card.addWidget(
            clean_label_row, group_index=cache_group.index, stretch=1)
        self.clean_cache_btn = XPushButton(
            text=tr('Clear'), size='small', color='danger',
            variant=XButtonVariant.FILLED, icon=IconName.CLEAR)
        self.data_setting_card.addWidget(
            self.clean_cache_btn, group_index=cache_group.index, stretch=0)

        log_group = self.data_setting_card.add_group()
        self.data_setting_card.addWidget(
            XLabel(tr('Log Management')), group_index=log_group.index,
            stretch=1)
        self.session_log_btn = XPushButton(
            text=tr('Session Log'), size=XSize.SMALL, color=XColor.PRIMARY,
            variant=XButtonVariant.FILLED, icon=IconName.LOG)
        self.check_log_btn = XPushButton(
            text=tr('Full Log'), size='small', color='primary',
            variant=XButtonVariant.FILLED, icon=IconName.LOG)
        self.clear_log_btn = XPushButton(
            text=tr('Clear'), size='small', color='danger',
            variant=XButtonVariant.FILLED, icon=IconName.CLEAR)
        self.data_setting_card.addWidget(
            self.session_log_btn, group_index=log_group.index, stretch=0)
        self.data_setting_card.addWidget(
            self.check_log_btn, group_index=log_group.index, stretch=0)
        self.data_setting_card.addWidget(
            self.clear_log_btn, group_index=log_group.index, stretch=0)

        model_dir_group = self.data_setting_card.add_group()
        model_dir_label_row, self.model_dir_help_btn = self._make_label_with_help(
            tr('Model Storage Directory'),
            tr('Shared download directory for AI models. Defaults to BmPackages/BmModels; '
               'choose another disk if models are large. Takes effect for new downloads.'))
        self.data_setting_card.addWidget(
            model_dir_label_row, group_index=model_dir_group.index, stretch=1)
        self.model_dir_lineedit = XLineEdit()
        self.model_dir_lineedit.setMinimumWidth(320)
        self.model_dir_lineedit.setReadOnly(True)
        self.model_dir_change_btn = XPushButton(
            text=tr('Change'), size=XSize.SMALL, color=XColor.PRIMARY,
            variant=XButtonVariant.FILLED)
        model_dir_controls = QWidget()
        model_dir_lay = QHBoxLayout(model_dir_controls)
        model_dir_lay.setContentsMargins(0, 0, 0, 0)
        model_dir_lay.setSpacing(8)
        model_dir_lay.addWidget(self.model_dir_lineedit)
        model_dir_lay.addWidget(self.model_dir_change_btn)
        self.data_setting_card.addWidget(
            model_dir_controls, group_index=model_dir_group.index, stretch=0)

        env_group = self.data_setting_card.add_group()
        self.data_setting_card.addWidget(
            XLabel(tr('Environment Variables')), group_index=env_group.index,
            stretch=1)
        self.venv_lineedit = XLineEdit()
        self.venv_lineedit.setMinimumWidth(320)
        self.venv_lineedit.setReadOnly(True)
        self.venv_lineedit.setText(
            str(BmTools.get_root_path() / 'BmPackages' / 'bin'))
        self.data_setting_card.addWidget(
            self.venv_lineedit, group_index=env_group.index, stretch=0)

        scripts_path_group = self.data_setting_card.add_group()
        self.data_setting_card.addWidget(
            XLabel(tr('Script Directory')), group_index=scripts_path_group.index,
            stretch=1)
        self.scripts_lineedit = XLineEdit()
        self.scripts_lineedit.setMinimumWidth(320)
        self.scripts_lineedit.setReadOnly(True)
        self.scripts_lineedit.setText(
            str(BmTools.get_root_path() / 'BmScripts'))
        self.data_setting_card.addWidget(
            self.scripts_lineedit, group_index=scripts_path_group.index, stretch=0)

        cache_path_group = self.data_setting_card.add_group()
        self.data_setting_card.addWidget(
            XLabel(tr('Cache Directory')), group_index=cache_path_group.index,
            stretch=1)
        self.cache_lineedit = XLineEdit()
        self.cache_lineedit.setMinimumWidth(320)
        self.cache_lineedit.setReadOnly(True)
        self.cache_lineedit.setText(
            str(BmTools.get_root_path() / 'BmPackages' / 'BmCache'))
        self.data_setting_card.addWidget(
            self.cache_lineedit, group_index=cache_path_group.index, stretch=0)

        data_layout.addStretch(1)
        self._connect_data_signals()
        self._apply_data_settings(config or {})

    def _connect_data_signals(self):
        presenter = self.presenter
        self.session_log_btn.clicked.connect(presenter.open_session_log)
        self.check_log_btn.clicked.connect(presenter.check_log)
        self.clear_log_btn.clicked.connect(presenter.clear_log)
        self.auto_backup_switch.clicked.connect(self._on_auto_backup_switch_clicked)
        self.auto_backup_dir_btn.clicked.connect(self._choose_auto_backup_dir)
        self.export_backup_btn.clicked.connect(self._export_backup)
        self.restore_backup_btn.clicked.connect(self._restore_backup)
        self.check_db_btn.clicked.connect(self._check_database)
        self.clean_cache_btn.clicked.connect(self._start_clean_resources)
        self.model_dir_change_btn.clicked.connect(self._choose_model_dir)

    def _apply_data_settings(self, config):
        config = config or {}
        self.auto_backup_switch.setChecked(bool(config.get('auto_backup_enabled', True)))
        backup_dir = str(config.get('auto_backup_dir') or '').strip()
        if not backup_dir:
            backup_dir = str(BmTools.get_root_path() / 'BmData' / 'backups')
        self._auto_backup_dir = backup_dir
        self._update_auto_backup_dir_display()
        self._model_storage_dir = str(config.get('model_storage_dir') or '').strip()
        self._update_model_dir_display()

    def _on_debug_mode_clicked(self, checked: bool):
        from app.utils.log_manager import async_logger_manager
        async_logger_manager.set_debug_mode(bool(checked))
        self.presenter.update_setting(bool(checked), name='debug_mode')

    def _on_default_panel_changed(self, index):
        self.presenter.update_setting(
            'config' if index == 1 else 'search', name='default_panel')

    def _sync_default_panel_enabled(self, _checked=False):
        self.default_panel_combo.setEnabled(
            not self.start_tray_switch.isChecked())

    def _set_wake_hotkey_display(self, hotkey_key: str):
        self._wake_hotkey = str(hotkey_key or '')
        self.wake_hotkey_label.setText(self._wake_hotkey or tr('Not set'))

    def _record_wake_hotkey(self):
        from .wake_hotkey_dialog import WakeHotkeyDialog
        dlg = WakeHotkeyDialog(current_key=getattr(self, '_wake_hotkey', ''),
                               parent=self.window())
        dlg.hotkey_confirmed.connect(self._on_wake_hotkey_confirmed)
        dlg.exec()

    def _on_wake_hotkey_confirmed(self, key: str):
        ok, message = self.presenter.update_wake_hotkey(key)
        if ok:
            self._set_wake_hotkey_display(key)
        else:
            BmNotify().show_error_notify(message, in_window=True)

    def _clear_wake_hotkey(self):
        if not getattr(self, '_wake_hotkey', ''):
            return
        ok, message = self.presenter.update_wake_hotkey('')
        if ok:
            self._set_wake_hotkey_display('')
        else:
            BmNotify().show_error_notify(message, in_window=True)

    def _apply_http_port(self):
        port = int(self.http_port_spin.value())
        ok, message, changed = self.presenter.update_http_port(port)
        if not ok:
            BmNotify().show_error_notify(message, in_window=True)
            return
        if not changed:
            BmNotify().show_info_notify(tr('Port unchanged'), in_window=True)
            return
        self.presenter.restart_app()

    def _update_auto_backup_dir_display(self):
        enabled = self.auto_backup_switch.isChecked()
        self.auto_backup_dir_btn.setVisible(enabled)
        if not enabled:
            return
        path = getattr(self, '_auto_backup_dir', '') or str(
            BmTools.get_root_path() / 'BmData' / 'backups')
        display = path if len(path) <= 48 else '...' + path[-45:]
        self.auto_backup_dir_btn.setText(display)
        self.auto_backup_dir_btn.setToolTip(path)

    def _choose_auto_backup_dir(self) -> bool:
        current = getattr(self, '_auto_backup_dir', '') or str(
            BmTools.get_root_path() / 'BmData' / 'backups')
        path = QFileDialog.getExistingDirectory(
            self.window(), tr('Auto Backup Directory'), current)
        if not path:
            return False
        self.presenter.update_setting(path, name='auto_backup_dir')
        self._auto_backup_dir = path
        self._update_auto_backup_dir_display()
        return True

    def _on_auto_backup_switch_clicked(self, checked: bool):
        if checked:
            # 打开自动备份时先让用户选择输出目录；取消选择则保持关闭
            if not self._choose_auto_backup_dir():
                self.auto_backup_switch.blockSignals(True)
                self.auto_backup_switch.setChecked(False)
                self.auto_backup_switch.blockSignals(False)
                self._update_auto_backup_dir_display()
                return
            self.presenter.update_setting(True, name='auto_backup_enabled')
            self._update_auto_backup_dir_display()
        else:
            self.presenter.update_setting(False, name='auto_backup_enabled')
            self._update_auto_backup_dir_display()

    def _update_model_dir_display(self):
        lineedit = getattr(self, 'model_dir_lineedit', None)
        if lineedit is None:
            return
        path = self._model_storage_dir or str(self._default_model_dir())
        lineedit.setText(path)
        lineedit.setToolTip(path)

    @staticmethod
    def _default_model_dir():
        from pathlib import Path
        return BmTools.get_root_path() / 'BmPackages' / 'BmModels'

    def _save_model_dir(self, value: str):
        self.presenter.update_setting(value, name='model_storage_dir')
        self._model_storage_dir = str(value or '').strip()
        self._update_model_dir_display()

    def _validate_model_dir(self, target) -> str:
        from pathlib import Path
        try:
            target = Path(target)
            target.mkdir(parents=True, exist_ok=True)
            probe = target / '.bm_write_test'
            probe.write_text('ok', encoding='utf-8')
            probe.unlink()
            return ''
        except Exception as exc:
            return XI18N.x_tr('Directory is not writable: %1').replace('%1', str(exc))

    def _choose_model_dir(self) -> bool:
        from pathlib import Path
        current = self._model_storage_dir or str(self._default_model_dir())
        path = QFileDialog.getExistingDirectory(
            self.window(), tr('Model Storage Directory'), current)
        if not path:
            return False
        return self._apply_model_dir_change(path)

    def _apply_model_dir_change(self, new_value: str) -> bool:
        """切换或重置模型目录：已有模型时弹模态确认，可迁移到新目录。"""
        import shutil
        from pathlib import Path
        from app.servers.models.model_manager import (
            ModelManager, configured_model_root, get_download_service)

        old_root = configured_model_root()
        target_value = str(new_value or '').strip()
        target_root = (Path(target_value) if target_value
                       else Path(self._default_model_dir()))
        try:
            old_res = old_root.resolve()
            target_res = target_root.resolve()
        except OSError as exc:
            BmNotify().show_error_notify(str(exc), in_window=True)
            return False
        if old_res == target_res:
            self._update_model_dir_display()
            return False
        err = self._validate_model_dir(target_root)
        if err:
            BmNotify().show_error_notify(err, in_window=True)
            return False

        if get_download_service().has_active():
            XMessageBox.information(
                self, tr('Migrate Models'),
                tr('Models are downloading in progress. Wait for completion or '
                   'cancel the download before switching directories.'))
            return False

        manager = ModelManager()
        try:
            manager.record_model_root(old_root)
            manager.record_model_root(target_root)
        except Exception:
            pass
        models = manager.list_managed_models(old_root)
        default_res = Path(self._default_model_dir()).resolve()
        save_value = '' if target_res == default_res else str(target_res)
        if not models:
            self._save_model_dir(save_value)
            return True

        try:
            free_bytes = shutil.disk_usage(target_root).free
        except OSError:
            free_bytes = 0
        cross_bytes = 0
        for item in models:
            try:
                if not ModelManager._same_volume(Path(item['path']), target_root):
                    cross_bytes += int(item.get('bytes') or 0)
            except Exception:
                cross_bytes += int(item.get('bytes') or 0)
        block_reason = ''
        if cross_bytes > 0 and free_bytes < cross_bytes:
            block_reason = (XI18N.x_tr('Target disk space is insufficient: '
                                       'need about %1, available %2')
                            .replace('%1', self._format_size(cross_bytes))
                            .replace('%2', self._format_size(free_bytes)))

        from .model_migration_dialog import (ModelMigrationChoiceDialog,
                                              ModelMigrationDialog)
        self.model_dir_change_btn.setEnabled(False)
        try:
            choice_dlg = ModelMigrationChoiceDialog(
                old_root, target_root, models, free_bytes=free_bytes,
                block_reason=block_reason, parent=self.window())
            choice_dlg.exec()
            choice = choice_dlg.choice
            if not choice or choice == 'cancel':
                return False
            if choice == 'later':
                self._save_model_dir(save_value)
                return True
            migrate_dlg = ModelMigrationDialog(
                old_root, target_root, models, parent=self.window())
            self._migration_dialog = migrate_dlg
            try:
                migrate_dlg.exec()
                if migrate_dlg.should_switch:
                    self._save_model_dir(save_value)
                    return True
                return False
            finally:
                self._migration_dialog = None
        finally:
            self.model_dir_change_btn.setEnabled(True)

    def _export_backup(self):
        from datetime import datetime
        from pathlib import Path
        from app.utils import backup_manager
        default = str(Path.home() / f'BmScriptsBox-backup-{datetime.now():%Y%m%d-%H%M%S}.zip')
        path, _ = QFileDialog.getSaveFileName(
            self.window(), tr('Export Backup'), default, 'Backup (*.zip)')
        if not path:
            return
        try:
            backup_manager.export_backup(
                Path(path),
                include_script_data=self.include_script_data_check.isChecked())
            BmNotify().show_success_notify(
                XI18N.x_tr('Backup exported: %1').replace('%1', str(path)),
                in_window=True)
        except Exception as exc:
            BmNotify().show_error_notify(
                XI18N.x_tr('Export backup failed: %1').replace('%1', str(exc)),
                in_window=True)

    def _restore_backup(self):
        from app.utils import backup_manager
        path, _ = QFileDialog.getOpenFileName(
            self.window(), tr('Restore Backup'), '', 'Backup (*.zip)')
        if not path:
            return
        try:
            summary = backup_manager.get_backup_summary(path)
            manifest = summary.get('manifest') or {}
            text = (
                XI18N.x_tr('Restore backup created at %1? Scripts: %2, Tasks: %3.\n'
                           'The current state will be backed up first. After restoring, the app will restart automatically.')
                .replace('%1', str(manifest.get('created_at') or '-'))
                .replace('%2', str(summary.get('scripts', 0)))
                .replace('%3', str(summary.get('tasks', 0)))
            )
            if not XMessageBox.ask(self, tr('Restore Backup'), text):
                return
            from app.works.work_backup import RestoreBackupWork
            self._restore_loading = XLoadingMask.show_loading(
                self, tr('Restoring backup...'))
            work = RestoreBackupWork(
                path,
                restore_script_data=summary.get('script_data_files', 0) > 0,
                sync_scripts=True,
            )
            work.consent_signal.connect(self._on_restore_consent)
            work.finished_signal.connect(self._on_restore_finished)
            work.finished.connect(lambda w=work: self._on_work_finished(
                w, '_restore_work'))
            self._restore_work = work
            work.start()
        except Exception as exc:
            if self._restore_loading is not None:
                self._restore_loading.hide()
                self._restore_loading = None
            BmNotify().show_error_notify(
                XI18N.x_tr('Restore backup failed: %1').replace('%1', str(exc)),
                in_window=True)

    def _on_restore_consent(self, payload):
        allow, remember = False, False
        try:
            if str(payload.get('kind') or '') == 'requirements':
                from app.view.script_ui.requirement_dialog import (
                    ScriptRequirementDialog)
                dialog = ScriptRequirementDialog(payload, parent=self.window())
                dialog.exec()
                allow = bool(dialog.get_result())
                remember = False
            else:
                from app.view.script_ui.binary_consent_dialog import BinaryConsentDialog
                dialog = BinaryConsentDialog(payload, parent=self.window())
                dialog.exec()
                allow, remember = dialog.get_result()
        except Exception as exc:
            BM_LOG.error(f"恢复备份确认弹窗异常: {exc}")
            allow, remember = False, False
        payload['_result'] = {'allow': allow, 'remember': remember}
        event = payload.get('_event')
        if event is not None:
            event.set()

    def _on_restore_finished(self, data):
        if self._restore_loading is not None:
            self._restore_loading.hide()
            self._restore_loading = None
        if data.get('state'):
            BmNotify().show_success_notify(
                tr('Restore completed, the app will restart'), in_window=True)
            # 稍等片刻再重启，确保卸载脚本等清理动作收尾完成
            QTimer.singleShot(1000, self.presenter.restart_app)
        else:
            message = str(data.get('message') or '')
            BmNotify().show_error_notify(
                XI18N.x_tr('Restore backup failed: %1').replace('%1', message),
                in_window=True)

    def _check_database(self):
        from app.utils import backup_manager
        ok, message = backup_manager.check_database_integrity()
        if ok:
            BmNotify().show_success_notify(
                tr('Database integrity check passed'), in_window=True)
        else:
            BmNotify().show_error_notify(
                XI18N.x_tr('Database integrity check failed: %1').replace('%1', message),
                in_window=True)

    def _open_proxy_win(self):
        from .proxy_win_set import ProxyWidget
        ProxyWidget(parent=self).exec()

    @staticmethod
    def _format_size(value) -> str:
        try:
            value = float(value)
        except (TypeError, ValueError):
            return "0 B"
        for unit in ['B', 'KB', 'MB', 'GB', 'TB']:
            if value < 1024 or unit == 'TB':
                return (f"{value:.0f} B" if unit == 'B'
                        else f"{value:.1f} {unit}")
            value /= 1024
        return f"{value:.1f} TB"

    def _on_work_finished(self, worker, attr):
        if getattr(self, attr, None) is worker:
            setattr(self, attr, None)
        try:
            worker.deleteLater()
        except RuntimeError:
            pass

    def shutdown(self):
        dlg = getattr(self, '_migration_dialog', None)
        self._migration_dialog = None
        if dlg is not None:
            try:
                dlg.stop_and_wait()
                dlg.close()
            except RuntimeError:
                pass
        works = [self._scan_thread, self._clean_thread, self._restore_work]
        self._scan_thread = None
        self._clean_thread = None
        self._restore_work = None
        for work in works:
            stop_qthread(work)

    def _start_clean_resources(self):
        if self._scan_thread is not None:
            try:
                if self._scan_thread.isRunning():
                    return
            except RuntimeError:
                pass
        self._loading = XLoadingMask.show_loading(self, tr('Scanning...'))
        work = ScanResourceThread()
        work.scanned.connect(self._on_resources_scanned)
        work.finished.connect(lambda w=work: self._on_work_finished(w, '_scan_thread'))
        self._scan_thread = work
        work.start()

    def _on_resources_scanned(self, report: dict):
        if self._loading is not None:
            self._loading.hide()
        if not report:
            BmNotify().show_error_notify(tr('Scan failed'), in_window=True)
            return
        binaries = report.get('binaries', {})
        models = report.get('models', {})
        caches = report.get('caches', {})
        b_count = len(binaries.get('names', []))
        b_bytes = binaries.get('bytes', 0)
        m_count = len(models.get('repo_ids', []))
        m_bytes = models.get('bytes', 0)
        cache_names = [name for name, ok in
                       (('uv', caches.get('uv')), ('pnpm', caches.get('pnpm')))
                       if ok]
        if b_count == 0 and m_count == 0 and not cache_names:
            XMessageBox.information(self, tr('Resource Cleanup'),
                                    tr('No unused resources to clean'))
            return
        lines = [
            XI18N.x_tr("Binaries: %1 (%2)").replace("%1", str(b_count))
                .replace("%2", self._format_size(b_bytes)),
            XI18N.x_tr("Models: %1 (%2)").replace("%1", str(m_count))
                .replace("%2", self._format_size(m_bytes)),
        ]
        if cache_names:
            lines.append(XI18N.x_tr("Cache: trim Python / Node package caches"))
        lines.append(
            XI18N.x_tr("Estimated free space: %1").replace(
                "%1", self._format_size(report.get("total_bytes", 0))))
        message = "\n".join(lines) + "\n\n" + XI18N.x_tr("Only unused package caches, binaries and models are cleaned")
        if not XMessageBox.ask(self, tr('Resource Cleanup'), message):
            return
        self._loading = XLoadingMask.show_loading(self, tr('Cleaning...'))
        work = CleanResourceThread()
        work.cleaned.connect(self._on_resources_cleaned)
        work.finished.connect(lambda w=work: self._on_work_finished(w, '_clean_thread'))
        self._clean_thread = work
        work.start()

    def _on_resources_cleaned(self, result: dict):
        if self._loading is not None:
            self._loading.hide()
        if result.get('error'):
            BmNotify().show_error_notify(
                tr("Cleanup failed: %1").replace("%1", str(result['error'])),
                in_window=True)
            return
        freed = result.get('freed_bytes', 0)
        failures = result.get('failures', [])
        if failures:
            BmNotify().show_warning_notify(
                (tr("Cleanup partially failed (%1 items), freed %2")
                 .replace("%1", str(len(failures)))
                 .replace("%2", self._format_size(freed))),
                in_window=True)
        else:
            BmNotify().show_success_notify(
                tr("Cleanup finished, freed %1").replace("%1", self._format_size(freed)),
                in_window=True)