from typing import Callable, List, Optional

from PyQt6.QtCore import QAbstractTableModel, QModelIndex, QPointF, QRect, Qt, QTimer
from PyQt6.QtGui import QColor, QPainter, QPen
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QStyle,
    QStyledItemDelegate,
    QTableView,
    QVBoxLayout,
    QWidget,
)
import qtawesome as qta

from src.core.text_utils import strip_konto_display_name
from src.ui.konto_picker import KontoPickerDialog, format_konto_with_name, get_konto_display_map
from src.ui.theme import ui_font


class CenterCheckBoxDelegate(QStyledItemDelegate):
    def paint(self, painter, option, index):
        checked = index.data(Qt.ItemDataRole.CheckStateRole) == Qt.CheckState.Checked
        is_hover = bool(option.state & QStyle.StateFlag.State_MouseOver)
        is_selected = bool(option.state & QStyle.StateFlag.State_Selected)

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        if is_selected:
            painter.fillRect(option.rect, QColor("#e4f0fa"))
        else:
            row = index.row()
            bg = QColor("#f8fafc") if row % 2 == 1 else QColor("#ffffff")
            painter.fillRect(option.rect, bg)

        painter.setPen(QPen(QColor("#e2e8f0"), 1))
        painter.drawLine(option.rect.bottomLeft(), option.rect.bottomRight())

        box_size = 18
        x = option.rect.x() + (option.rect.width() - box_size) // 2
        y = option.rect.y() + (option.rect.height() - box_size) // 2
        box_rect = QRect(x, y, box_size, box_size)

        if checked:
            painter.setBrush(QColor("#3a7ebf"))
            painter.setPen(QColor("#3a7ebf"))
            painter.drawRoundedRect(box_rect, 4, 4)
            pen = QPen(QColor("#ffffff"), 2.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
            painter.setPen(pen)
            painter.drawLine(QPointF(x + 4.5, y + 9.5), QPointF(x + 7.5, y + 13.0))
            painter.drawLine(QPointF(x + 7.5, y + 13.0), QPointF(x + 13.5, y + 5.5))
        else:
            border_col = QColor("#3a7ebf") if is_hover else QColor("#cbd5e1")
            painter.setBrush(QColor("#ffffff"))
            painter.setPen(QPen(border_col, 1.8))
            painter.drawRoundedRect(box_rect, 4, 4)

        painter.restore()

    def editorEvent(self, event, model, option, index):
        if event.type() in (event.Type.MouseButtonRelease, event.Type.MouseButtonDblClick):
            if event.button() == Qt.MouseButton.LeftButton:
                checked = index.data(Qt.ItemDataRole.CheckStateRole) == Qt.CheckState.Checked
                model.setData(
                    index,
                    Qt.CheckState.Unchecked if checked else Qt.CheckState.Checked,
                    Qt.ItemDataRole.CheckStateRole,
                )
                return True
        return False


class CacheTableModel(QAbstractTableModel):
    def __init__(self, data=None):
        super().__init__()
        # Zeilen: [entry_id, confirmed, supplier, description, context, konto_display, source_label, is_checked, konto_code]
        self._data: List[list] = data or []
        self.headers = ["Status", "Lieferant", "Beschreibung", "Konto / Kategorie", "Quelle", "Auswählen"]

    def set_data(self, data: List[list]):
        self.beginResetModel()
        self._data = data
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return len(self._data)

    def columnCount(self, parent=QModelIndex()):
        return len(self.headers)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        item = self._data[index.row()]
        col = index.column()

        if role == Qt.ItemDataRole.CheckStateRole and col == 5:
            return Qt.CheckState.Checked if item[7] else Qt.CheckState.Unchecked

        if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.EditRole):
            if col == 0:
                return "🟢" if item[1] else "🔴"
            if col == 1:
                return item[2]
            if col == 2:
                return f"{item[3]}  [{item[4]}]" if item[4] else item[3]
            if col == 3:
                return item[5]
            if col == 4:
                return item[6]
        elif role == Qt.ItemDataRole.ToolTipRole:
            if col == 0:
                return "Bestätigt (Grün)" if item[1] else "Unbestätigt (Rot, KI-Vorschlag)"
            if col == 1:
                return f"Lieferant:\n{item[2]}"
            if col == 2:
                if item[4]:
                    return f"Beschreibung:\n{item[3]}\n\nKontext:\n{item[4]}"
                return f"Beschreibung:\n{item[3]}"
            if col == 3:
                return f"Konto:\n{item[5]}\n(Gespeicherter Code: {item[8]})"
            if col == 4:
                return f"Quelle / Modell:\n{item[6]}"
            if col == 5:
                return "Zeile für Sammelaktionen auswählen"
        elif role == Qt.ItemDataRole.TextAlignmentRole and col in (0, 4):
            return Qt.AlignmentFlag.AlignCenter
        return None

    def headerData(self, section, orientation, role):
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal:
            return self.headers[section]
        return None

    def flags(self, index):
        flags = super().flags(index)
        if index.column() == 5:
            flags |= Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsUserCheckable
        elif index.column() == 3:
            flags |= Qt.ItemFlag.ItemIsEditable
        return flags

    def setData(self, index, value, role):
        if not index.isValid():
            return False
        row = index.row()
        if role == Qt.ItemDataRole.CheckStateRole and index.column() == 5:
            is_checked = value == Qt.CheckState.Checked if isinstance(value, Qt.CheckState) else (value == 2 or value is True)
            self._data[row][7] = is_checked
            self.dataChanged.emit(index, index, [Qt.ItemDataRole.CheckStateRole])
            return True
        if role == Qt.ItemDataRole.EditRole and index.column() == 3:
            code = strip_konto_display_name(value)
            self._data[row][8] = code
            self._data[row][5] = str(value)
            self.dataChanged.emit(index, index, [Qt.ItemDataRole.DisplayRole])
            return True
        return False


