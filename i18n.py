# -*- coding: utf-8 -*-
"""
i18n.py — Internationalisation Français / Arabe (FR / AR) + support RTL.

Centralise les traductions pour :
  - L'interface Desktop PySide6 (`sav_main.py`, fenêtres & tableaux).
  - Les statuts de dossiers, types de documents, garanties et constats rapides.
  - Les notifications système Windows côté serveur (`windows_notifications.py`).
  - Les titres et libellés des documents PDF (`docs_generator.py`).
"""

from __future__ import annotations

from typing import Dict, Optional

LANGUES_SUPPORTEES = ("fr", "ar")
_CURRENT_LANG: str = "fr"


def get_langue() -> str:
    """Retourne la langue active de l'interface (`'fr'` ou `'ar'`)."""
    return _CURRENT_LANG


def set_langue(lang: str) -> str:
    """Définit la langue active (`'fr'` ou `'ar'`)."""
    global _CURRENT_LANG
    norm = (lang or "fr").strip().lower()
    _CURRENT_LANG = norm if norm in LANGUES_SUPPORTEES else "fr"
    return _CURRENT_LANG


def is_rtl(lang: Optional[str] = None) -> bool:
    """Indique si la langue demandée s'écrit de droite à gauche (RTL)."""
    return (lang or _CURRENT_LANG) == "ar"


