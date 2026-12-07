# -*- coding: utf-8 -*-
"""
ui/dialog_pdf_preview.py — Aperçu PDF natif PySide6 + Impression directe Windows.

Fonctionnalités :
  - Aperçu PDF haute qualité intégré via `PySide6.QtPdfWidgets.QPdfView` (multi-pages, zoom).
  - Bouton **Imprimer (choix imprimante)** via `QPrintDialog` + `QPrinter` (300 DPI).
  - Bouton **Impression directe (imprimante par défaut)** en 1 clic sans boîte de dialogue.
  - Bouton **Ouvrir dans le lecteur système** (`os.startfile`).
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QSize
from PySide6.QtGui import QPainter
from PySide6.QtPdf import QPdfDocument
from PySide6.QtPdfWidgets import QPdfView
from PySide6.QtPrintSupport import QPrintDialog, QPrinter
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)


def imprimer_pdf_sur_printer(pdf_path: Path, printer: QPrinter) -> None:
    """Rend chaque page du PDF à la résolution de `printer` et l'envoie directement à l'imprimante."""
    doc = QPdfDocument()
    status = doc.load(str(pdf_path))
    if status != QPdfDocument.Error.None_ or doc.pageCount() == 0:
        raise RuntimeError(f"Impossible de charger le PDF pour impression : {pdf_path}")

    painter = QPainter()
    if not painter.begin(printer):
        raise RuntimeError("Impossible d'initialiser l'imprimante sélectionnée.")

    try:
        page_rect = printer.pageRect(QPrinter.Unit.DevicePixel)
        target_w = max(1, int(page_rect.width()))
        target_h = max(1, int(page_rect.height()))

        for idx in range(doc.pageCount()):
            if idx > 0:
                printer.newPage()
            img = doc.render(idx, QSize(target_w, target_h))
            if not img.isNull():
                painter.drawImage(0, 0, img)
    finally:
        painter.end()
        doc.close()


class DialogApercuImpressionPDF(QDialog):
    """Fenêtre d'aperçu PDF intégré avec impression directe et choix d'imprimante."""

    def __init__(
        self,
        pdf_path: str | Path,
        titre: str = "Aperçu & Impression Document SAV",
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.pdf_path = Path(pdf_path)
        self.setWindowTitle(f"{titre} — {self.pdf_path.name}")
        self.resize(900, 780)

        self._doc = QPdfDocument(self)
        self._doc.load(str(self.pdf_path))
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)

        # Barre d'outils supérieure
        bar = QHBoxLayout()
        btn_print_direct = QPushButton("🖨 Impression directe")
        btn_print_direct.clicked.connect(self._print_direct)

        btn_print_dlg = QPushButton("Choisir imprimante...")
        btn_print_dlg.setProperty("secondary", True)
        btn_print_dlg.clicked.connect(self._print_with_dialog)

        btn_zoom_in = QPushButton("Zoom +")
        btn_zoom_in.setProperty("secondary", True)
        btn_zoom_in.clicked.connect(lambda: self._adjust_zoom(1.2))

        btn_zoom_out = QPushButton("Zoom -")
        btn_zoom_out.setProperty("secondary", True)
        btn_zoom_out.clicked.connect(lambda: self._adjust_zoom(1 / 1.2))

        btn_open_ext = QPushButton("Ouvrir PDF")
        btn_open_ext.setProperty("secondary", True)
        btn_open_ext.clicked.connect(self._open_external)

        btn_close = QPushButton("Fermer")
        btn_close.setProperty("secondary", True)
        btn_close.clicked.connect(self.accept)

        bar.addWidget(btn_print_direct)
        bar.addWidget(btn_print_dlg)
        bar.addWidget(btn_zoom_out)
        bar.addWidget(btn_zoom_in)
        bar.addStretch()
        bar.addWidget(btn_open_ext)
        bar.addWidget(btn_close)
        root.addLayout(bar)

        # Visionneuse PDF native PySide6
        self.view = QPdfView(self)
        self.view.setDocument(self._doc)
        self.view.setPageMode(QPdfView.PageMode.MultiPage)
        self.view.setZoomMode(QPdfView.ZoomMode.FitToWidth)
        root.addWidget(self.view, 1)

        self.lbl_info = QLabel(f"Fichier : {self.pdf_path}  |  Pages : {self._doc.pageCount()}")
        root.addWidget(self.lbl_info)

    def _adjust_zoom(self, factor: float) -> None:
        self.view.setZoomMode(QPdfView.ZoomMode.Custom)
        self.view.setZoomFactor(max(0.4, min(3.0, self.view.zoomFactor() * factor)))

    def _print_direct(self) -> None:
        """Impression directe en 1 clic sur l'imprimante Windows par défaut."""
        try:
            printer = QPrinter(QPrinter.PrinterMode.HighResolution)
            imprimer_pdf_sur_printer(self.pdf_path, printer)
            QMessageBox.information(
                self,
                "Impression envoyée",
                f"Document envoyé à l'imprimante : {printer.printerName() or 'Imprimante par défaut'}.",
            )
        except Exception as exc:
            QMessageBox.critical(self, "Erreur d'impression", str(exc))

    def _print_with_dialog(self) -> None:
        """Ouvre la boîte de dialogue d'impression Windows standard."""
        printer = QPrinter(QPrinter.PrinterMode.HighResolution)
        dlg = QPrintDialog(printer, self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            try:
                imprimer_pdf_sur_printer(self.pdf_path, printer)
            except Exception as exc:
                QMessageBox.critical(self, "Erreur d'impression", str(exc))

    def _open_external(self) -> None:
        if os.name == "nt" and self.pdf_path.exists():
            os.startfile(str(self.pdf_path))  # type: ignore[attr-defined]