class CacheEntryDetailDialog(QDialog):
    def __init__(self, item: list, client_name: str = "", base_dir: Optional[str] = None, parent=None):
        super().__init__(parent)
        self.item = item
        self.client_name = client_name
        self.base_dir = base_dir
        self.setWindowTitle("Details zum Cache-Eintrag")
        self.resize(600, 440)

        layout = QVBoxLayout(self)
        layout.setSpacing(14)
        layout.setContentsMargins(22, 22, 22, 22)

        lbl_sup = QLabel(f"<b style='font-size: 13px;'>Lieferant:</b> {item[2]}")
        lbl_sup.setTextFormat(Qt.TextFormat.RichText)
        layout.addWidget(lbl_sup)

        status_badge = (
            "<span style='color: #10b981; font-weight: bold;'>● Bestätigt</span>"
            if item[1]
            else "<span style='color: #ef4444; font-weight: bold;'>● Unbestätigt (Vorschlag)</span>"
        )
        konto_bar = QHBoxLayout()
        self.meta_label = QLabel(
            f"<b style='font-size: 13px;'>Konto:</b> {item[5]} &nbsp;&nbsp;|&nbsp;&nbsp; {status_badge}"
        )
        self.meta_label.setTextFormat(Qt.TextFormat.RichText)
        konto_bar.addWidget(self.meta_label)
        konto_bar.addStretch()

        btn_change = QPushButton(" Ändern...")
        btn_change.setIcon(qta.icon("fa5s.pen", color="#475569"))
        btn_change.setFixedHeight(30)
        btn_change.clicked.connect(self.change_konto)
        konto_bar.addWidget(btn_change)
        layout.addLayout(konto_bar)

        if item[4]:
            lbl_ctx = QLabel(f"<b>Kontext:</b> {item[4]}")
            layout.addWidget(lbl_ctx)

        lbl_src = QLabel(f"<b>Quelle / Modell:</b> {item[6]}")
        layout.addWidget(lbl_src)

        layout.addWidget(QLabel("<b style='font-size: 13px;'>Vollständige Beschreibung:</b>"))

        self.text_edit = QPlainTextEdit()
        self.text_edit.setReadOnly(True)
        self.text_edit.setPlainText(str(item[3]))
        self.text_edit.setStyleSheet(
            "QPlainTextEdit { background-color: #ffffff; color: #1e293b; "
            "border: 1px solid #cbd5e1; border-radius: 8px; padding: 10px; font-size: 13px; }"
        )
        layout.addWidget(self.text_edit, stretch=1)

        btn_layout = QHBoxLayout()
        btn_copy = QPushButton(" In Zwischenablage kopieren")
        btn_copy.setIcon(qta.icon("fa5s.copy", color="#3a7ebf"))
        btn_copy.clicked.connect(lambda: QApplication.clipboard().setText(self.text_edit.toPlainText()))
        btn_layout.addWidget(btn_copy)
        btn_layout.addStretch()
        btn_close = QPushButton("Schließen")
        btn_close.clicked.connect(self.accept)
        btn_layout.addWidget(btn_close)
        layout.addLayout(btn_layout)

    def change_konto(self):
        picker = KontoPickerDialog(
            self,
            client_name=self.client_name,
            current_konto=str(self.item[5]),
            base_dir=self.base_dir,
        )
        if picker.exec():
            new_display = picker.get_selected_konto()
            self.item[5] = new_display
            self.item[8] = strip_konto_display_name(new_display)
            status_badge = (
                "<span style='color: #10b981; font-weight: bold;'>🟢 Bestätigt</span>"
                if self.item[1]
                else "<span style='color: #ef4444; font-weight: bold;'>🔴 Unbestätigt (Vorschlag)</span>"
            )
            self.meta_label.setText(
                f"<b style='font-size: 13px;'>Konto:</b> {new_display} &nbsp;&nbsp;|&nbsp;&nbsp; {status_badge}"
            )


