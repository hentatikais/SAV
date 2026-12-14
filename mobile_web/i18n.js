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

  const STT_OPTIONS = {
    ar: {
      ar: "🇹🇳 تونسي / عربي (عربي / تونسي)",
      fr: "🇫🇷 فرنسية",
      auto: "🌐 تلقائي (فرنسية / تونسي)",
    },
    fr: {
      ar: "🇹🇳 Tunisien / Arabe (عربي / تونسي)",
      fr: "🇫🇷 Français",
      auto: "🌐 Auto (FR / TN)",
    },
  };

  const CONSTATS_AR = {
    "Réglage effectué sur place": "تم التعديل في عين المكان",
    "Retour atelier indispensable": "الإرجاع إلى الورشة ضروري",
    "Pièce de rechange à commander": "قطعة غيار مطلوبة للطلب",
    "Dommage client / hors garantie": "ضرر من الحريف / خارج الضمان",
    "Mécanisme bloqué / défectueux": "ميكانيزم معطّل / متوقف",
    "Tissu ou couture endommagé": "قماش أو خياطة متضررة",
    "Structure / bois fissuré": "هيكل / خشب متشقق",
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

  const GARANTIES = {
    ar: {
      SOUS_GARANTIE: "تحت الضمان",
      HORS_GARANTIE: "خارج الضمان",
      EXTERNE_PAYANT: "خارجي بمقابل",
    },
    fr: {
      SOUS_GARANTIE: "Sous garantie",
      HORS_GARANTIE: "Hors garantie",
      EXTERNE_PAYANT: "Externe payant",
    },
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
      btn_call: "📞 اتصال",
      btn_whatsapp: "💬 واتساب",
      btn_gps: "🗺 الخريطة",
      btn_view_detail: "👁 عرض التفاصيل",
      btn_open_visite: "فتح الزيارة",
      btn_confirm_enlev: "تأكيد الرفع",
      btn_confirm_liv: "تسليم وتوقيع",
      btn_client_absent: "الحريف غائب",
      empty_missions: "لا توجد مهام في هذا القسم حالياً.",
      empty_historique: "لا توجد عمليات سابقة مسجلة حالياً.",
      loading_historique: "جارٍ تحميل العمليات السابقة...",
      badge_paye: "خالص",
      badge_garantie: "ضمان",
      badge_reste: "المتبقي",
      badge_payant: "بمقابل",
      badge_sous_garantie: "تحت الضمان",
      badge_visite: "🏠 زيارة",
      badge_enlevement: "🚚 رفع BE-",
      badge_livraison: "📦 تسليم BL-",
      net_unavailable: "الشبكة غير متوفرة.",
      session_expired: "انتهت الجلسة، يرجى إعادة تسجيل الدخول.",
      saving_msg: "جارٍ الحفظ...",
      sending_doc: "جارٍ إصدار الوثيقة...",
      refused_prefix: "مرفوض : ",
      err_prefix: "خطأ : ",
      tel_label: "الهاتف",
      rdv_prevu: "الموعد المبرمج",
      passage_reel: "المرور الفعلي المسجل",
      enlev_prevu: "الرفع المبرمج",
      liv_prevue: "التسليم المبرمج",
      no_atelier_actions: "لا توجد إجراءات ورشة مباشرة متاحة من الحالة",
      qr_looking_up: "جارٍ البحث عن الملف",
      qr_aim: "وجّه الكاميرا نحو رمز QR لملف SAV...",
      qr_unsupported: "المسح المباشر بالكاميرا غير مدعوم في هذا المتصفح: استخدم الإدخال اليدوي أدناه.",
      qr_cam_err: "تعذر الوصول إلى الكاميرا",
      offline_pending_count: "إجراء(ات) في انتظار المزامنة",
      offline_no_queue: "وضع عدم الاتصال · قراءة الذاكرة المحلية والحفظ التلقائي",
      offline_syncing: "جارٍ المزامنة",
      queued_cr: "🟡 وضع عدم الاتصال: تم حفظ التقرير في قائمة الانتظار (مزامنة تلقائية عند عودة الشبكة).",
      queued_doc: "🟡 وضع عدم الاتصال: تم حفظ إصدار الوثيقة في قائمة الانتظار.",
      queued_enlev: "🟡 وضع عدم الاتصال: تم حفظ تأكيد الرفع في قائمة الانتظار.",
      queued_liv: "🟡 وضع عدم الاتصال: تم حفظ تأكيد التسليم في قائمة الانتظار.",
      queued_atelier: "🟡 وضع عدم الاتصال: تم حفظ تسجيل الورشة في قائمة الانتظار.",
      closed_bl: "تم إغلاق الملف وإصدار وصل التسليم",
      updated_status: "تم تحديث الملف إلى الحالة",
      enlev_ok: "تم تأكيد الرفع",
      liv_ok: "تم تأكيد التسليم وإغلاق الملف",
      download_pdf: "📥 تحميل / مشاركة PDF",
      pdf_err: "خطأ في تحميل PDF",
      constat_required: "إجباري: اختر نتيجة واحدة على الأقل (تعديل في عين المكان، قطعة للطلب، ضرر حريف / خارج الضمان أو إرجاع للورشة).",
      wa_greeting: "مرحباً، مصلحة ما بعد البيع Meubles Cinq Etoiles — الملف",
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
      btn_call: "📞 Appeler",
      btn_whatsapp: "💬 WhatsApp",
      btn_gps: "🗺 GPS",
      btn_view_detail: "👁 Voir le détail",
      btn_open_visite: "Ouvrir la visite",
      btn_confirm_enlev: "Confirmer enlèvement",
      btn_confirm_liv: "Livrer & Faire signer",
      btn_client_absent: "Client absent",
      empty_missions: "Aucune mission dans cette catégorie pour le moment.",
      empty_historique: "Aucune ancienne opération enregistrée pour le moment.",
      loading_historique: "Chargement des anciennes opérations...",
      badge_paye: "Soldé",
      badge_garantie: "Garantie",
      badge_reste: "Reste",
      badge_payant: "PAYANT",
      badge_sous_garantie: "SOUS GARANTIE",
      badge_visite: "🏠 VISITE",
      badge_enlevement: "🚚 ENLÈVEMENT BE-",
      badge_livraison: "📦 LIVRAISON BL-",
      net_unavailable: "Réseau indisponible.",
      session_expired: "Session expirée, veuillez vous reconnecter.",
      saving_msg: "Enregistrement en cours...",
      sending_doc: "Émission du document en cours...",
      refused_prefix: "Refusé : ",
      err_prefix: "Erreur : ",
      tel_label: "Tél",
      rdv_prevu: "RDV prévu",
      passage_reel: "Passage réel enregistré",
      enlev_prevu: "Enlèvement prévu",
      liv_prevue: "Livraison prévue",
      no_atelier_actions: "Aucune action atelier directe disponible depuis",
      qr_looking_up: "Recherche du dossier",
      qr_aim: "Visez le QR code de l'étiquette SAV...",
      qr_unsupported: "Scan caméra natif non supporté sur ce navigateur : utilisez la saisie manuelle / douchette ci-dessous.",
      qr_cam_err: "Caméra inaccessible",
      offline_pending_count: "action(s) en attente de synchro",
      offline_no_queue: "Hors-ligne · Consultation cache local & mise en file auto",
      offline_syncing: "Synchronisation en cours",
      queued_cr: "🟡 Hors-ligne : compte-rendu mis en file d'attente (synchro auto au retour du réseau).",
      queued_doc: "🟡 Hors-ligne : émission mise en file d'attente.",
      queued_enlev: "🟡 Hors-ligne : enlèvement signé mis en file d'attente.",
      queued_liv: "🟡 Hors-ligne : livraison signée mise en file d'attente.",
      queued_atelier: "🟡 Hors-ligne : pointage mis en file d'attente.",
      closed_bl: "Dossier clôturé — Bon de Livraison généré",
      updated_status: "Dossier mis à jour",
      enlev_ok: "Enlèvement confirmé",
      liv_ok: "Livraison confirmée & clôturée",
      download_pdf: "📥 Télécharger / Partager PDF",
      pdf_err: "Erreur téléchargement PDF",
      constat_required: "Obligatoire : sélectionnez au moins une issue (Réglage sur place, Pièce à commander, Dommage client / hors garantie ou Retour atelier).",
      wa_greeting: "Bonjour, service SAV Meubles Cinq Etoiles — dossier",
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

  function tConstat(libelle) {
    const s = String(libelle || "");
    return getLang() === "ar" && CONSTATS_AR[s] ? CONSTATS_AR[s] : s;
  }

  function tGarantie(code) {
    const c = String(code || "").trim().toUpperCase();
    const l = getLang();
    return (GARANTIES[l] && GARANTIES[l][c]) || code;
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

    ["#sel-chauffeur", "#sel-mission-chauffeur"].forEach((sel) => {
      const opt = document.querySelector(`${sel} option[value=""]`);
      if (opt) opt.textContent = MESSAGES[l].opt_chauffeur;
    });
    ["#sel-camion", "#sel-mission-camion"].forEach((sel) => {
      const opt = document.querySelector(`${sel} option[value=""]`);
      if (opt) opt.textContent = MESSAGES[l].opt_camion;
    });

    const sttSel = document.getElementById("sel-stt-lang");
    if (sttSel) {
      const labels = STT_OPTIONS[l] || STT_OPTIONS.fr;
      Array.from(sttSel.options).forEach((opt) => {
        if (labels[opt.value]) opt.textContent = labels[opt.value];
      });
      if (!sttSel.dataset.userPicked) {
        sttSel.value = l === "ar" ? "ar" : "auto";
      }
    }

    document.querySelectorAll(".btn-lang-toggle").forEach((btn) => {
      btn.textContent = l === "ar" ? "FR" : "عربي";
    });

    document.querySelectorAll("#constats-chips .chip").forEach((chip) => {
      const orig = chip.dataset.origLabel || chip.textContent.replace(/^✓\s*/, "").trim();
      chip.dataset.origLabel = orig;
      const isActive = chip.classList.contains("active");
      const translated = l === "ar" && CONSTATS_AR[orig] ? CONSTATS_AR[orig] : orig;
      chip.textContent = isActive ? `✓ ${translated}` : translated;
    });

    if (typeof window.onSavLangChanged === "function") {
      window.onSavLangChanged(l);
    }
  }

  function toggleLang() {
    applyLang(getLang() === "ar" ? "fr" : "ar");
  }

  window.SAV_I18N = {
    getLang,
    applyLang,
    toggleLang,
    t,
    tStatut,
    tConstat,
    tGarantie,
    CONSTATS_AR,
    STATUTS_AR,
    GARANTIES,
  };

  document.addEventListener("click", function (e) {
    const btn = e.target && e.target.closest ? e.target.closest(".btn-lang-toggle") : null;
    if (btn) {
      e.preventDefault();
      toggleLang();
    }
  });

  function initLang() {
    const sttSel = document.getElementById("sel-stt-lang");
    if (sttSel && !sttSel.dataset.langBound) {
      sttSel.dataset.langBound = "1";
      sttSel.addEventListener("change", () => {
        sttSel.dataset.userPicked = "1";
      });
    }
    applyLang(getLang());
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initLang);
  } else {
    initLang();
  }
})();
