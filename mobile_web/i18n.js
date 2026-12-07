(function () {
  "use strict";

  const STORAGE_KEY = "sav_lang";
  const DICT = {
    ar: {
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
      "#btn-mission-back": "→ العودة إلى المهام",
      "#btn-clear-mission-sig": "مسح التوقيع",
      "#btn-confirm-enlevement": "🚚 تأكيد الرفع وتوقيع الوصل",
      "#btn-confirm-livraison": "✅ تأكيد التسليم وإصدار وصل التسليم",
      "#link-mission-pdf": "📥 تحميل / مشاركة PDF",
    },
    fr: {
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
      "#btn-mission-back": "← Retour aux missions",
      "#btn-clear-mission-sig": "Effacer la signature",
      "#btn-confirm-enlevement": "🚚 Confirmer Enlèvement & Signer BE-/BR-",
      "#btn-confirm-livraison": "✅ Confirmer Livraison & Générer BL-SAV-",
      "#link-mission-pdf": "📥 Télécharger / Partager PDF",
    },
  };

  const PLACEHOLDERS = {
    ar: {
      "#login-user": "اسم المستخدم (فني / سائق)",
      "#login-pass": "كلمة المرور",
      "#txt-mission-note": "ملاحظة السائق (حالة المنتج، ملاحظة الحريف)...",
    },
    fr: {
      "#login-user": "Identifiant technicien / chauffeur",
      "#login-pass": "Mot de passe",
      "#txt-mission-note": "Note chauffeur (état de l'article, remarque client)...",
    },
  };

  const CONSTATS_AR = {
    "Réglage effectué sur place": "تم التعديل في عين المكان",
    "Retour atelier indispensable": "الإرجاع إلى الورشة ضروري",
    "Pièce de rechange à commander": "قطعة غيار مطلوبة للطلب",
    "Dommage client / hors garantie": "ضرر من الحريف / خارج الضمان",
  };

  function getLang() {
    try {
      const saved = localStorage.getItem(STORAGE_KEY);
      return saved === "ar" ? "ar" : "fr";
    } catch (_) {
      return "fr";
    }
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

  window.SAV_I18N = { getLang, applyLang, toggleLang, CONSTATS_AR };

  document.addEventListener("DOMContentLoaded", () => {
    document.querySelectorAll(".btn-lang-toggle").forEach((btn) => {
      btn.addEventListener("click", toggleLang);
    });
    applyLang(getLang());
  });
})();
