# -*- coding: utf-8 -*-
"""
ui/dialog_pieces_photos.py — Dialogues Galerie Photos terrain & Pièces Consommées Atelier (RG-32).
"""

from __future__ import annotations

import os
import uuid
from decimal import Decimal
from pathlib import Path
from typing import List, Optional, Tuple

from PIL import Image, ImageOps
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage, QPixmap, QResizeEvent
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from models import SAVPieceConsommee, SAVPieceJointe, SAVReclamation, TypePieceJointe, format_tnd, to_decimal, to_tnd
from sav_database import SAVDatabase


IMAGE_TYPES = {
    TypePieceJointe.PHOTO_DEFAUT,
    TypePieceJointe.PHOTO_RECEPTION,
    TypePieceJointe.PHOTO_APRES,
    TypePieceJointe.SIGNATURE_CLIENT,
    TypePieceJointe.PREUVE_ACHAT,
}


def resolve_piece_jointe_path(raw_path: str, media_dir: Optional[Path] = None) -> Optional[Path]:
    """
    Résout le chemin disque d'une pièce jointe même si enregistré en chemin relatif
    (ex: depuis `mobile_api.py` lancé avec un autre répertoire courant) ou déplacé dans `media/`.
    """
    raw = (raw_path or "").strip()
    if not raw:
        return None

    direct = Path(raw)
    try:
        if direct.is_file():
            return direct.resolve()
    except OSError:
        pass

    norm = raw.replace("\\", "/")
    p_norm = Path(norm)
    try:
        if p_norm.is_file():
            return p_norm.resolve()
    except OSError:
        pass

    project_root = Path(__file__).resolve().parent.parent
    candidates: List[Path] = []
    if media_dir is not None:
        m = Path(media_dir).resolve()
        candidates.extend([
            m / p_norm,
            m.parent / p_norm,
            m / "photos" / p_norm.name,
            m / "signatures" / p_norm.name,
            m / p_norm.name,
        ])
    candidates.extend([
        project_root / p_norm,
        project_root / "media" / p_norm,
        project_root / "media" / "photos" / p_norm.name,
        project_root / "media" / "signatures" / p_norm.name,
        Path.cwd() / p_norm,
        Path.cwd() / "media" / "photos" / p_norm.name,
        Path.cwd() / "media" / "signatures" / p_norm.name,
    ])
    for cand in candidates:
        try:
            if cand.is_file():
                return cand.resolve()
        except OSError:
            continue
    return None


def load_qpixmap_reliable(path: Path, *, white_bg: bool = False) -> Tuple[Optional[QPixmap], str]:
    """
    Charge une image de façon 100 % fiable via Pillow (redressement EXIF, tous formats JPEG/PNG/WEBP/BMP,
    composition sur fond blanc pour les PNG transparents comme les signatures, stride aligné RGB888),
    avec repli natif sur `QPixmap`.
    Retourne `(QPixmap | None, infos_dimensions)`.
    """
    try:
        with Image.open(path) as im:
            transposed = ImageOps.exif_transpose(im)
            if transposed is not None:
                im = transposed
            has_alpha = im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info)
            if has_alpha or white_bg:
                rgba = im.convert("RGBA")
                bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
                bg.alpha_composite(rgba)
                rgb = bg.convert("RGB")
            else:
                rgb = im.convert("RGB")
            w, h = rgb.size
            raw_bytes = rgb.tobytes("raw", "RGB")
            qimg = QImage(raw_bytes, w, h, w * 3, QImage.Format.Format_RGB888).copy()
            pix = QPixmap.fromImage(qimg)
            if not pix.isNull():
                return pix, f"{w} × {h} px"
    except Exception:
        pass

    pix = QPixmap(str(path))
    if not pix.isNull():
        return pix, f"{pix.width()} × {pix.height()} px"
    return None, ""


