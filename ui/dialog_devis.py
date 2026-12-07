# -*- coding: utf-8 -*-
"""
ui/dialog_devis.py — Gestion des Devis versionnés (RG-27), calculs TND (RG-28) et Règlements (RG-29).
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import List, Optional

from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from docs_generator import generer_document_pdf
from models import (
    ModeReglement,
    SAVDocument,
    SAVLigneChiffrage,
    SAVReclamation,
    SAVReglement,
    TypeDocument,
    TypePrestation,
    ZERO_TND,
    format_tnd,
    to_decimal,
    to_tnd,
)
from sav_database import SAVDatabase, WorkflowError
from ui.dialog_pdf_preview import DialogApercuImpressionPDF


class DialogDevisReglements(QDialog):
    """Fenêtre de création de devis SAV TND (3 décimales) et d'enregistrement des règlements."""

    def __init__(
        self,
        db: SAVDatabase,
        reclamation: SAVReclamation,
        utilisateur: str,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.db = db
        self.reclamation = reclamation
        self.utilisateur = utilisateur
        self._lignes: List[SAVLigneChiffrage] = []

        self.setWindowTitle(f"Devis & Règlements — {reclamation.numero_dossier}")
        self.resize(760, 560)
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)

        # Ajout ligne chiffrage
        form = QFormLayout()
        self.cmb_type = QComboBox()
        for tp in TypePrestation:
            self.cmb_type.addItem(tp.value, tp)
        self.txt_des = QLineEdit()
        self.txt_des.setPlaceholderText("Désignation pièce / main-d'œuvre")
        self.txt_qte = QLineEdit("1.000")
        self.txt_pu = QLineEdit("0.000")
        taux_fodec_def = self.db.get_taux_fodec_dossier()
        self.txt_fodec = QLineEdit(str(taux_fodec_def))
        self.txt_tva = QLineEdit("19.00")
        self.txt_timbre = QLineEdit("1.000")
        btn_add = QPushButton("+ Ajouter ligne")
        btn_add.clicked.connect(self._add_ligne)

        form.addRow("Prestation :", self.cmb_type)
        form.addRow("Désignation :", self.txt_des)
        form.addRow("Quantité :", self.txt_qte)
        form.addRow("Prix Unitaire HT (TND) :", self.txt_pu)
        form.addRow("FODEC (%) :", self.txt_fodec)
        form.addRow("TVA (%) :", self.txt_tva)
        form.addRow("Droit de timbre (TND) :", self.txt_timbre)
        form.addRow("", btn_add)
        root.addLayout(form)

        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["Type", "Désignation", "Qté", "PU HT", "TTC"])
        root.addWidget(self.table, 1)

        self.lbl_totaux = QLabel("Total TTC : 0,000 TND")
        root.addWidget(self.lbl_totaux)

        # Actions Devis & Règlement rapide
        hl = QHBoxLayout()
        self.btn_emit = QPushButton("Émettre Devis (DEV-SAV-)")
        self.btn_emit.clicked.connect(self._emit_devis)
        if self.reclamation.id_reclamation is not None:
            has_devis = any(d.type_document == TypeDocument.DEVIS_SAV for d in self.reclamation.documents)
            ok_devis, msg_devis = self.db.peut_creer_document(
                self.reclamation.id_reclamation, TypeDocument.DEVIS_SAV, pour_revision=has_devis
            )
            if not ok_devis:
                self.btn_emit.setEnabled(False)
                self.btn_emit.setToolTip(msg_devis)
        self.txt_reg_montant = QLineEdit("0.000")
        self.cmb_mode_reg = QComboBox()
        for m in ModeReglement:
            self.cmb_mode_reg.addItem(m.value, m)
        btn_reg = QPushButton("Encaisser règlement")
        btn_reg.setProperty("secondary", True)
        btn_reg.clicked.connect(self._encaisser)

        hl.addWidget(self.btn_emit)
        hl.addWidget(self.txt_reg_montant)
        hl.addWidget(self.cmb_mode_reg)
        hl.addWidget(btn_reg)
        root.addLayout(hl)

    def _add_ligne(self) -> None:
        try:
            ligne = SAVLigneChiffrage(
                type_prestation=TypePrestation(self.cmb_type.currentData()),
                designation_prestation=self.txt_des.text(),
                quantite=to_decimal(self.txt_qte.text(), "0.001"),
                prix_unitaire_ht=to_tnd(self.txt_pu.text()),
                taux_fodec=to_decimal(self.txt_fodec.text(), "0.01"),
                taux_tva=to_decimal(self.txt_tva.text(), "0.01"),
            )
        except ValueError as exc:
            QMessageBox.warning(self, "Saisie invalide", str(exc))
            return

        self._lignes.append(ligne)
        row = self.table.rowCount()
        self.table.insertRow(row)
        self.table.setItem(row, 0, QTableWidgetItem(ligne.type_prestation.value))
        self.table.setItem(row, 1, QTableWidgetItem(ligne.designation_prestation))
        self.table.setItem(row, 2, QTableWidgetItem(str(ligne.quantite)))
        self.table.setItem(row, 3, QTableWidgetItem(format_tnd(ligne.prix_unitaire_ht)))
        self.table.setItem(row, 4, QTableWidgetItem(format_tnd(ligne.montant_ttc)))

        timbre = to_tnd(self.txt_timbre.text())
        total_ttc = to_tnd(sum((l.montant_ttc for l in self._lignes), ZERO_TND) + timbre)
        self.lbl_totaux.setText(f"Total TTC (timbre inclus) : {format_tnd(total_ttc)}")
        self.txt_reg_montant.setText(str(total_ttc))

    def _emit_devis(self) -> None:
        if not self._lignes or self.reclamation.id_reclamation is None:
            QMessageBox.warning(self, "Validation", "Ajoutez au moins une ligne au devis.")
            return
        timbre = to_tnd(self.txt_timbre.text())
        existing_devis = [d for d in self.reclamation.documents if d.type_document == TypeDocument.DEVIS_SAV]
        try:
            if existing_devis and existing_devis[-1].id_document:
                doc = self.db.creer_nouvelle_version_devis(
                    id_document_precedent=existing_devis[-1].id_document,
                    nouvelles_lignes=self._lignes,
                    utilisateur=self.utilisateur,
                    droit_timbre=timbre,
                )
            else:
                doc = self.db.creer_document(
                    SAVDocument(
                        id_reclamation=self.reclamation.id_reclamation,
                        type_document=TypeDocument.DEVIS_SAV,
                        numero_document="",
                        date_validite=date.today() + timedelta(days=30),
                        droit_timbre=timbre,
                        lignes=self._lignes,
                    ),
                    utilisateur=self.utilisateur,
                )
        except (WorkflowError, ValueError) as exc:
            QMessageBox.warning(self, "Émission impossible", str(exc))
            return
        self.reclamation = self.db.get_reclamation(self.reclamation.id_reclamation) or self.reclamation
        out_path = self.db.media_dir / "pdfs" / f"{doc.numero_document}.pdf"
        nom_soc = self.db.get_nom_societe_polysoft()
        entete = self.db.get_entete_polysoft(self.reclamation.magasin_bc_erp)
        generer_document_pdf(self.reclamation, doc, out_path, nom_societe=nom_soc, entete_lignes=entete or None)
        self.db.maj_chemin_pdf_document(doc.id_document, str(out_path))  # type: ignore[arg-type]
        DialogApercuImpressionPDF(out_path, titre=f"Devis SAV {doc.numero_document}", parent=self).exec()

    def _encaisser(self) -> None:
        devis = [d for d in self.reclamation.documents if d.type_document == TypeDocument.DEVIS_SAV and d.id_document]
        if not devis:
            QMessageBox.warning(self, "Règlement", "Émettez d'abord un devis.")
            return
        try:
            montant = to_tnd(self.txt_reg_montant.text())
            statut = self.db.enregistrer_reglement(
                SAVReglement(
                    id_document=devis[-1].id_document,  # type: ignore[arg-type]
                    montant=montant,
                    mode_reglement=ModeReglement(self.cmb_mode_reg.currentData()),
                    encaisse_par=self.utilisateur,
                )
            )
            QMessageBox.information(self, "Règlement enregistré", f"Nouveau statut règlement : {statut.value}")
        except ValueError as exc:
            QMessageBox.warning(self, "Erreur", str(exc))