TRANSLATIONS: Dict[str, Dict[str, str]] = {
    "fr": {
        "app.title": "Module SAV Professionnel",
        "login.title": "Connexion — Module SAV",
        "login.user": "Identifiant :",
        "login.user_ph": "Identifiant (ex: admin)",
        "login.pass": "Mot de passe :",
        "login.btn": "Se connecter",
        "login.err_title": "Échec connexion",
        "login.err_msg": "Identifiant ou mot de passe incorrect.",
        "tab.dossiers": "Dossiers SAV",
        "tab.planning": "Planning & Tournées",
        "tab.kpi": "Tableau de Bord KPI",
        "tab.pilotage": "Pilotage & Fournisseurs",
        "btn.fast": "⚡ Saisie rapide",
        "btn.new": "+ Nouvelle réclamation",
        "btn.config": "⚙ Configuration",
        "btn.wizard": "➡ Ouvrir le Wizard du dossier (Statut, Technicien, RDV, Devis, PDF)",
        "btn.voir_alertes": "Voir les alertes",
        "btn.export": "⬇ Exporter",
        "btn.export_excel": "📤 Exporter Excel / CSV",
        "btn.lang": "عربي / FR",
        "search.placeholder": "Rechercher par n° dossier, n° BC, client ou téléphone...",
        "filter.all_status": "Tous les statuts",
        "filter.all_techs": "Tous techniciens",
        "filter.all_modes": "Tous modes",
        "filter.mode_usine": "Retour usine",
        "filter.mode_domicile": "Visite domicile",
        "filter.all_garanties": "Toutes garanties",
        "filter.gar_sous": "Sous garantie",
        "filter.gar_payant": "Payant (HG / Externe)",
        "filter.period": "Période :",
        "filter.reset_tooltip": "Réinitialiser tous les filtres",
        "page.per_page": "{n} / page",
        "page.prev": "◀ Préc.",
        "page.next": "Suiv. ▶",
        "page.zero": "0 dossier",
        "page.range": "{start}–{end} / {total} (Page {page}/{pages})",
        "mobile.checking": "⚪ Serveur Mobile : vérification...",
        "mobile.starting": "🟡 Démarrage du Serveur Mobile...",
        "mobile.auto_starting": "🟡 Démarrage automatique du Serveur Mobile...",
        "mobile.ok_ts": "🟢 Serveur Mobile OK  ·  Tailscale : {url}",
        "mobile.ok_local": "🟢 Serveur Mobile OK (Local : http://127.0.0.1:8000)",
        "mobile.stopped": "🔴 Serveur Mobile arrêté (127.0.0.1:8000)",
        "mobile.btn_start": "▶ Démarrer serveur",
        "mobile.btn_copy": "📋 Copier lien Web Techniciens",
        "mobile.copied": "Lien copié : {url}",
        "cell.unassigned": "Non affecté",
        "cell.dom_prefix": "Dom",
        "cell.usine_prefix": "Usine",
        "cell.garantie": "Garantie",
        "cell.payant": "Payant",
        "col.dossier": "N° Dossier",
        "col.bc": "N° BC",
        "col.date": "Date",
        "col.client": "Client",
        "col.tel": "Téléphone",
        "col.tech": "Technicien",
        "col.mode": "Mode",
        "col.garantie": "Garantie",
        "col.statut": "Statut",
        "col.priorite": "Priorité",
        "alert.banner_prefix": "alerte(s) SAV",
        "notif.title_prefix": "SAV",
        "notif.alert_word": "alerte(s)",
        "notif.critical_word": "critique",
        "notif.more": "… et {n} autre(s) alerte(s).",
        "doc.FICHE_PRISE_EN_CHARGE": "ACCUSÉ DE PRISE EN CHARGE SAV",
        "doc.BON_ENLEVEMENT": "BON D'ENLÈVEMENT SAV",
        "doc.BON_RETOUR": "BON DE RETOUR POUR RÉPARATION",
        "doc.DEVIS_SAV": "DEVIS DE RÉPARATION SAV",
        "doc.BL_REPARATION": "BON DE LIVRAISON DE RÉPARATION",
        "doc.FICHE_VISITE": "FICHE DE VISITE À DOMICILE",
        "gar.SOUS_GARANTIE": "Sous garantie",
        "gar.HORS_GARANTIE": "Hors garantie",
        "gar.EXTERNE_PAYANT": "Externe (Payant)",
    },
    "ar": {
        "app.title": "وحدة خدمة ما بعد البيع (SAV)",
        "login.title": "تسجيل الدخول — خدمة ما بعد البيع",
        "login.user": "اسم المستخدم :",
        "login.user_ph": "اسم المستخدم (مثال: admin)",
        "login.pass": "كلمة المرور :",
        "login.btn": "دخول",
        "login.err_title": "فشل الدخول",
        "login.err_msg": "اسم المستخدم أو كلمة المرور غير صحيحة.",
        "tab.dossiers": "ملفات الصيانة",
        "tab.planning": "الجدولة والجولات",
        "tab.kpi": "لوحة المؤشرات",
        "tab.pilotage": "المتابعة والموردون",
        "btn.fast": "⚡ إدخال سريع",
        "btn.new": "+ شكوى جديدة",
        "btn.config": "⚙ الإعدادات",
        "btn.wizard": "➡ فتح معالج الملف (الحالة، الفني، الموعد، الفاتورة، PDF)",
        "btn.voir_alertes": "عرض التنبيهات",
        "btn.export": "⬇ تصدير",
        "btn.export_excel": "📤 تصدير Excel / CSV",
        "btn.lang": "FR / عربي",
        "search.placeholder": "بحث برقم الملف أو رقم الطلبية أو الحريف أو الهاتف...",
        "filter.all_status": "كل الحالات",
        "filter.all_techs": "كل الفنيين",
        "filter.all_modes": "كل الطرق",
        "filter.mode_usine": "إرجاع للمصنع",
        "filter.mode_domicile": "زيارة منزلية",
        "filter.all_garanties": "كل الضمانات",
        "filter.gar_sous": "تحت الضمان",
        "filter.gar_payant": "بمقابل (خارج الضمان / خارجي)",
        "filter.period": "الفترة :",
        "filter.reset_tooltip": "إعادة تعيين كل الفلاتر",
        "page.per_page": "{n} / صفحة",
        "page.prev": "◀ السابق",
        "page.next": "التالي ▶",
        "page.zero": "0 ملف",
        "page.range": "{start}–{end} / {total} (صفحة {page}/{pages})",
        "mobile.checking": "⚪ خادم الهاتف : جارٍ التحقق...",
        "mobile.starting": "🟡 جارٍ تشغيل خادم الهاتف...",
        "mobile.auto_starting": "🟡 تشغيل تلقائي لخادم الهاتف...",
        "mobile.ok_ts": "🟢 خادم الهاتف متصل  ·  Tailscale : {url}",
        "mobile.ok_local": "🟢 خادم الهاتف متصل (محلي : http://127.0.0.1:8000)",
        "mobile.stopped": "🔴 خادم الهاتف متوقف (127.0.0.1:8000)",
        "mobile.btn_start": "▶ تشغيل الخادم",
        "mobile.btn_copy": "📋 نسخ رابط ويب الفنيين",
        "mobile.copied": "تم نسخ الرابط : {url}",
        "cell.unassigned": "غير معين",
        "cell.dom_prefix": "منزل",
        "cell.usine_prefix": "مصنع",
        "cell.garantie": "ضمان",
        "cell.payant": "بمقابل",
        "col.dossier": "رقم الملف",
        "col.bc": "رقم الطلبية",
        "col.date": "التاريخ",
        "col.client": "الحريف",
        "col.tel": "الهاتف",
        "col.tech": "الفني",
        "col.mode": "الطريقة",
        "col.garantie": "الضمان",
        "col.statut": "الحالة",
        "col.priorite": "الأولوية",
        "alert.banner_prefix": "تنبيه(ات) SAV",
        "notif.title_prefix": "خدمة ما بعد البيع",
        "notif.alert_word": "تنبيه(ات)",
        "notif.critical_word": "حرج",
        "notif.more": "… و {n} تنبيه(ات) أخرى.",
        "doc.FICHE_PRISE_EN_CHARGE": "وصل استلام طلب صيانة",
        "doc.BON_ENLEVEMENT": "وصل رفع ونقل للصيانة",
        "doc.BON_RETOUR": "وصل إرجاع للإصلاح",
        "doc.DEVIS_SAV": "عرض أسعار إصلاح",
        "doc.BL_REPARATION": "وصل تسليم بعد الإصلاح",
        "doc.FICHE_VISITE": "بطاقة زيارة منزلية",
        "gar.SOUS_GARANTIE": "تحت الضمان",
        "gar.HORS_GARANTIE": "خارج الضمان",
        "gar.EXTERNE_PAYANT": "خارجي (بمقابل)",
    },
}

