(function () {
  "use strict";

  const STORAGE_KEY = "sav_lang";

  const DICT = {
    ar: {
      "#pwa-install-bar span": "📲 تثبيت تطبيق SAV على الشاشة الرئيسية",
      "#btn-install-pwa": "تثبيت",
      "#offline-banner-text": "وضع عدم الاتصال",
      "#btn-sync-now": "🔄 مزامنة",
      "#screen-login h2": "خدمة ما بعد البيع — الميدان",
      "#screen-login p": "اتصال آمن عبر Tailscale",
      "#btn-login": "تسجيل الدخول",
      "#screen-list h2": "مهامي اليومية",
      "#btn-open-qr": "📷 رمز QR",
      "#btn-logout": "خروج",
      '[data-filter="TOUTES"]': "الكل",
      '[data-filter="VISITE"]': "🏠 الزيارات",
      '[data-filter="ENLEVEMENT"]': "🚚 الرفع",
      '[data-filter="LIVRAISON"]': "📦 التسليم",
      '[data-filter="HISTORIQUE"]': "📜 السجل",
      "#btn-qr-back": "→ العودة إلى المهام",
      "#screen-qr .card h3": "📷 مسح ملصق QR لملف SAV",
      "#btn-qr-start": "📷 تشغيل الكاميرا",
      "#btn-qr-stop": "⏹ إيقاف الكاميرا",
      'label[for="txt-qr-manual"]': "أو أدخل / امسح رقم الملف يدوياً :",
      "#btn-qr-lookup": "فتح",
      "#btn-back-list": "→ العودة إلى المهام",
      "#lbl-constat-title": "1. المعاينة السريعة (بنقرة واحدة) *",
      "#lbl-constat-hint": "اختر نتيجة المعاينة: تعديل في عين المكان (← وصل تسليم)، قطعة للطلب (← زيارة جديدة)، ضرر حريف / خارج الضمان (← عرض سعر)، أو إرجاع للورشة (← وصل إرجاع / رفع).",
      'label[for="dt-passage-reel"]': "تاريخ ووقت مرور الفني الفعلي :",
      "#lbl-vocal-title": "2. التقرير الصوتي (محلي 100%)",
      'label[for="sel-stt-lang"]': "لغة الإملاء الصوتي :",
      "#btn-record": "🎙 اضغط للتسجيل الصوتي",
      "#lbl-photos-title": "3. صور المعاينة الميدانية",
      "#lbl-photo-defaut": "📷 صورة العطب",
      "#lbl-photo-apres": "📷 صورة بعد الإصلاح",
      "#btn-goto-sortie": "← المتابعة إلى التوقيع والإنهاء",
      "#btn-back-constat": "→ العودة إلى المعاينة",
      "#lbl-sig-title": "توقيع الحريف باللمس",
      "#btn-clear-sig": "مسح التوقيع",
      "#card-issue-repare h3": "✅ تم التعديل في عين المكان",
      "#card-issue-repare p": "إغلاق مباشر للملف وإصدار وصل تسليم الإصلاح (BL-SAV-).",
      "#btn-repare": "✅ إغلاق وإصدار وصل التسليم BL-SAV-",
      "#card-issue-visite h3": "📅 قطعة غيار للطلب — برمجة زيارة جديدة",
      "#card-issue-visite p": "تسجيل زيارتك الحالية وبرمجة الزيارة المنزلية القادمة بعد توفر القطعة.",
      'label[for="dt-next-visite-debut"]': "بداية الزيارة الجديدة :",
      'label[for="dt-next-visite-fin"]': "نهاية الزيارة المتوقعة :",
      "#btn-planifier-visite": "📅 تسجيل وبرمجة زيارة جديدة",
      "#card-issue-devis h3": "📄 ضرر من الحريف / خارج الضمان — عرض سعر مطلوب",
      "#card-issue-devis p": "تحويل الملف إلى خارج الضمان ووضعه في انتظار عرض السعر وموافقة الحريف.",
      "#btn-devis": "📄 إرسال لإعداد عرض السعر",
      "#card-issue-retour h3": "🏭 إرجاع إلى الورشة (وصل إرجاع BR- أو وصل رفع BE-)",
      'label[for="dt-enlev-debut"]': "تاريخ الرفع بالشاحنة (لـ BE-) :",
      'label[for="dt-enlev-fin"]': "نهاية فترة الرفع :",
      "#btn-br-emporte": "📦 تم أخذه الآن (BR-)",
      "#btn-br-camion": "🚚 رفع بالشاحنة (BE-)",
      "#link-br-pdf": "📥 تحميل / مشاركة PDF",
      "#btn-mission-back": "→ العودة إلى المهام",
      "#lbl-mission-transport": "النقل والملاحظات",
      "#lbl-mission-sig": "توقيع الحريف باللمس",
      "#btn-clear-mission-sig": "مسح التوقيع",
      "#lbl-mission-derog": "استثناء تسليم (مسؤول SAV / المدير — RG-30)",
      "#btn-confirm-enlevement": "🚚 تأكيد الرفع وتوقيع الوصل",
      "#btn-confirm-livraison": "✅ تأكيد التسليم وإصدار وصل التسليم",
      "#link-mission-pdf": "📥 تحميل / مشاركة PDF",
    },
    fr: {
      "#pwa-install-bar span": "📲 Installer SAV Mobile sur l'écran d'accueil",
      "#btn-install-pwa": "Installer",
      "#offline-banner-text": "Mode hors-ligne",
      "#btn-sync-now": "🔄 Synchroniser",
      "#screen-login h2": "SAV Terrain",
      "#screen-login p": "Connexion sécurisée via Tailscale",
      "#btn-login": "Se connecter",
      "#screen-list h2": "Mes missions SAV",
      "#btn-open-qr": "📷 QR",
      "#btn-logout": "Quitter",
      '[data-filter="TOUTES"]': "Toutes",
      '[data-filter="VISITE"]': "🏠 Visites",
      '[data-filter="ENLEVEMENT"]': "🚚 Enlèvements",
      '[data-filter="LIVRAISON"]': "📦 Livraisons",
      '[data-filter="HISTORIQUE"]': "📜 Historique",
      "#btn-qr-back": "← Retour aux missions",
      "#screen-qr .card h3": "📷 Scanner une étiquette QR SAV",
      "#btn-qr-start": "📷 Activer la caméra",
      "#btn-qr-stop": "⏹ Arrêter caméra",
      'label[for="txt-qr-manual"]': "Ou saisir / scanner par douchette le n° de dossier :",
      "#btn-qr-lookup": "Ouvrir",
      "#btn-back-list": "← Retour aux missions",
      "#lbl-constat-title": "1. Constats rapides (1 clic) *",
      "#lbl-constat-hint": "Sélectionnez l'issue constatée : Réglage sur place (→ clôture BL-SAV-), Pièce à commander (→ nouvelle visite), Dommage client / hors garantie (→ Devis) ou Retour atelier (→ BR- / BE-).",
      'label[for="dt-passage-reel"]': "Date / heure réelle de passage du technicien :",
      "#lbl-vocal-title": "2. Compte-rendu vocal (100 % local)",
      'label[for="sel-stt-lang"]': "Langue de dictée vocale :",
      "#btn-record": "🎙 Maintenir / Cliquer pour dicter",
      "#lbl-photos-title": "3. Photos terrain",
      "#lbl-photo-defaut": "📷 Photo défaut",
      "#lbl-photo-apres": "📷 Photo après",
      "#btn-goto-sortie": "Continuer vers Sortie & Signature →",
      "#btn-back-constat": "← Retour au constat",
      "#lbl-sig-title": "Signature tactile du client",
      "#btn-clear-sig": "Effacer la signature",
      "#card-issue-repare h3": "✅ Réglage effectué sur place",
      "#card-issue-repare p": "Clôture directe du dossier (CLOTURE_LIVRE) et édition du Bon de Livraison de Réparation (BL-SAV-).",
      "#btn-repare": "✅ Clôturer & Générer BL-SAV-",
      "#card-issue-visite h3": "📅 Pièce de rechange à commander — Nouvelle visite à pourvoir",
      "#card-issue-visite p": "Enregistre votre passage actuel et planifie la nouvelle visite à domicile dès réception de la pièce.",
      'label[for="dt-next-visite-debut"]': "Nouvelle visite (début) :",
      'label[for="dt-next-visite-fin"]': "Fin prévue :",
      "#btn-planifier-visite": "📅 Enregistrer & Planifier nouvelle visite",
      "#card-issue-devis h3": "📄 Dommage client / Hors garantie — Devis SAV requis",
      "#card-issue-devis p": "Requalifie l'intervention en Hors Garantie et place le dossier en attente de devis (ATTENTE_ACCORD_DEVIS) pour chiffrage au bureau.",
      "#btn-devis": "📄 Envoyer pour Devis SAV",
      "#card-issue-retour h3": "🏭 Retour atelier (Bon de Retour BR- ou Bon d'Enlèvement BE-)",
      'label[for="dt-enlev-debut"]': "Date d'enlèvement camion (pour BE-) :",
      'label[for="dt-enlev-fin"]': "Fin créneau enlèvement :",
      "#btn-br-emporte": "📦 Emporté maintenant (BR-)",
      "#btn-br-camion": "🚚 Enlèvement par camion (BE-)",
      "#link-br-pdf": "📥 Télécharger / Partager PDF",
      "#btn-mission-back": "← Retour aux missions",
      "#lbl-mission-transport": "Transport & Observations",
      "#lbl-mission-sig": "Signature tactile du client",
      "#btn-clear-mission-sig": "Effacer la signature",
      "#lbl-mission-derog": "Dérogation remise Responsable SAV / Admin (RG-30)",
      "#btn-confirm-enlevement": "🚚 Confirmer Enlèvement & Signer BE-/BR-",
      "#btn-confirm-livraison": "✅ Confirmer Livraison & Générer BL-SAV-",
      "#link-mission-pdf": "📥 Télécharger / Partager PDF",
    },
  };

  const PLACEHOLDERS = {
    ar: {
      "#login-user": "اسم المستخدم (فني / سائق)",
      "#login-pass": "كلمة المرور",
      "#txt-qr-manual": "مثال: SAV-2026-0001",
      "#txt-cr": "سيظهر النص الصوتي هنا تلقائياً...",
      "#txt-mission-note": "ملاحظة السائق (حالة المنتج، ملاحظة الحريف)...",
    },
    fr: {
      "#login-user": "Identifiant technicien / chauffeur",
      "#login-pass": "Mot de passe",
      "#txt-qr-manual": "Ex: SAV-2026-0001",
      "#txt-cr": "La transcription automatique apparaîtra ici...",
      "#txt-mission-note": "Note chauffeur (état de l'article, remarque client)...",
    },
  };

  const CONSTATS_AR = {
    "Réglage effectué sur place": "تم التعديل في عين المكان",
    "Retour atelier indispensable": "الإرجاع إلى الورشة ضروري",
    "Pièce de rechange à commander": "قطعة غيار مطلوبة للطلب",
    "Dommage client / hors garantie": "ضرر من الحريف / خارج الضمان",
  };

  const STATUTS_AR = {
    OUVERT: "مفتوح",
    PRISE_EN_CHARGE: "التكفل الأولي",
    RDV_VISITE_PLANIFIE: "زيارة منزلية مبرمجة",
    VISITE_EFFECTUEE: "تمت الزيارة",
    ENLEVEMENT_PLANIFIE: "رفع مبرمج",
    BON_RETOUR_EMIS: "وصل إرجاع صادر",
    RECU_USINE: "مستلم بالمصنع",
    EN_DIAGNOSTIC: "قيد التشخيص",
    ATTENTE_ACCORD_DEVIS: "في انتظار موافقة العرض",
    DEVIS_ACCEPTE: "العرض مقبول",
    DEVIS_REFUSE: "العرض مرفوض",
    ATTENTE_PIECES: "في انتظار قطع الغيار",
    EN_REPARATION: "قيد الإصلاح",
    REPARE: "تم الإصلاح",
    IRREPARABLE: "غير قابل للإصلاح",
    RDV_LIVRAISON_PLANIFIE: "تسليم مبرمج",
    RESTITUTION_SANS_REPARATION: "إرجاع دون إصلاح",
    CLOTURE_LIVRE: "مغلق / مسلّم",
    ANNULE: "ملغى",
  };

  const MESSAGES = {
    ar: {
      rec_start: "🎙 جارٍ التسجيل... تكلّم ثم اضغط على إيقاف.",
      rec_stop_btn: "⏹ إيقاف وتحويل الصوت إلى نص",
      rec_start_btn: "🎙 اضغط للتسجيل الصوتي",
      photo_compress: "ضغط وإرسال الصورة...",
      photo_ok: "تم حفظ الصورة بنجاح.",
      photo_offline: "وضع عدم الاتصال: تم حفظ الصورة في قائمة الانتظار.",
      opt_chauffeur: "السائق (اختياري)",
      opt_camion: "الشاحنة (اختياري)",
    },
    fr: {
      rec_start: "🎙 Enregistrement en cours... parlez puis cliquez sur Arrêter.",
      rec_stop_btn: "⏹ Arrêter & transcrire",
      rec_start_btn: "🎙 Maintenir / Cliquer pour dicter",
      photo_compress: "Compression et envoi de la photo...",
      photo_ok: "Photo enregistrée.",
      photo_offline: "Hors-ligne : photo enregistrée en file d'attente.",
      opt_chauffeur: "Chauffeur (optionnel)",
      opt_camion: "Camion (optionnel)",
    },
  };

  function getLang() {
    try {
      const saved = localStorage.getItem(STORAGE_KEY);
      return saved === "ar" ? "ar" : "fr";
    } catch (_) {
      return "fr";
    }
  }

  function t(key) {
    const l = getLang();
    return (MESSAGES[l] && MESSAGES[l][key]) || (MESSAGES.fr && MESSAGES.fr[key]) || key;
  }

  function tStatut(code) {
    const c = String(code || "").trim().toUpperCase();
    return getLang() === "ar" && STATUTS_AR[c] ? STATUTS_AR[c] : code;
  }

  function applyLang(lang) {
    const l = lang === "ar" ? "ar" : "fr";
    try {
      localStorage.setItem(STORAGE_KEY, l);
    } catch (_) {}
    document.documentElement.lang = l;
    document.documentElement.dir = l === "ar" ? "rtl" : "ltr";

    const map = DICT[l];
    Object.keys(map).forEach((sel) => {
      const el = document.querySelector(sel);
      if (el) el.textContent = map[sel];
    });
    const ph = PLACEHOLDERS[l];
    Object.keys(ph).forEach((sel) => {
      const el = document.querySelector(sel);
      if (el) el.setAttribute("placeholder", ph[sel]);
    });

    // Options par défaut des sélecteurs Chauffeur / Camion
    ["#sel-chauffeur", "#sel-mission-chauffeur"].forEach((sel) => {
      const opt = document.querySelector(`${sel} option[value=""]`);
      if (opt) opt.textContent = MESSAGES[l].opt_chauffeur;
    });
    ["#sel-camion", "#sel-mission-camion"].forEach((sel) => {
      const opt = document.querySelector(`${sel} option[value=""]`);
      if (opt) opt.textContent = MESSAGES[l].opt_camion;
    });

    // Synchroniser la langue STT par défaut si non modifiée manuellement
    const sttSel = document.getElementById("sel-stt-lang");
    if (sttSel && !sttSel.dataset.userPicked) {
      sttSel.value = l === "ar" ? "ar" : "auto";
    }

    document.querySelectorAll(".btn-lang-toggle").forEach((btn) => {
      btn.textContent = l === "ar" ? "FR" : "عربي";
    });

    // Traduction dynamique des puces constats rapides si rendues
    document.querySelectorAll("#constats-chips .chip").forEach((chip) => {
      const orig = chip.dataset.origLabel || chip.textContent.trim();
      chip.dataset.origLabel = orig;
      chip.textContent = l === "ar" && CONSTATS_AR[orig] ? CONSTATS_AR[orig] : orig;
    });
  }

  function toggleLang() {
    applyLang(getLang() === "ar" ? "fr" : "ar");
  }

  window.SAV_I18N = { getLang, applyLang, toggleLang, t, tStatut, CONSTATS_AR, STATUTS_AR };

  document.addEventListener("DOMContentLoaded", () => {
    document.querySelectorAll(".btn-lang-toggle").forEach((btn) => {
      btn.addEventListener("click", toggleLang);
    });
    const sttSel = document.getElementById("sel-stt-lang");
    if (sttSel) {
      sttSel.addEventListener("change", () => {
        sttSel.dataset.userPicked = "1";
      });
    }
    applyLang(getLang());
  });
})();