class DialogGaleriePhotos(QDialog):
    """Visionneuse robuste des photos terrain et signatures archivées pour un dossier SAV."""

    def __init__(
        self,
        reclamation: SAVReclamation,
        parent: Optional[QWidget] = None,
        db: Optional[SAVDatabase] = None,
        utilisateur: str = "desktop",
    ) -> None:
        super().__init__(parent)
        self.db = db
        self.reclamation = reclamation
        self.utilisateur = utilisateur
        self._media_dir: Optional[Path] = db.media_dir if db is not None else None
        self._items: List[Tuple[SAVPieceJointe, Optional[Path]]] = []
        self._current_pixmap: Optional[QPixmap] = None
        self._current_resolved: Optional[Path] = None

        self.setWindowTitle(f"Galerie Photos — {reclamation.numero_dossier}")
        self.resize(900, 620)

        root = QVBoxLayout(self)

        hl = QHBoxLayout()
        self.list_photos = QListWidget()
        self.list_photos.setFixedWidth(270)
        self.list_photos.currentRowChanged.connect(self._show_photo)

        vl_right = QVBoxLayout()
        self.lbl_preview = QLabel("Sélectionnez une image")
        self.lbl_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_preview.setMinimumSize(420, 360)
        self.lbl_preview.setWordWrap(True)
        self.lbl_preview.setStyleSheet(
            "background: #1E293B; color: #F8FAFC; border-radius: 8px; padding: 10px;"
        )
        vl_right.addWidget(self.lbl_preview, 1)

        self.lbl_meta = QLabel("")
        self.lbl_meta.setWordWrap(True)
        self.lbl_meta.setStyleSheet("color: #64748B; font-size: 9pt;")
        vl_right.addWidget(self.lbl_meta)

        hl.addWidget(self.list_photos)
        hl.addLayout(vl_right, 1)
        root.addLayout(hl, 1)

        hl_btn = QHBoxLayout()
        self.btn_add_photo = QPushButton("➕ Ajouter photo")
        self.btn_add_photo.setProperty("secondary", True)
        self.btn_add_photo.setVisible(self.db is not None and self.reclamation.id_reclamation is not None)
        self.btn_add_photo.clicked.connect(self._add_photos)
        hl_btn.addWidget(self.btn_add_photo)

        self.btn_open_img = QPushButton("🔍 Ouvrir l'image")
        self.btn_open_img.setProperty("secondary", True)
        self.btn_open_img.clicked.connect(self._open_current_image)
        hl_btn.addWidget(self.btn_open_img)

        self.btn_open_dir = QPushButton("📂 Ouvrir le dossier sur le PC")
        self.btn_open_dir.setProperty("secondary", True)
        self.btn_open_dir.clicked.connect(self._open_folder)
        hl_btn.addWidget(self.btn_open_dir)

        hl_btn.addStretch()
        btn_close = QPushButton("Fermer")
        btn_close.clicked.connect(self.accept)
        hl_btn.addWidget(btn_close)
        root.addLayout(hl_btn)

        self._reload_list()

    def _reload_list(self, select_row: int = 0) -> None:
        if self.db is not None and self.reclamation.id_reclamation is not None:
            fresh = self.db.get_reclamation(self.reclamation.id_reclamation)
            if fresh is not None:
                self.reclamation = fresh

        self._items = [
            (p, resolve_piece_jointe_path(p.chemin_fichier, media_dir=self._media_dir))
            for p in self.reclamation.pieces_jointes
            if p.type_piece in IMAGE_TYPES
        ]
        self.list_photos.blockSignals(True)
        self.list_photos.clear()
        for pj, resolved in self._items:
            prefix = "" if resolved is not None else "⚠ "
            it = QListWidgetItem(f"{prefix}[{pj.type_piece.value}] {pj.nom_original}")
            it.setData(Qt.ItemDataRole.UserRole, str(resolved) if resolved else pj.chemin_fichier)
            self.list_photos.addItem(it)
        self.list_photos.blockSignals(False)

        if not self._items:
            self._current_pixmap = None
            self._current_resolved = None
            self.lbl_preview.setPixmap(QPixmap())
            self.lbl_preview.setText("Aucune photo ou signature n'est encore archivée pour ce dossier.")
            self.lbl_meta.setText("")
            self.btn_open_img.setEnabled(False)
            self.btn_open_dir.setEnabled(False)
            return

        target = max(0, min(select_row, len(self._items) - 1))
        self.list_photos.setCurrentRow(target)
        self._show_photo(target)

    def _render_current_pixmap(self) -> None:
        if self._current_pixmap is None or self._current_pixmap.isNull():
            return
        max_w = max(400, self.lbl_preview.width() - 20)
        max_h = max(320, self.lbl_preview.height() - 20)
        scaled = self._current_pixmap.scaled(
            max_w,
            max_h,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        self.lbl_preview.setPixmap(scaled)

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._render_current_pixmap()

    def _show_photo(self, row: int) -> None:
        if row < 0 or row >= len(self._items):
            return
        pj, resolved = self._items[row]
        self._current_resolved = resolved
        if resolved is None:
            self._current_pixmap = None
            self.lbl_preview.setPixmap(QPixmap())
            self.lbl_preview.setText(
                f"⚠ Fichier image introuvable sur disque :\n{pj.chemin_fichier}\n\n"
                "Vérifiez que le serveur mobile et le poste desktop pointent vers le même dossier « media »."
            )
            self.lbl_meta.setText(f"Type : {pj.type_piece.value} | Ajouté par : {pj.ajoute_par}")
            self.btn_open_img.setEnabled(False)
            self.btn_open_dir.setEnabled(False)
            return

        is_sig = pj.type_piece == TypePieceJointe.SIGNATURE_CLIENT
        pix, dims = load_qpixmap_reliable(resolved, white_bg=is_sig)
        if pix is None or pix.isNull():
            self._current_pixmap = None
            self.lbl_preview.setPixmap(QPixmap())
            self.lbl_preview.setText(f"Impossible de décoder l'image :\n{resolved}")
            self.lbl_meta.setText(f"Fichier : {resolved}")
            self.btn_open_img.setEnabled(True)
            self.btn_open_dir.setEnabled(True)
            return

        self._current_pixmap = pix
        self._render_current_pixmap()
        size_kb = resolved.stat().st_size / 1024.0
        dt_txt = pj.date_ajout.strftime("%d/%m/%Y %H:%M") if pj.date_ajout else "-"
        self.lbl_meta.setText(
            f"{pj.nom_original}  |  {dims}  |  {size_kb:.1f} Ko  |  {dt_txt} ({pj.ajoute_par})\n{resolved}"
        )
        self.btn_open_img.setEnabled(True)
        self.btn_open_dir.setEnabled(True)

    def _add_photos(self) -> None:
        if self.db is None or self.reclamation.id_reclamation is None:
            return
        files, _ = QFileDialog.getOpenFileNames(
            self,
            "Ajouter des photos au dossier SAV",
            "",
            "Images (*.jpg *.jpeg *.png *.webp *.bmp)",
        )
        if not files:
            return
        photos_dir = self.db.media_dir / "photos"
        photos_dir.mkdir(parents=True, exist_ok=True)
        added = 0
        for f in files:
            src_p = Path(f)
            dest = photos_dir / f"rec_{self.reclamation.id_reclamation}_{uuid.uuid4().hex[:8]}.jpg"
            try:
                with Image.open(src_p) as im:
                    transposed = ImageOps.exif_transpose(im)
                    if transposed is not None:
                        im = transposed
                    if im.mode != "RGB":
                        im = im.convert("RGB")
                    im.thumbnail((1920, 1920), Image.Resampling.LANCZOS)
                    im.save(dest, format="JPEG", quality=82, optimize=True)
                self.db.ajouter_piece_jointe(
                    SAVPieceJointe(
                        id_reclamation=self.reclamation.id_reclamation,
                        type_piece=TypePieceJointe.PHOTO_DEFAUT,
                        chemin_fichier=str(dest.resolve()),
                        nom_original=src_p.name,
                        ajoute_par=self.utilisateur,
                    )
                )
                added += 1
            except Exception as exc:
                dest.unlink(missing_ok=True)
                QMessageBox.warning(self, "Image ignorée", f"Impossible d'importer {src_p.name} : {exc}")
        if added:
            self._reload_list(select_row=len(self._items) + added - 1)

    def _open_current_image(self) -> None:
        if self._current_resolved is None or not self._current_resolved.is_file():
            return
        if os.name == "nt":
            os.startfile(str(self._current_resolved))  # type: ignore[attr-defined]

    def _open_folder(self) -> None:
        target = self._current_resolved
        if target is None:
            target = next((r for _, r in self._items if r is not None), None)
        if target is None:
            return
        folder = str(target.resolve().parent)
        if os.name == "nt":
            os.startfile(folder)  # type: ignore[attr-defined]


class DialogPiecesAtelier(QDialog):
    """Saisie et suivi des pièces détachées consommées en atelier (alimente l'export stock RG-32)."""

    def __init__(
        self,
        db: SAVDatabase,
        reclamation: SAVReclamation,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.db = db
        self.reclamation = reclamation
        self.setWindowTitle(f"Pièces Consommées Atelier — {reclamation.numero_dossier}")
        self.resize(780, 500)

        root = QVBoxLayout(self)

        form = QFormLayout()
        self.cmb_ligne = QComboBox()
        for lig in reclamation.lignes:
            if lig.id_ligne is not None:
                self.cmb_ligne.addItem(f"#{lig.id_ligne} — {lig.designation}", lig.id_ligne)

        self.cmb_agent = QComboBox()
        agents = self.db.lister_agents()
        for ag in agents:
            self.cmb_agent.addItem(f"{ag.nom_complet} [{ag.profil_technicien}]", ag.id_agent)
        if reclamation.id_agent_atelier:
            idx = self.cmb_agent.findData(reclamation.id_agent_atelier)
            if idx >= 0:
                self.cmb_agent.setCurrentIndex(idx)

        self.txt_code = QLineEdit()
        self.txt_code.setPlaceholderText("Code pièce Polysoft (optionnel)")
        self.txt_desig = QLineEdit()
        self.txt_desig.setPlaceholderText("Désignation de la pièce * (ex: Mécanisme relax, Tissu, Vérin)")
        self.txt_qte = QLineEdit("1")
        self.txt_cout = QLineEdit("0.000")

        hl_num = QHBoxLayout()
        hl_num.addWidget(QLabel("Qté :"))
        hl_num.addWidget(self.txt_qte)
        hl_num.addWidget(QLabel("Coût unitaire (TND) :"))
        hl_num.addWidget(self.txt_cout)

        btn_add = QPushButton("+ Enregistrer sortie pièce atelier")
        btn_add.clicked.connect(self._add_piece)

        form.addRow("Article du dossier :", self.cmb_ligne)
        form.addRow("Technicien atelier :", self.cmb_agent)
        form.addRow("Code pièce ERP :", self.txt_code)
        form.addRow("Désignation * :", self.txt_desig)
        form.addRow("Quantité / Coût :", hl_num)
        form.addRow("", btn_add)
        root.addLayout(form)

        self.tbl = QTableWidget(0, 6)
        self.tbl.setHorizontalHeaderLabels(["Date", "Code ERP", "Désignation", "Qté", "Coût Unit.", "Technicien"])
        self.tbl.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.tbl.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        root.addWidget(self.tbl, 1)

        hl_foot = QHBoxLayout()
        self.lbl_total = QLabel("Total pièces : 0,000 TND")
        self.lbl_total.setStyleSheet("font-weight: 700;")
        btn_close = QPushButton("Fermer")
        btn_close.clicked.connect(self.accept)
        hl_foot.addWidget(self.lbl_total)
        hl_foot.addStretch()
        hl_foot.addWidget(btn_close)
        root.addLayout(hl_foot)

        self._load_pieces()

    def _load_pieces(self) -> None:
        if self.reclamation.id_reclamation is None:
            return
        rows = self.db.lister_pieces_consommees(id_reclamation=self.reclamation.id_reclamation)
        self.tbl.setRowCount(len(rows))
        total = Decimal("0.000")
        for i, r in enumerate(rows):
            qte = to_decimal(r["quantite"], "0.001")
            cout = to_tnd(r["cout_unitaire"])
            total = to_tnd(total + qte * cout)
            self.tbl.setItem(i, 0, QTableWidgetItem(str(r["date_sortie"])[:16]))
            self.tbl.setItem(i, 1, QTableWidgetItem(str(r.get("code_piece_erp") or "-")))
            self.tbl.setItem(i, 2, QTableWidgetItem(str(r["designation"])))
            self.tbl.setItem(i, 3, QTableWidgetItem(str(qte)))
            self.tbl.setItem(i, 4, QTableWidgetItem(format_tnd(cout)))
            self.tbl.setItem(i, 5, QTableWidgetItem(str(r.get("nom_agent") or "-")))
        self.lbl_total.setText(f"Total pièces consommées ({len(rows)}) : {format_tnd(total)}")

    def _add_piece(self) -> None:
        if self.reclamation.id_reclamation is None:
            return
        desig = self.txt_desig.text().strip()
        if not desig:
            QMessageBox.warning(self, "Validation", "La désignation de la pièce est obligatoire.")
            return
        id_ligne = self.cmb_ligne.currentData()
        id_agent = self.cmb_agent.currentData()
        if id_ligne is None or id_agent is None:
            QMessageBox.warning(self, "Validation", "Sélectionnez un article et un technicien atelier.")
            return
        try:
            qte = to_decimal(self.txt_qte.text().strip(), "0.001")
            cout = to_tnd(self.txt_cout.text().strip())
            self.db.enregistrer_piece_consommee(
                SAVPieceConsommee(
                    id_reclamation=self.reclamation.id_reclamation,
                    id_ligne=int(id_ligne),
                    code_piece_erp=self.txt_code.text().strip() or None,
                    designation=desig,
                    quantite=qte,
                    cout_unitaire=cout,
                    id_agent=int(id_agent),
                )
            )
            self.txt_code.clear()
            self.txt_desig.clear()
            self.txt_qte.setText("1")
            self.txt_cout.setText("0.000")
            self._load_pieces()
        except Exception as exc:
            QMessageBox.warning(self, "Erreur saisie pièce", str(exc))