STATUTS_AR: Dict[str, str] = {
    "OUVERT": "مفتوح",
    "PRISE_EN_CHARGE": "تكفل أولي (في انتظار الجدولة)",
    "RDV_VISITE_PLANIFIE": "موعد زيارة مبرمج",
    "VISITE_EFFECTUEE": "تمت الزيارة",
    "ENLEVEMENT_PLANIFIE": "رفع بالشاحنة مبرمج",
    "BON_RETOUR_EMIS": "وصل إرجاع صادر",
    "RECU_USINE": "مستلم بالمصنع",
    "EN_DIAGNOSTIC": "قيد التشخيص",
    "ATTENTE_ACCORD_DEVIS": "في انتظار موافقة عرض الأسعار",
    "EN_REPARATION": "قيد الإصلاح",
    "ATTENTE_PIECES": "في انتظار قطع الغيار",
    "REPARE": "تم الإصلاح",
    "RDV_LIVRAISON_PLANIFIE": "موعد تسليم مبرمج",
    "RESTITUTION_SANS_REPARATION": "إرجاع دون إصلاح",
    "IRREPARABLE": "غير قابل للإصلاح",
    "CLOTURE_LIVRE": "مغلق ومسلم",
    "ANNULE": "ملغى",
}

CONSTATS_AR: Dict[str, str] = {
    "Réglage effectué sur place": "تم التعديل في عين المكان",
    "Retour atelier indispensable": "الإرجاع إلى الورشة ضروري",
    "Pièce de rechange à commander": "قطعة غيار مطلوبة للطلب",
    "Dommage client / hors garantie": "ضرر من الحريف / خارج الضمان",
    "Pièce défectueuse identifiée": "تم تحديد القطعة المعيبة",
    "Défaut de fabrication confirmé": "عيب تصنيع مؤكد",
    "Défaut d'usage / hors garantie": "سوء استعمال / خارج الضمان",
    "Client absent / inaccessible": "الحريف غائب / تعذر الوصول",
}

ALERTES_AR: Dict[str, str] = {
    "BR_NON_EFFECTUE": "تأخر استلام وصل الإرجاع",
    "ENLEVEMENT_EN_RETARD": "تأخر الرفع بالشاحنة",
    "VISITE_DEPASSEE": "تجاوز موعد الزيارة",
    "DEVIS_EN_ATTENTE": "عرض أسعار في الانتظار",
    "RETARD_REPARATION": "تأخر الإصلاح",
    "RETARD_LIVRAISON": "تأخر التسليم",
    "RESTITUTION_EN_ATTENTE": "إرجاع في الانتظار",
}