class CacheEditorFrame(QWidget):
    """Gedächtnis-Editor auf Basis der einheitlichen SQLite-DB (speichert ausschließlich reine konto_codes!)."""

    def __init__(self, master, current_client_callback: Callable, controller=None):
        super().__init__(master)
        self.current_client_callback = current_client_callback
        self.controller = controller
        self.is_dirty = False
        self.current_entries: List[dict] = []
        self.display_map: dict = {}

        self.main_layout = QVBoxLayout(self)
        self.main_layout.setContentsMargins(20, 20, 20, 20)
        self.main_layout.setSpacing(15)

        header = QHBoxLayout()
        self.title_label = QLabel("KI-Training (Gedächtnis-Editor)")
        self.title_label.setFont(ui_font(20, bold=True))
        header.addWidget(self.title_label)
        header.addStretch()
        self.status_label = QLabel("")
        self.status_label.setFont(ui_font(bold=True))
        header.addWidget(self.status_label)
        self.main_layout.addLayout(header)

        lbl_autosave_hint = QLabel(
            "Hinweis: Änderungen per Doppelklick, 'Bestätigen' oder 'Löschen' werden direkt in SQLite gespeichert."
        )
        lbl_autosave_hint.setStyleSheet("color: #64748b; font-size: 9pt;")
        self.main_layout.addWidget(lbl_autosave_hint)

        self.controls_card = QFrame()
        self.controls_card.setObjectName("ControlsCard")
        self.update_card_style()
        controls_layout = QVBoxLayout(self.controls_card)
        controls_layout.setContentsMargins(20, 20, 20, 20)
        controls_layout.setSpacing(15)

        filter_layout = QHBoxLayout()
        filter_layout.setSpacing(10)
        self.filter_var = QComboBox()
        self.filter_var.addItems(["Alle", "Bestätigt", "Unbestätigt"])
        self.filter_var.currentTextChanged.connect(self.apply_filters_and_render)
        self.filter_var.setMinimumWidth(130)
        filter_layout.addWidget(self.filter_var)

        self.search_entry = QLineEdit()
        self.search_entry.setPlaceholderText("Suchen (Lieferant, Beschreibung, Kontext, Konto)...")
        self.search_entry.textChanged.connect(self.apply_filters_and_render)
        filter_layout.addWidget(self.search_entry)

        btn_refresh = QPushButton()
        btn_refresh.setObjectName("BtnRefresh")
        btn_refresh.setIcon(qta.icon("fa5s.sync-alt", color="#475569"))
        btn_refresh.setFixedWidth(40)
        btn_refresh.setFixedHeight(32)
        btn_refresh.setToolTip("Daten neu laden")
        btn_refresh.clicked.connect(self.load_data)
        filter_layout.addWidget(btn_refresh)
        controls_layout.addLayout(filter_layout)

        batch_layout = QHBoxLayout()
        batch_layout.setSpacing(10)

        self.select_all_btn = QPushButton(" Alle")
        self.select_all_btn.setObjectName("BtnSelectAll")
        self.select_all_btn.setIcon(qta.icon("fa5s.check-square", color="#475569"))
        self.select_all_btn.setFixedHeight(32)
        self.select_all_btn.clicked.connect(self.toggle_select_all)
        batch_layout.addWidget(self.select_all_btn)

        self.batch_confirm_btn = QPushButton(" Bestätigen")
        self.batch_confirm_btn.setObjectName("BtnConfirm")
        self.batch_confirm_btn.setIcon(qta.icon("fa5s.check", color="white"))
        self.batch_confirm_btn.setFixedHeight(32)
        self.batch_confirm_btn.clicked.connect(self.batch_confirm)
        batch_layout.addWidget(self.batch_confirm_btn)

        self.to_rule_btn = QPushButton(" Als Regel")
        self.to_rule_btn.setObjectName("BtnToRule")
        self.to_rule_btn.setIcon(qta.icon("fa5s.sliders-h", color="#475569"))
        self.to_rule_btn.setToolTip("Erstellt aus dem ausgewählten Cache-Eintrag direkt eine Kunden- oder globale Regel.")
        self.to_rule_btn.setFixedHeight(32)
        self.to_rule_btn.clicked.connect(self.create_rule_from_selected)
        batch_layout.addWidget(self.to_rule_btn)

        self.batch_delete_btn = QPushButton(" Löschen")
        self.batch_delete_btn.setObjectName("BtnDelete")
        self.batch_delete_btn.setIcon(qta.icon("fa5s.trash-alt", color="white"))
        self.batch_delete_btn.setFixedHeight(32)
        self.batch_delete_btn.clicked.connect(self.batch_delete)
        batch_layout.addWidget(self.batch_delete_btn)

        self.expand_btn = QPushButton(" Ausklappen")
        self.expand_btn.setObjectName("BtnExpand")
        self.expand_btn.setCheckable(True)
        self.expand_btn.setIcon(qta.icon("fa5s.expand-alt", color="#475569"))
        self.expand_btn.setFixedHeight(32)
        self.expand_btn.toggled.connect(self.toggle_row_expansion)
        batch_layout.addWidget(self.expand_btn)

        self.autofit_btn = QPushButton(" Spalten anpassen")
        self.autofit_btn.setObjectName("BtnAutofit")
        self.autofit_btn.setIcon(qta.icon("fa5s.arrows-alt-h", color="#475569"))
        self.autofit_btn.setFixedHeight(32)
        self.autofit_btn.clicked.connect(self.autofit_columns)
        batch_layout.addWidget(self.autofit_btn)

        batch_layout.addStretch()

        self.save_btn = QPushButton(" Speichern")
        self.save_btn.setObjectName("BtnSave")
        self.save_btn.setIcon(qta.icon("fa5s.save", color="white"))
        self.save_btn.setFixedHeight(32)
        self.save_btn.clicked.connect(self.save_data)
        batch_layout.addWidget(self.save_btn)

        self.add_btn = QPushButton(" Neu")
        self.add_btn.setObjectName("BtnAdd")
        self.add_btn.setIcon(qta.icon("fa5s.plus", color="white"))
        self.add_btn.setFixedHeight(32)
        self.add_btn.clicked.connect(self.add_new_entry)
        batch_layout.addWidget(self.add_btn)

        controls_layout.addLayout(batch_layout)
        self.main_layout.addWidget(self.controls_card)

        self.table_view = QTableView()
        self.table_model = CacheTableModel()
        self.table_view.setModel(self.table_model)
        self.checkbox_delegate = CenterCheckBoxDelegate(self.table_view)
        self.table_view.setItemDelegateForColumn(5, self.checkbox_delegate)
        self.table_view.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table_view.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table_view.setAlternatingRowColors(True)
        self.table_view.horizontalHeader().setStretchLastSection(False)
        self.table_view.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table_view.setSortingEnabled(True)
        self.table_view.setMouseTracking(True)
        self.table_view.doubleClicked.connect(self.on_table_double_clicked)
        self.main_layout.addWidget(self.table_view, stretch=1)

    def _get_db(self):
        return self.controller.db if self.controller is not None else None

    def _get_base_dir(self) -> Optional[str]:
        return self.controller.base_dir if self.controller is not None else None

    def _notify_main_window_cache_changed(self) -> None:
        main_win = self.window()
        if hasattr(main_win, "render_client_list"):
            main_win.render_client_list()
        if hasattr(main_win, "_update_active_client_banner"):
            main_win._update_active_client_banner()

    def update_card_style(self):
        self.controls_card.setStyleSheet(
            """
            QPushButton#BtnConfirm { background-color: #2e9e63; color: white; border: none; font-weight: bold; }
            QPushButton#BtnConfirm:hover { background-color: #258552; }
            QPushButton#BtnDelete { background-color: #dc2626; color: white; border: none; font-weight: bold; }
            QPushButton#BtnDelete:hover { background-color: #b91c1c; }
            QPushButton#BtnSave { background-color: #d97706; color: white; border: none; font-weight: bold; }
            QPushButton#BtnSave:hover { background-color: #b45309; }
            QPushButton#BtnAdd { background-color: #3a7ebf; color: white; border: none; font-weight: bold; }
            QPushButton#BtnAdd:hover { background-color: #2f6ca8; }
            """
        )

    def showEvent(self, event):
        super().showEvent(event)
        self.update_card_style()

    def toggle_row_expansion(self, checked):
        if checked:
            self.expand_btn.setText(" Einklappen")
            self.table_view.setWordWrap(True)
            self.table_view.resizeRowsToContents()
        else:
            self.expand_btn.setText(" Ausklappen")
            self.table_view.setWordWrap(False)
            self.table_view.verticalHeader().setDefaultSectionSize(36)
            for r in range(self.table_model.rowCount()):
                self.table_view.setRowHeight(r, 36)

    def autofit_columns(self):
        for c in range(self.table_model.columnCount()):
            self.table_view.resizeColumnToContents(c)
        if self.table_view.columnWidth(2) < 280:
            self.table_view.setColumnWidth(2, 280)

    def show_status(self, text: str, color: str = "#2e9e63"):
        self.status_label.setText(text)
        self.status_label.setStyleSheet(f"color: {color};")
        QTimer.singleShot(4000, lambda: self.status_label.setText(""))

    def get_client(self) -> Optional[str]:
        client = self.current_client_callback()
        return None if (not client or client == "Kein Kunde") else client

    def toggle_select_all(self):
        if not self.table_model._data:
            return
        new_state = not all(row[7] for row in self.table_model._data)
        for row in self.table_model._data:
            row[7] = new_state
        self.table_model.dataChanged.emit(
            self.table_model.index(0, 5),
            self.table_model.index(len(self.table_model._data) - 1, 5),
            [Qt.ItemDataRole.CheckStateRole],
        )

    def load_data(self, *_args):
        client = self.get_client()
        db = self._get_db()
        if not client or db is None:
            self.table_model.set_data([])
            if not client:
                self.show_status("Bitte zuerst einen Kunden auswählen!", "#cc0000")
            return
        try:
            self.current_entries = db.get_cache_entries(client)
            self.display_map = get_konto_display_map(client, base_dir=self._get_base_dir())
        except Exception as e:
            self.show_status(f"Fehler: {e}", "#cc0000")
            return
        self.is_dirty = False
        self.apply_filters_and_render()
        self.show_status(f"{len(self.current_entries)} Einträge geladen", "#2e9e63")

    @staticmethod
    def _format_source_label(entry: dict) -> str:
        src = (entry.get("source") or "ki").lower()
        model = entry.get("model_name") or ""
        conf = entry.get("confidence")
        if src == "manuell":
            return "Manuell"
        if src == "migration":
            return "Migration"
        label = f"KI ({model})" if model else "KI"
        if conf:
            label += f" · {conf}/10"
        return label

    def apply_filters_and_render(self, *_args):
        current_filter = self.filter_var.currentText()
        search_text = self.search_entry.text().lower().strip()

        rows = []
        for entry in self.current_entries:
            confirmed = bool(entry.get("confirmed", False))
            if current_filter == "Bestätigt" and not confirmed:
                continue
            if current_filter == "Unbestätigt" and confirmed:
                continue

            konto_code = strip_konto_display_name(entry.get("konto_code", ""))
            konto_display = format_konto_with_name(konto_code, self.display_map)
            supplier = entry.get("supplier", "")
            desc = entry.get("description", "")
            ctx = entry.get("context", "")
            src_label = self._format_source_label(entry)

            if search_text:
                haystack = f"{supplier} {desc} {ctx} {konto_code} {konto_display} {src_label}".lower()
                if search_text not in haystack:
                    continue

            rows.append([entry["id"], confirmed, supplier, desc, ctx, konto_display, src_label, False, konto_code])

        self.table_model.set_data(rows)
        self.table_view.resizeColumnToContents(0)
        self.table_view.setColumnWidth(1, max(160, self.table_view.columnWidth(1)))
        self.table_view.setColumnWidth(3, 240)
        self.table_view.setColumnWidth(4, 150)
        self.table_view.resizeColumnToContents(5)
        rem = self.table_view.viewport().width() - sum(self.table_view.columnWidth(c) for c in (0, 1, 3, 4, 5)) - 12
        self.table_view.setColumnWidth(2, max(280, rem))

        if self.expand_btn.isChecked():
            self.table_view.resizeRowsToContents()

    def _get_selected_ids(self) -> List[int]:
        return [row[0] for row in self.table_model._data if row[7]]

    def on_table_double_clicked(self, index):
        if not index.isValid():
            return
        row = index.row()
        col = index.column()
        item = self.table_model._data[row]
        client = self.get_client()
        db = self._get_db()
        if not client or db is None:
            return

        if col in (1, 2, 4):
            orig_code = item[8]
            dlg = CacheEntryDetailDialog(item, client, base_dir=self._get_base_dir(), parent=self)
            dlg.exec()
            if item[8] != orig_code:
                db.update_cache_entry(item[0], konto_code=item[8], source="manuell")
                db.log_audit("cache_updated", f"ID {item[0]} -> Konto '{item[8]}'", client_name=client)
                self.load_data()
                self._notify_main_window_cache_changed()
                self.show_status(f"Konto gespeichert: {item[8]}", "#2e9e63")
        elif col == 3:
            picker = KontoPickerDialog(self, client_name=client, current_konto=str(item[5]), base_dir=self._get_base_dir())
            if picker.exec():
                new_display = picker.get_selected_konto()
                new_code = strip_konto_display_name(new_display)
                db.update_cache_entry(item[0], konto_code=new_code, source="manuell")
                db.log_audit("cache_updated", f"ID {item[0]} -> Konto '{new_code}'", client_name=client)
                self.load_data()
                self._notify_main_window_cache_changed()
                self.show_status(f"Konto gespeichert: {new_code}", "#2e9e63")

    @staticmethod
    def build_rule_defaults_from_cache(supplier: str, description: str, context: str, konto_code: str) -> dict:
        """Leitet Richtung (ER/AR), Natura-Code und Fahrzeugtyp sauber aus einem Cache-Kontext ab."""
        parts = [p.strip().upper() for p in str(context or "").split("|") if p.strip()]
        richtung = "AR" if "AR" in parts else "ER"
        natura = ""
        fahrzeugtyp = ""
        known_vehicles = {"PKW", "LKW", "TRANSPORTER", "TRAKTOR", "MOTORRAD", "BAGGER"}
        for p in parts:
            if p == "AR":
                continue
            if p.startswith("NATURA:"):
                natura = p.split(":", 1)[1].strip()
            elif p in known_vehicles:
                fahrzeugtyp = p
        return {
            # Bei AR steht der eigene Mandant im Supplier-Feld -> bewusst leer lassen!
            "lieferant": "" if richtung == "AR" else str(supplier or "").strip(),
            "suchbegriff": str(description or "").strip(),
            "natura_code": natura,
            "richtung": richtung,
            "fahrzeugtyp": fahrzeugtyp,
            "konto_code": strip_konto_display_name(konto_code),
        }

    def create_rule_from_selected(self):
        db = self._get_db()
        client = self.get_client()
        if db is None or not client:
            self.show_status("Kein Kunde ausgewählt!", "orange")
            return
        ids = self._get_selected_ids()
        target_row = None
        if len(ids) == 1:
            target_row = next((r for r in self.table_model._data if r[0] == ids[0]), None)
        elif not ids:
            cur_idx = self.table_view.currentIndex()
            if cur_idx.isValid() and 0 <= cur_idx.row() < len(self.table_model._data):
                target_row = self.table_model._data[cur_idx.row()]
        else:
            self.show_status("Bitte genau einen Eintrag auswählen!", "orange")
            return
        if target_row is None:
            self.show_status("Bitte zuerst einen Eintrag markieren!", "orange")
            return

        from src.ui.rules_vehicles_frame import RuleEditDialog

        defaults = self.build_rule_defaults_from_cache(
            supplier=target_row[2],
            description=target_row[3],
            context=target_row[4],
            konto_code=target_row[8],
        )
        dlg = RuleEditDialog(
            parent=self,
            controller=self.controller,
            client_name=client,
            initial_data=defaults,
            allow_scope_choice=True,
            default_scope="client",
            is_edit=False,
        )
        if dlg.exec():
            data = dlg.get_data()
            target_client = client if data["scope"] == "client" else None
            db.add_rule(
                konto_code=data["konto_code"],
                lieferant=data["lieferant"],
                suchbegriff=data["suchbegriff"],
                natura_code=data["natura_code"],
                richtung=data["richtung"],
                fahrzeugtyp=data["fahrzeugtyp"],
                client_name=target_client,
            )
            db.log_audit(
                "rule_added",
                f"Aus Cache-Editor übernommen ({data['richtung']}): {data['lieferant']} | {data['suchbegriff']} -> {data['konto_code']}",
                client_name=target_client,
            )
            main_win = self.window()
            if hasattr(main_win, "rules_vehicles_frame") and main_win.rules_vehicles_frame:
                main_win.rules_vehicles_frame.refresh_rules()
            self.show_status("Als Regel gespeichert!", "#2e9e63")

    def batch_confirm(self):
        ids = self._get_selected_ids()
        db = self._get_db()
        client = self.get_client()
        if not ids or db is None or not client:
            self.show_status("Nichts ausgewählt!", "orange")
            return
        for row in self.table_model._data:
            if row[0] in ids:
                db.update_cache_entry(row[0], konto_code=row[8], confirmed=True)
        db.log_audit("cache_batch_confirmed", f"{len(ids)} Einträge bestätigt.", client_name=client)
        self.load_data()
        self._notify_main_window_cache_changed()
        self.show_status(f"{len(ids)} Einträge bestätigt!", "#2e9e63")

    def batch_delete(self):
        ids = self._get_selected_ids()
        db = self._get_db()
        client = self.get_client()
        if not ids or db is None or not client:
            self.show_status("Nichts ausgewählt!", "orange")
            return
        reply = QMessageBox.question(
            self,
            "Löschen bestätigen",
            f"Möchtest du wirklich {len(ids)} Einträge löschen?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        deleted = db.delete_cache_entries(ids)
        db.log_audit("cache_batch_deleted", f"{deleted} Einträge gelöscht.", client_name=client)
        self.load_data()
        self._notify_main_window_cache_changed()
        self.show_status(f"{deleted} Einträge gelöscht!", "#2e9e63")

    def save_data(self):
        db = self._get_db()
        client = self.get_client()
        if db is None or not client:
            return
        for row in self.table_model._data:
            db.update_cache_entry(row[0], konto_code=row[8], confirmed=row[1])
        self.is_dirty = False
        db.log_audit("cache_saved", f"{len(self.table_model._data)} Zeilen gespeichert.", client_name=client)
        self.load_data()
        self._notify_main_window_cache_changed()
        self.show_status("Änderungen gespeichert!", "#2e9e63")

    def add_new_entry(self):
        client = self.get_client()
        db = self._get_db()
        if not client or db is None:
            self.show_status("Bitte zuerst einen Kunden auswählen!", "#cc0000")
            return

        dialog = QDialog(self)
        dialog.setWindowTitle("Neuen Eintrag hinzufügen")
        dialog.resize(500, 320)
        dialog.setWindowModality(Qt.WindowModality.ApplicationModal)
        layout = QFormLayout(dialog)
        layout.setContentsMargins(20, 20, 20, 20)

        liefer_var = QLineEdit()
        layout.addRow("Lieferant:", liefer_var)
        desc_var = QLineEdit()
        layout.addRow("Beschreibung:", desc_var)
        ctx_var = QLineEdit()
        ctx_var.setPlaceholderText("Optional (z. B. LKW, PKW, STROM)")
        layout.addRow("Kontext (optional):", ctx_var)

        konto_bar = QHBoxLayout()
        val_var = QLineEdit()
        val_var.setPlaceholderText("Konto auswählen oder eingeben...")
        konto_bar.addWidget(val_var, stretch=1)
        btn_pick = QPushButton(" Auswählen...")
        btn_pick.setIcon(qta.icon("fa5s.search", color="#475569"))

        def open_picker():
            picker = KontoPickerDialog(dialog, client_name=client, current_konto=val_var.text().strip(), base_dir=self._get_base_dir())
            if picker.exec():
                val_var.setText(picker.get_selected_konto())

        btn_pick.clicked.connect(open_picker)
        konto_bar.addWidget(btn_pick)
        layout.addRow("Konto:", konto_bar)

        def save():
            sup = liefer_var.text().strip()
            desc = desc_var.text().strip()
            ctx = ctx_var.text().strip()
            code = strip_konto_display_name(val_var.text().strip())
            if not sup or not desc or not code:
                return
            db.upsert_cache_batch(
                client,
                [
                    {
                        "supplier": sup,
                        "description": desc,
                        "context": ctx,
                        "konto_code": code,
                        "confirmed": True,
                        "source": "manuell",
                    }
                ],
            )
            db.log_audit("cache_entry_added", f"{sup} | {desc} -> {code}", client_name=client)
            dialog.accept()
            self.load_data()
            self._notify_main_window_cache_changed()
            self.show_status("Eintrag hinzugefügt!", "#2e9e63")

        btn_save = QPushButton("Speichern")
        btn_save.setObjectName("PrimaryBtn")
        btn_save.clicked.connect(save)
        layout.addRow("", btn_save)
        dialog.exec()
