import csv
from typing import Optional

from PyQt6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)


from src.ui.theme import ui_font


class AuditLogDialog(QDialog):
    """Durchsuchbarer Audit-Log-Viewer mit Kundenfilter und CSV-Export."""

    def __init__(self, parent, db, initial_client: Optional[str] = None):
        super().__init__(parent)
        self.db = db
        self._current_rows: list[dict] = []

        self.setWindowTitle("Audit-Log")
        self.resize(900, 560)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(12)

        title = QLabel("Audit-Log (Nachvollziehbare Aktionen)")
        title.setFont(ui_font(15, bold=True))
        layout.addWidget(title)

        filter_row = QHBoxLayout()
        filter_row.addWidget(QLabel("Kunde:"))
        self.client_combo = QComboBox()
        self.client_combo.addItem("Alle Kunden", None)
        for c in self.db.list_clients():
            self.client_combo.addItem(c, c)
        if initial_client:
            idx = self.client_combo.findData(initial_client)
            if idx >= 0:
                self.client_combo.setCurrentIndex(idx)
        self.client_combo.currentIndexChanged.connect(self.refresh)
        filter_row.addWidget(self.client_combo)

        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Aktion oder Details filtern...")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.textChanged.connect(self._render_table)
        filter_row.addWidget(self.search_edit, 1)

        btn_refresh = QPushButton("Aktualisieren")
        btn_refresh.clicked.connect(self.refresh)
        filter_row.addWidget(btn_refresh)

        btn_export = QPushButton("CSV exportieren")
        btn_export.setObjectName("PrimaryBtn")
        btn_export.clicked.connect(self.export_csv)
        filter_row.addWidget(btn_export)
        layout.addLayout(filter_row)

        self.table = QTableWidget()
        self.table.setColumnCount(4)
        self.table.setHorizontalHeaderLabels(["Zeitstempel", "Kunde", "Aktion", "Details"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setVisible(False)
        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.table, 1)

        btn_row = QHBoxLayout()
        self.lbl_count = QLabel("")
        self.lbl_count.setStyleSheet("color: #64748b;")
        btn_row.addWidget(self.lbl_count)
        btn_row.addStretch()
        btn_close = QPushButton("Schließen")
        btn_close.clicked.connect(self.accept)
        btn_row.addWidget(btn_close)
        layout.addLayout(btn_row)

        self.refresh()

    def refresh(self):
        selected_client = self.client_combo.currentData()
        self._current_rows = self.db.get_audit_logs(client_name=selected_client, limit=500)
        self._render_table()

    def _filtered_rows(self) -> list[dict]:
        query = self.search_edit.text().strip().lower()
        if not query:
            return self._current_rows
        return [
            r
            for r in self._current_rows
            if query in r.get("action", "").lower()
            or query in r.get("details", "").lower()
            or query in r.get("client_name", "").lower()
        ]

    def _render_table(self):
        rows = self._filtered_rows()
        self.lbl_count.setText(f"{len(rows)} Einträge")
        self.table.setRowCount(len(rows))
        for idx, r in enumerate(rows):
            ts = str(r.get("timestamp", "")).replace("T", " ")[:19]
            self.table.setItem(idx, 0, QTableWidgetItem(ts))
            self.table.setItem(idx, 1, QTableWidgetItem(str(r.get("client_name", ""))))
            self.table.setItem(idx, 2, QTableWidgetItem(str(r.get("action", ""))))
            self.table.setItem(idx, 3, QTableWidgetItem(str(r.get("details", ""))))

    def export_csv(self):
        rows = self._filtered_rows()
        if not rows:
            QMessageBox.information(self, "Export", "Keine Audit-Einträge zum Exportieren vorhanden.")
            return
        path, _ = QFileDialog.getSaveFileName(self, "Audit-Log exportieren", "Audit_Log.csv", "CSV (*.csv)")
        if not path:
            return
        with open(path, "w", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f, delimiter=";")
            writer.writerow(["Zeitstempel", "Kunde", "Aktion", "Details"])
            for r in rows:
                writer.writerow(
                    [
                        r.get("timestamp", ""),
                        r.get("client_name", ""),
                        r.get("action", ""),
                        r.get("details", ""),
                    ]
                )
        QMessageBox.information(self, "Export erfolgreich", f"{len(rows)} Einträge exportiert nach:\n{path}")