MODES_AR: Dict[str, str] = {
    "RETOUR_USINE": "إرجاع للمصنع",
    "VISITE_DOMICILE": "زيارة منزلية",
}

PRIORITES_AR: Dict[str, str] = {
    "BASSE": "منخفضة",
    "NORMALE": "عادية",
    "HAUTE": "عالية",
    "URGENTE": "مستعجلة",
    "VIP": "VIP",
}


def tr(key: str, lang: Optional[str] = None, **kwargs: object) -> str:
    """Traduit une clé UI/document selon `lang` (ou la langue active)."""
    lg = (lang or _CURRENT_LANG).strip().lower()
    table = TRANSLATIONS.get(lg, TRANSLATIONS["fr"])
    val = table.get(key, TRANSLATIONS["fr"].get(key, key))
    return val.format(**kwargs) if kwargs else val


def tr_statut(statut_value: str, lang: Optional[str] = None) -> str:
    """Retourne le libellé arabe d'un statut si `lang == 'ar'`, sinon le code statut."""
    lg = (lang or _CURRENT_LANG).strip().lower()
    if lg == "ar":
        return STATUTS_AR.get(statut_value, statut_value)
    return statut_value


def tr_constat(libelle_fr: str, lang: Optional[str] = None) -> str:
    """Traduit un constat rapide en arabe si `lang == 'ar'`."""
    lg = (lang or _CURRENT_LANG).strip().lower()
    if lg == "ar":
        return CONSTATS_AR.get(libelle_fr, libelle_fr)
    return libelle_fr


def tr_type_alerte(type_alerte: str, lang: Optional[str] = None) -> str:
    """Traduit un code d'alerte SAV en arabe si `lang == 'ar'`."""
    lg = (lang or _CURRENT_LANG).strip().lower()
    if lg == "ar":
        return ALERTES_AR.get(type_alerte, type_alerte)
    return type_alerte


def tr_mode(mode_value: str, lang: Optional[str] = None) -> str:
    """Traduit un mode d'intervention en arabe si `lang == 'ar'`."""
    lg = (lang or _CURRENT_LANG).strip().lower()
    if lg == "ar":
        return MODES_AR.get(mode_value, mode_value)
    return mode_value


def tr_priorite(prio_value: str, lang: Optional[str] = None) -> str:
    """Traduit une priorité en arabe si `lang == 'ar'`."""
    lg = (lang or _CURRENT_LANG).strip().lower()
    if lg == "ar":
        return PRIORITES_AR.get(prio_value, prio_value)
    return prio_value


def _translate_any_ui_str(text: str, lang: str) -> str:
    """Traduit une chaîne UI FR -> AR en combinant `i18n_ui_ar` + dictionnaires métier."""
    if lang != "ar" or not text or not text.strip():
        return text
    from i18n_ui_ar import translate_ui_text_ar

    norm = text.strip()
    if norm in STATUTS_AR:
        return STATUTS_AR[norm]
    if norm in CONSTATS_AR:
        return CONSTATS_AR[norm]
    if norm in MODES_AR:
        return MODES_AR[norm]
    if norm in PRIORITES_AR:
        return PRIORITES_AR[norm]
    if norm in ALERTES_AR:
        return ALERTES_AR[norm]
    return translate_ui_text_ar(text)


def translate_widget_tree(root: object, lang: Optional[str] = None) -> None:
    """
    Traduit récursivement tous les widgets Qt d'une fenêtre, d'un dialogue, d'un assistant
    ou d'un onglet (FR ↔ AR) sans altérer les données métier (`itemData`, `UserRole`).
    Réversible à 100 % grâce à la mémorisation des textes français d'origine.
    """
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import (
        QAbstractButton,
        QComboBox,
        QDialog,
        QGroupBox,
        QLabel,
        QLineEdit,
        QMessageBox,
        QPlainTextEdit,
        QSpinBox,
        QTableWidget,
        QTabWidget,
        QTextEdit,
        QWidget,
        QWizard,
        QWizardPage,
    )

    if not isinstance(root, QWidget):
        return

    global _IN_TRANSLATE_TREE
    prev_guard = _IN_TRANSLATE_TREE
    _IN_TRANSLATE_TREE = True
    try:
        _translate_widget_tree_impl(root, lang)
    finally:
        _IN_TRANSLATE_TREE = prev_guard


