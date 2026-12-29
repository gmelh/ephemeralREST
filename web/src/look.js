/*
 * Each person's own look: light or dark, the page background, one accent colour and which side
 * buttons sit. This is the Studio Apps' look.js (StudioHub's /_hub/look.js), so the console and the
 * Studio Apps offer the same choices; keep the two the same. What differs here: ephemeralREST's own
 * backgrounds ("own"), which are the standard ones, and the cookie its light/dark switch uses.
 *
 * It sets the --ui-* colours every Studio app is drawn with. The person picks one accent; the
 * hover, link, highlight and button-text colours are worked out from it here, for the background
 * they're on, and every text colour meets WCAG AA (4.5:1); web/test/look.test.mjs checks that.
 *
 * The choice is remembered in the `studio_look` cookie so it applies before anything is drawn;
 * the copy that counts is on the server (here, /api/v1/me/look), and sync() catches the
 * cookie up.
 * Someone who has never chosen has no look, and nothing here touches the page.
 */
(function () {
  'use strict';
  if (window.StudioLook) return;

  var STANDARD = { mode: 'system', light: 'own', dark: 'own', accent: 'app', buttons: 'left' };
  var LIGHT = { danger: '#b02f27', success: '#1d6b41', warning: '#7d5200' };
  var DARK = { danger: '#f4a69f', success: '#86d6a8', warning: '#f0c36b' };
  var BACKGROUNDS = {
    light: {
      own: { name: 'Standard', bg: '#f5f7fb', surface: '#ffffff', hover: '#f3f6fc', border: '#e4e9f1', input: '#dce3ee', text: '#243044', label: '#506078', muted: '#5f6c81' },
      linen: { name: 'Linen', bg: '#f1ece2', surface: '#faf7f1', hover: '#f2ede3', border: '#e2d9c8', input: '#d5cab6', text: '#2f2a22', label: '#5c5244', muted: '#6b6050' },
      white: { name: 'White', bg: '#f7f7f8', surface: '#ffffff', hover: '#f0f1f3', border: '#e2e4e8', input: '#cdd1d8', text: '#22252b', label: '#4a505b', muted: '#5f6672' },
      mist: { name: 'Mist', bg: '#e6ecf2', surface: '#f6f9fb', hover: '#eaf0f5', border: '#d2dce6', input: '#bccad7', text: '#212b36', label: '#44525f', muted: '#54616e' },
    },
    dark: {
      own: { name: 'Standard', bg: '#10151f', surface: '#171f2c', hover: '#222d3e', border: '#2c3749', input: '#425169', text: '#e8edf6', label: '#bac8da', muted: '#9eacc0' },
      navy: { name: 'Navy', bg: '#172338', surface: '#1f2e4a', hover: '#283a5a', border: '#31446a', input: '#435a85', text: '#e9eef8', label: '#c2cde2', muted: '#9dabc6' },
      charcoal: { name: 'Charcoal', bg: '#1e1f22', surface: '#292b2f', hover: '#34373c', border: '#404349', input: '#565a62', text: '#ededee', label: '#c9cacd', muted: '#a9abb0' },
      black: { name: 'Black', bg: '#0b0c0e', surface: '#16181b', hover: '#212327', border: '#2c2f34', input: '#464a51', text: '#ececee', label: '#c4c6ca', muted: '#9a9da3' },
    },
  };
  var ACCENTS = [
    ['d64541', 'Red'], ['f58220', 'Orange'], ['e5a50a', 'Amber'], ['2e8b57', 'Green'], ['1f8a8a', 'Teal'], ['2d9cdb', 'Sky'],
    ['4768da', 'Blue'], ['5b4fcf', 'Indigo'], ['8e44ad', 'Purple'], ['d6478f', 'Pink'], ['a34d26', 'Rust'], ['5d6b7e', 'Slate'],
  ];

  // ---- Colour sums ---------------------------------------------------------------------------

  function rgb(hex) { return [1, 3, 5].map(function (i) { return parseInt(hex.slice(i, i + 2), 16); }); }
  function mix(a, b, share) {
    var x = rgb(a), y = rgb(b);
    return '#' + x.map(function (v, i) { return ('0' + Math.round(v + (y[i] - v) * share).toString(16)).slice(-2); }).join('');
  }
  function brightness(hex) {
    var c = rgb(hex).map(function (v) { v /= 255; return v <= 0.04045 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); });
    return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2];
  }
  function contrast(a, b) {
    var x = brightness(a), y = brightness(b);
    return (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05);
  }
  /** `colour`, moved towards `to` only as far as it takes to stand out from every one of `from`. */
  function until(colour, to, from, ratio) {
    for (var i = 0; i <= 50; i++) {
      var tried = mix(colour, to, i / 50);
      if (from.every(function (f) { return contrast(tried, f) >= ratio; })) return tried;
    }
    return to;
  }

  var INK = '#17130d';
  function accentTones(accent, p, mode) {
    var away = mode === 'dark' ? '#ffffff' : '#000000';
    var fill = until(accent, away, [p.surface], 2);
    var on = contrast('#ffffff', fill) >= 4.5 ? '#ffffff' : INK;
    if (contrast(on, fill) < 4.5) { on = '#ffffff'; fill = until(fill, '#000000', [on], 4.5); }
    var hover = mix(fill, '#000000', 0.14);
    if (contrast(on, hover) < 4.5) hover = mix(fill, '#ffffff', 0.18);
    var soft = mix(p.surface, accent, mode === 'dark' ? 0.22 : 0.13);
    var text = until(accent, away, [p.bg, p.surface, p.hover, soft], 4.5);
    return { 'accent': fill, 'accent-hover': hover, 'on-accent': on, 'accent-soft': soft, 'accent-text': text, 'link': text, 'focus': fill + '4d' };
  }

  /** Every --ui-* colour for a look, in light or dark. */
  function tokens(look, mode) {
    var p = BACKGROUNDS[mode][look[mode]], status = mode === 'dark' ? DARK : LIGHT;
    var t = { 'bg': p.bg, 'surface': p.surface, 'surface-hover': p.hover, 'border': p.border, 'input-border': p.input,
      'text': p.text, 'label': p.label, 'muted': p.muted, 'scrollbar': p.text + '38', 'scrollbar-hover': p.text + '6b' };
    Object.keys(status).forEach(function (k) { t[k] = status[k]; t[k + '-soft'] = mix(p.surface, status[k], mode === 'dark' ? 0.16 : 0.1); });
    if (look.accent !== 'app') Object.assign(t, accentTones('#' + look.accent, p, mode));
    return t;
  }

  // ---- The stylesheet ------------------------------------------------------------------------

  // Places the apps put white on the accent, or use the accent itself as text.
  var ON_ACCENT = '.btn--primary, .app-bar__count, .splitter__readout, .badge--active, .stage-step.is-current,' +
    ' .guide-steps li.is-done .guide-steps__mark, .picker__day.is-chosen, .time-button:hover, .visual .gjs-three-bg';
  var ACCENT_TEXT = '.brand__accent, .brand__mark, .row-link:hover, .link-button, .help-topic summary::before, .locked__hub,' +
    ' .inbox-item.is-new .inbox-item__who::before, .icon-picker__item[aria-pressed="true"], .chip[aria-pressed="true"],' +
    ' .library__type[aria-current="true"], .visual .gjs-four-color, .visual .gjs-four-color-h:hover, .visual .gjs-block:hover';
  // Rows of buttons under a form or a section. Buttons in page headings and table rows are already on the right.
  var ROWS = '.actions, .row-actions--left, .inspector__actions, .bank-line__actions, .detail-actions, .sticky-actions, .save-bar,' +
    ' .actions-bar, .box-record__actions';
  // The buttons along the bottom of a popup: the main one first in the page, so at the far end on the right.
  var FEET = '.ui-modal__foot, .modal__foot';

  function under(root, list) { return list.split(/,\s*/).map(function (s) { return root + ' ' + s.trim(); }).join(', '); }
  function vars(t) { return Object.keys(t).map(function (k) { return '--ui-' + k + ':' + t[k]; }).join(';'); }

  function css(look) {
    var out = ':root:root:root{' + vars(tokens(look, 'light')) + '}\n' +
      ':root:root:root[data-theme="dark"]{' + vars(tokens(look, 'dark')) + '}\n' +
      ':root:root .shb{--shb-bg:var(--ui-surface-hover);--shb-text:var(--ui-text);--shb-muted:var(--ui-label);--shb-border:var(--ui-border);--shb-menu:var(--ui-surface);--shb-hover:var(--ui-bg);--shb-accent:var(--ui-accent-text)}\n' +
      ':root:root .shs{--shs-bg:var(--ui-surface);--shs-text:var(--ui-text);--shs-muted:var(--ui-muted);--shs-border:var(--ui-border);--shs-hover:var(--ui-surface-hover);--shs-active:var(--ui-accent-soft);--shs-accent:var(--ui-accent-text)}\n';
    if (look.accent !== 'app') {
      out += ':root{accent-color:var(--ui-accent)}\na{color:var(--ui-link)}\n' +
        under(':root:root', ON_ACCENT) + '{color:var(--ui-on-accent)}\n' +
        under(':root:root', ACCENT_TEXT) + '{color:var(--ui-link)}\n' +
        '.field input:focus,.field select:focus,.field textarea:focus{border-color:var(--ui-accent-text)}\n';
    }
    if (look.buttons === 'left') out += under(':root:root', FEET) + '{justify-content:flex-start}\n';
    if (look.buttons === 'right') {
      out += under(':root:root', FEET) + '{flex-direction:row-reverse;justify-content:flex-start}\n' +
        // A button on its own at the end of a card (Attach a file).
        ':root:root .card > .btn:last-child:not(:first-child){display:flex;width:fit-content;margin-left:auto}\n';
      // No heavier than the apps' own rules, so a row an app lays out specially stays as it is.
      // What's beside the button goes to the other end, so the button stays at the edge.
      out += ':root .opposite{order:-1;margin-left:0;margin-right:auto;text-align:left}\n';
      out += ROWS + '{display:flex;flex-wrap:wrap;justify-content:flex-end}\n' +
        ':where(.form, .form-card, .card) > :where(div:not([class]):has(> .btn:only-child)){text-align:right}\n' +
        ':where(.form, .form-card, .card):where(:not(.auth__card, .auth__card *)) > :where(button.btn){align-self:flex-end}\n';
    }
    return out;
  }

  // ---- Applying it ---------------------------------------------------------------------------

  var root = document.documentElement, dark = matchMedia('(prefers-color-scheme: dark)');
  var sheet = null, current = null;
  // Where the hub and each app remember light or dark, kept in step so their own switches agree.
  var HUB_THEME = 'studio_theme', APP_THEMES = ['eph'];

  function cookie(name, value) {
    document.cookie = name + '=' + encodeURIComponent(value || '') + '; Path=/; Max-Age=' + (value ? 31536000 : 0) +
      '; SameSite=Lax' + (location.protocol === 'https:' ? '; Secure' : '');
  }
  function valid(look) {
    return !!look && /^(light|dark|system)$/.test(look.mode) && Object.hasOwn(BACKGROUNDS.light, look.light) &&
      Object.hasOwn(BACKGROUNDS.dark, look.dark) && /^(app|[0-9a-f]{6})$/.test(look.accent) && /^(left|right)$/.test(look.buttons);
  }
  function pack(look) { return look ? [look.mode, look.light, look.dark, look.accent, look.buttons].join('.') : ''; }
  function read() {
    var m = /(?:^|;\s*)studio_look=([^;]*)/.exec(document.cookie);
    if (!m) return null;
    var p = m[1].split('.'), look = { mode: p[0], light: p[1], dark: p[2], accent: p[3], buttons: p[4] };
    return valid(look) ? look : null;
  }
  function theme() { return current.mode === 'system' ? (dark.matches ? 'dark' : 'light') : current.mode; }

  function applyTheme() {
    var t = theme();
    if (root.dataset.theme !== t) root.dataset.theme = t;
    cookie(HUB_THEME, t);
    APP_THEMES.forEach(function (a) { cookie(a + '_pref_theme', JSON.stringify(t)); });
  }
  function apply(look) {
    current = look;
    if (!sheet) {
      sheet = new CSSStyleSheet();
      document.adoptedStyleSheets = document.adoptedStyleSheets.concat(sheet);
    }
    sheet.replaceSync(look ? css(look) : '');
    if (look) applyTheme();
  }

  var channel = typeof BroadcastChannel === 'function' ? new BroadcastChannel('studio_look') : null;
  /** Use this look from now on, here and in every other open tab. null: the standard look. */
  function set(look) {
    look = valid(look) ? look : null;
    cookie('studio_look', pack(look));
    if (!look && current) {
      // Back to following the computer, everywhere.
      cookie(HUB_THEME, '');
      APP_THEMES.forEach(function (a) { cookie(a + '_pref_theme', ''); });
      apply(null);
      root.dataset.theme = dark.matches ? 'dark' : 'light';
    } else apply(look);
    if (channel) channel.postMessage(look);
    window.dispatchEvent(new CustomEvent('studiolook'));
  }
  /** Catch up with what the server has. */
  function sync(look) { if (pack(look) !== pack(current)) set(look); }

  if (channel) channel.addEventListener('message', function (e) {
    apply(valid(e.data) ? e.data : null);
    if (!current) root.dataset.theme = dark.matches ? 'dark' : 'light';
    window.dispatchEvent(new CustomEvent('studiolook'));
  });
  dark.addEventListener('change', function () { if (current) applyTheme(); });

  // An app's own start-up code may set light or dark from its own memory: put it back. If the
  // person has just pressed the app's light/dark switch, that's a new choice: keep it.
  var pressed = 0;
  ['pointerdown', 'keydown'].forEach(function (type) {
    document.addEventListener(type, function () { pressed = Date.now(); }, true);
  });
  new MutationObserver(function () {
    if (!current) return;
    var now = root.dataset.theme, want = theme();
    if (now === want) return;
    if ((now === 'light' || now === 'dark') && Date.now() - pressed < 1000) {
      set(Object.assign({}, current, { mode: now }));
      if (window.StudioLook.onSwitch) window.StudioLook.onSwitch(now);
    } else root.dataset.theme = want;
  }).observe(root, { attributes: true, attributeFilter: ['data-theme'] });

  window.StudioLook = {
    STANDARD: STANDARD, BACKGROUNDS: BACKGROUNDS, ACCENTS: ACCENTS,
    tokens: tokens, contrast: contrast, css: css, set: set, sync: sync,
    current: function () { return current; }, onSwitch: null,
  };
  if (read()) apply(read());
})();