def _translate_widget_tree_impl(root: object, lang: Optional[str] = None) -> None:
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import (
        QAbstractButton,
        QComboBox,
        QDialog,
        QGroupBox,
        QLabel,
        QLineEdit,
        QMessageBox,
        QPlainTextEdit,
        QSpinBox,
        QTableWidget,
        QTabWidget,
        QTextEdit,
        QWidget,
        QWizard,
        QWizardPage,
    )

    if not isinstance(root, QWidget):
        return

    lg = (lang or _CURRENT_LANG).strip().lower()
    direction = Qt.LayoutDirection.RightToLeft if lg == "ar" else Qt.LayoutDirection.LeftToRight
    root.setLayoutDirection(direction)

    def _orig_or_save(w: QWidget, prop: str, current: str) -> str:
        saved = w.property(prop)
        if saved is None:
            w.setProperty(prop, current)
            return current
        return str(saved)

    if isinstance(root, (QDialog, QWizard)) or root.isWindow():
        orig_wt = _orig_or_save(root, "_i18n_orig_wtitle", root.windowTitle())
        root.setWindowTitle(_translate_any_ui_str(orig_wt, lg) if lg == "ar" else orig_wt)

    if isinstance(root, QMessageBox):
        cur_txt = root.text()
        if cur_txt:
            orig_t = _orig_or_save(root, "_i18n_orig_mb_text", cur_txt)
            root.setText(_translate_any_ui_str(orig_t, lg) if lg == "ar" else orig_t)
        cur_info = root.informativeText()
        if cur_info:
            orig_i = _orig_or_save(root, "_i18n_orig_mb_info", cur_info)
            root.setInformativeText(_translate_any_ui_str(orig_i, lg) if lg == "ar" else orig_i)
        for btn in root.buttons():
            btxt = btn.text()
            if btxt:
                orig_b = _orig_or_save(btn, "_i18n_orig_text", btxt)
                new_b = _translate_any_ui_str(orig_b, lg) if lg == "ar" else orig_b
                if new_b != btxt:
                    btn.setText(new_b)

    if isinstance(root, QWizard):
        for btn_id in (
            QWizard.WizardButton.BackButton,
            QWizard.WizardButton.NextButton,
            QWizard.WizardButton.FinishButton,
            QWizard.WizardButton.CancelButton,
        ):
            cur_txt = root.buttonText(btn_id)
            if cur_txt:
                prop = f"_i18n_orig_wbtn_{int(btn_id.value)}"
                orig_bt = _orig_or_save(root, prop, cur_txt)
                root.setButtonText(btn_id, _translate_any_ui_str(orig_bt, lg) if lg == "ar" else orig_bt)

    widgets: list[QWidget] = [root] + list(root.findChildren(QWidget))
    for w in widgets:
        tt = w.toolTip()
        if tt:
            orig_tt = _orig_or_save(w, "_i18n_orig_tooltip", tt)
            new_tt = _translate_any_ui_str(orig_tt, lg) if lg == "ar" else orig_tt
            if new_tt != tt:
                w.setToolTip(new_tt)
        if isinstance(w, QWizardPage):
            orig_t = _orig_or_save(w, "_i18n_orig_title", w.title())
            orig_st = _orig_or_save(w, "_i18n_orig_subtitle", w.subTitle())
            w.setTitle(_translate_any_ui_str(orig_t, lg) if lg == "ar" else orig_t)
            w.setSubTitle(_translate_any_ui_str(orig_st, lg) if lg == "ar" else orig_st)
        elif isinstance(w, QGroupBox):
            orig_t = _orig_or_save(w, "_i18n_orig_title", w.title())
            w.setTitle(_translate_any_ui_str(orig_t, lg) if lg == "ar" else orig_t)
        elif isinstance(w, QTabWidget):
            saved_tabs = w.property("_i18n_orig_tabs")
            if saved_tabs is None or len(saved_tabs) != w.count():
                saved_tabs = [w.tabText(i) for i in range(w.count())]
                w.setProperty("_i18n_orig_tabs", saved_tabs)
            for i, orig_tab in enumerate(saved_tabs):
                w.setTabText(i, _translate_any_ui_str(str(orig_tab), lg) if lg == "ar" else str(orig_tab))
        elif isinstance(w, (QLabel, QAbstractButton)):
            cur = w.text()
            if cur:
                last_tr = w.property("_i18n_last_tr")
                saved_orig = w.property("_i18n_orig_text")
                if saved_orig is None or (
                    last_tr is not None and cur != str(last_tr) and cur != str(saved_orig)
                ):
                    orig = cur
                    w.setProperty("_i18n_orig_text", orig)
                else:
                    orig = str(saved_orig)
                new_txt = _translate_any_ui_str(orig, lg) if lg == "ar" else orig
                w.setProperty("_i18n_last_tr", new_txt)
                if new_txt != cur:
                    w.setText(new_txt)
        elif isinstance(w, (QLineEdit, QTextEdit, QPlainTextEdit)):
            ph = w.placeholderText()
            if ph:
                orig_ph = _orig_or_save(w, "_i18n_orig_ph", ph)
                new_ph = _translate_any_ui_str(orig_ph, lg) if lg == "ar" else orig_ph
                if new_ph != ph:
                    w.setPlaceholderText(new_ph)
            if isinstance(w, (QTextEdit, QPlainTextEdit)) and w.isReadOnly():
                cur_plain = w.toPlainText()
                if cur_plain and ("\n" in cur_plain) and (
                    cur_plain.lstrip().startswith("Client : ") or cur_plain.lstrip().startswith("Dossier : ")
                ):
                    orig_plain = _orig_or_save(w, "_i18n_orig_plain", cur_plain)
                    new_plain = _translate_any_ui_str(orig_plain, lg) if lg == "ar" else orig_plain
                    if new_plain != cur_plain:
                        w.setPlainText(new_plain)
        elif isinstance(w, QTableWidget):
            cols = w.columnCount()
            if cols > 0:
                saved_hdrs = w.property("_i18n_orig_hdrs")
                if saved_hdrs is None or len(saved_hdrs) != cols:
                    saved_hdrs = [
                        hdr.text() if (hdr := w.horizontalHeaderItem(c)) is not None else ""
                        for c in range(cols)
                    ]
                    w.setProperty("_i18n_orig_hdrs", saved_hdrs)
                w.setHorizontalHeaderLabels(
                    [_translate_any_ui_str(str(h), lg) if lg == "ar" else str(h) for h in saved_hdrs]
                )
            _I18N_ROLE = int(Qt.ItemDataRole.UserRole) + 99
            for r in range(w.rowCount()):
                for c in range(w.columnCount()):
                    it = w.item(r, c)
                    if it is None:
                        continue
                    cur_txt = it.text()
                    if not cur_txt:
                        continue
                    orig_cell = it.data(_I18N_ROLE)
                    if orig_cell is None:
                        orig_cell = cur_txt
                        it.setData(_I18N_ROLE, orig_cell)
                    new_cell = _translate_any_ui_str(str(orig_cell), lg) if lg == "ar" else str(orig_cell)
                    if new_cell != cur_txt:
                        it.setText(new_cell)
        elif isinstance(w, QSpinBox):
            suf = w.suffix()
            if suf:
                from i18n_ui_ar import SUFFIX_FR_TO_AR

                orig_s = _orig_or_save(w, "_i18n_orig_suffix", suf)
                new_s = SUFFIX_FR_TO_AR.get(orig_s, orig_s) if lg == "ar" else orig_s
                if new_s != suf:
                    w.setSuffix(new_s)
        elif isinstance(w, QComboBox):
            cnt = w.count()
            if cnt > 0:
                saved_items = w.property("_i18n_orig_items")
                if saved_items is None or len(saved_items) != cnt:
                    saved_items = [w.itemText(i) for i in range(cnt)]
                    w.setProperty("_i18n_orig_items", saved_items)
                w.blockSignals(True)
                for i, orig_it in enumerate(saved_items):
                    new_it = _translate_any_ui_str(str(orig_it), lg) if lg == "ar" else str(orig_it)
                    if new_it != w.itemText(i):
                        w.setItemText(i, new_it)
                w.blockSignals(False)

    from PySide6.QtGui import QAction

    for act in root.findChildren(QAction):
        atxt = act.text()
        if atxt:
            orig_at = act.property("_i18n_orig_text")
            if orig_at is None:
                orig_at = atxt
                act.setProperty("_i18n_orig_text", orig_at)
            new_at = _translate_any_ui_str(str(orig_at), lg) if lg == "ar" else str(orig_at)
            if new_at != atxt:
                act.setText(new_at)


_AUTO_TRANSLATOR_REF: Optional[object] = None
_IN_TRANSLATE_TREE: bool = False


def install_auto_translator(app: object) -> None:
    """
    Installe un filtre d'événements Qt global sur `QApplication` afin que toute boîte de dialogue
    (`QDialog`), assistant (`QWizard`), `QMessageBox` et tout appel dynamique `setText()`
    soit automatiquement traduit selon `get_langue()`.
    """
    global _AUTO_TRANSLATOR_REF
    from PySide6.QtCore import QEvent, QObject, Qt, QTimer
    from PySide6.QtGui import QAction
    from PySide6.QtWidgets import (
        QAbstractButton,
        QApplication,
        QDialog,
        QLabel,
        QMenu,
        QPlainTextEdit,
        QTableWidget,
        QTableWidgetItem,
        QTabWidget,
        QTextEdit,
        QWidget,
        QWizard,
    )

    if not isinstance(app, QApplication):
        return
    if _AUTO_TRANSLATOR_REF is not None:
        return

    _I18N_ROLE = int(Qt.ItemDataRole.UserRole) + 99
    _orig_label_set_text = QLabel.setText
    _orig_btn_set_text = QAbstractButton.setText
    _orig_set_wtitle = QWidget.setWindowTitle
    _orig_set_tooltip = QWidget.setToolTip
    _orig_act_set_text = QAction.setText
    _orig_tbl_set_hdrs = QTableWidget.setHorizontalHeaderLabels
    _orig_tab_set_text = QTabWidget.setTabText
    _orig_tbl_set_item = QTableWidget.setItem
    _orig_te_set_plain = QTextEdit.setPlainText
    _orig_pte_set_plain = QPlainTextEdit.setPlainText

    def _wrapped_label_set_text(self: QLabel, text: str) -> None:
        if not _IN_TRANSLATE_TREE and _CURRENT_LANG == "ar" and isinstance(text, str) and text:
            self.setProperty("_i18n_orig_text", text)
            text = _translate_any_ui_str(text, "ar")
            self.setProperty("_i18n_last_tr", text)
        _orig_label_set_text(self, text)

    def _wrapped_btn_set_text(self: QAbstractButton, text: str) -> None:
        if not _IN_TRANSLATE_TREE and _CURRENT_LANG == "ar" and isinstance(text, str) and text:
            self.setProperty("_i18n_orig_text", text)
            text = _translate_any_ui_str(text, "ar")
            self.setProperty("_i18n_last_tr", text)
        _orig_btn_set_text(self, text)

    def _wrapped_set_wtitle(self: QWidget, title: str) -> None:
        if not _IN_TRANSLATE_TREE and _CURRENT_LANG == "ar" and isinstance(title, str) and title:
            self.setProperty("_i18n_orig_wtitle", title)
            title = _translate_any_ui_str(title, "ar")
        _orig_set_wtitle(self, title)

    def _wrapped_set_tooltip(self: QWidget, tip: str) -> None:
        if not _IN_TRANSLATE_TREE and _CURRENT_LANG == "ar" and isinstance(tip, str) and tip:
            self.setProperty("_i18n_orig_tooltip", tip)
            tip = _translate_any_ui_str(tip, "ar")
        _orig_set_tooltip(self, tip)

    def _wrapped_act_set_text(self: QAction, text: str) -> None:
        if not _IN_TRANSLATE_TREE and _CURRENT_LANG == "ar" and isinstance(text, str) and text:
            self.setProperty("_i18n_orig_text", text)
            text = _translate_any_ui_str(text, "ar")
        _orig_act_set_text(self, text)

    def _wrapped_tbl_set_hdrs(self: QTableWidget, labels: list[str]) -> None:
        if not _IN_TRANSLATE_TREE and _CURRENT_LANG == "ar" and labels:
            self.setProperty("_i18n_orig_hdrs", list(labels))
            labels = [_translate_any_ui_str(lbl, "ar") for lbl in labels]
        _orig_tbl_set_hdrs(self, labels)

    def _wrapped_tab_set_text(self: QTabWidget, idx: int, text: str) -> None:
        if not _IN_TRANSLATE_TREE and _CURRENT_LANG == "ar" and isinstance(text, str) and text:
            text = _translate_any_ui_str(text, "ar")
        _orig_tab_set_text(self, idx, text)

    def _wrapped_tbl_set_item(self: QTableWidget, row: int, col: int, item: QTableWidgetItem) -> None:
        if not _IN_TRANSLATE_TREE and _CURRENT_LANG == "ar" and item is not None:
            raw_txt = item.text()
            if raw_txt:
                if item.data(_I18N_ROLE) is None:
                    item.setData(_I18N_ROLE, raw_txt)
                tr_txt = _translate_any_ui_str(raw_txt, "ar")
                if tr_txt != raw_txt:
                    item.setText(tr_txt)
        _orig_tbl_set_item(self, row, col, item)

    def _wrapped_te_set_plain(self: QTextEdit, text: str) -> None:
        if (
            not _IN_TRANSLATE_TREE
            and _CURRENT_LANG == "ar"
            and isinstance(text, str)
            and "\n" in text
            and (text.lstrip().startswith("Client : ") or text.lstrip().startswith("Dossier : "))
        ):
            self.setProperty("_i18n_orig_plain", text)
            text = _translate_any_ui_str(text, "ar")
        _orig_te_set_plain(self, text)

    def _wrapped_pte_set_plain(self: QPlainTextEdit, text: str) -> None:
        if (
            not _IN_TRANSLATE_TREE
            and _CURRENT_LANG == "ar"
            and isinstance(text, str)
            and "\n" in text
            and (text.lstrip().startswith("Client : ") or text.lstrip().startswith("Dossier : "))
        ):
            self.setProperty("_i18n_orig_plain", text)
            text = _translate_any_ui_str(text, "ar")
        _orig_pte_set_plain(self, text)

    QLabel.setText = _wrapped_label_set_text  # type: ignore[method-assign]
    QAbstractButton.setText = _wrapped_btn_set_text  # type: ignore[method-assign]
    QWidget.setWindowTitle = _wrapped_set_wtitle  # type: ignore[method-assign]
    QWidget.setToolTip = _wrapped_set_tooltip  # type: ignore[method-assign]
    QAction.setText = _wrapped_act_set_text  # type: ignore[method-assign]
    QTableWidget.setHorizontalHeaderLabels = _wrapped_tbl_set_hdrs  # type: ignore[method-assign]
    QTabWidget.setTabText = _wrapped_tab_set_text  # type: ignore[method-assign]
    QTableWidget.setItem = _wrapped_tbl_set_item  # type: ignore[method-assign]
    QTextEdit.setPlainText = _wrapped_te_set_plain  # type: ignore[method-assign]
    QPlainTextEdit.setPlainText = _wrapped_pte_set_plain  # type: ignore[method-assign]

    class _AutoI18nFilter(QObject):
        def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # type: ignore[override]
            if event.type() == QEvent.Type.Show:
                if isinstance(obj, QMenu):
                    lg = get_langue()
                    obj.setLayoutDirection(
                        Qt.LayoutDirection.RightToLeft if lg == "ar" else Qt.LayoutDirection.LeftToRight
                    )
                    for act in obj.actions():
                        atxt = act.text()
                        if atxt:
                            orig_at = act.property("_i18n_orig_text")
                            if orig_at is None:
                                orig_at = atxt
                                act.setProperty("_i18n_orig_text", orig_at)
                            new_at = _translate_any_ui_str(str(orig_at), lg) if lg == "ar" else str(orig_at)
                            if new_at != atxt:
                                act.setText(new_at)
                elif isinstance(obj, QDialog) and get_langue() == "ar":
                    translate_widget_tree(obj, "ar")
                    if isinstance(obj, QWizard) and not obj.property("_i18n_wiz_hooked"):
                        obj.setProperty("_i18n_wiz_hooked", True)
                        obj.currentIdChanged.connect(
                            lambda _pid, w=obj: QTimer.singleShot(
                                0, lambda: translate_widget_tree(w, get_langue())
                            )
                        )
            return False

    flt = _AutoI18nFilter(app)
    app.installEventFilter(flt)
    _AUTO_TRANSLATOR_REF = flt
