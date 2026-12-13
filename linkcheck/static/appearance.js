(() => {
  'use strict';

  // This script runs before the stylesheets, so saved colors apply on first paint.
  const storageKey = 'xelavie-link-check.appearance.v1';
  const themes = Object.freeze([
    { id: 'checker', name: 'Checker', description: 'Bisherige Darstellung', background: '#090f16' },
    { id: 'classic', name: 'Graphit', description: 'Dunkles Blaugrau · Türkis', background: '#10171c' },
    { id: 'black', name: 'Black', description: 'Schwarz · Silber', background: '#000000' },
    { id: 'cinema', name: 'Cinema', description: 'Bordeaux · Gold', background: '#10090d' },
    { id: 'signal', name: 'Signal', description: 'Studioblau · Cyan', background: '#071017' },
    { id: 'oled-ruby', name: 'OLED Ruby', description: 'Reines Schwarz · Rubinrot', background: '#000000' },
    { id: 'oled-ice', name: 'OLED Ice', description: 'Reines Schwarz · Eisblau', background: '#000000' },
    { id: 'oled-emerald', name: 'OLED Emerald', description: 'Reines Schwarz · Smaragdgrün', background: '#000000' },
    { id: 'glass-light', name: 'Glas Hell', description: 'Milchglas · Hellblau', background: '#dce7f2' },
    { id: 'glass-dark', name: 'Glas Dunkel', description: 'Graphitglas · Silber', background: '#080809' },
    { id: 'glass-ember', name: 'Ember Glas', description: 'Rauchglas · Rot · Eisblau', background: '#14151d' },
  ]);

  function normalize(value) {
    const strength = value?.glassStrength;
    return {
      theme: themes.some(theme => theme.id === value?.theme) ? value.theme : 'checker',
      pattern: value?.pattern === true,
      dimText: value?.dimText === true,
      glassStrength: typeof strength === 'number' && Number.isFinite(strength)
        ? Math.round(Math.max(0, Math.min(100, strength))) : 60,
    };
  }

  function read() {
    try { return normalize(JSON.parse(window.localStorage.getItem(storageKey))); }
    catch { return normalize(null); }
  }

  let settings = read();
  let initialized = false;

  function apply() {
    const root = document.documentElement;
    if (root) {
      root.dataset.theme = settings.theme;
      root.dataset.themePattern = String(settings.pattern && ['cinema', 'signal'].includes(settings.theme));
      root.dataset.themeDim = String(settings.dimText && settings.theme.startsWith('oled-'));
      root.dataset.glassStrength = String(settings.glassStrength);
    }
    const scheme = document.querySelector('meta[name="color-scheme"]');
    if (scheme) scheme.content = settings.theme === 'glass-light' ? 'light' : 'dark';
    const color = document.querySelector('meta[name="theme-color"]');
    if (color) color.content = themes.find(theme => theme.id === settings.theme).background;
  }

  function syncControls() {
    document.querySelectorAll('[data-appearance-theme]').forEach(button => {
      const selected = button.dataset.appearanceTheme === settings.theme;
      button.setAttribute('aria-pressed', String(selected));
      const check = button.querySelector('.appearance-check');
      if (check) check.textContent = selected ? '✓' : '';
    });
    const pattern = document.getElementById('appearance-pattern');
    if (pattern) {
      pattern.checked = settings.pattern;
      const label = pattern.closest('label');
      if (label) label.hidden = !['cinema', 'signal'].includes(settings.theme);
    }
    const dim = document.getElementById('appearance-dim');
    if (dim) {
      dim.checked = settings.dimText;
      const label = dim.closest('label');
      if (label) label.hidden = !settings.theme.startsWith('oled-');
    }
    const glass = document.getElementById('appearance-glass');
    if (glass) glass.hidden = !settings.theme.startsWith('glass-');
    const strength = document.getElementById('appearance-glass-strength');
    if (strength) {
      strength.value = String(settings.glassStrength);
      strength.setAttribute('aria-valuetext', `${settings.glassStrength} Prozent`);
    }
    const output = document.getElementById('appearance-glass-value');
    if (output) output.textContent = `${settings.glassStrength} %`;
  }

  function announce(message) {
    const status = document.getElementById('appearance-status');
    if (status) status.textContent = message;
  }

  function save(changes) {
    settings = normalize({ ...settings, ...changes });
    apply();
    syncControls();
    let message = 'Darstellung in diesem Browser gespeichert.';
    try { window.localStorage.setItem(storageKey, JSON.stringify(settings)); }
    catch { message = 'Darstellung für diese Sitzung übernommen. Der Browser erlaubt das Speichern nicht.'; }
    announce(message);
  }

  function initializeControls() {
    if (initialized) return;
    initialized = true;
    const choices = document.getElementById('appearance-themes');
    if (choices) {
      const fragment = document.createDocumentFragment();
      themes.forEach(theme => {
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'appearance-choice';
        button.dataset.appearanceTheme = theme.id;
        const swatch = document.createElement('span');
        swatch.className = 'appearance-swatch';
        swatch.setAttribute('aria-hidden', 'true');
        const name = document.createElement('span');
        name.className = 'appearance-name';
        name.textContent = theme.name;
        const check = document.createElement('span');
        check.className = 'appearance-check';
        check.setAttribute('aria-hidden', 'true');
        name.append(check);
        const description = document.createElement('small');
        description.textContent = theme.description;
        button.append(swatch, name, description);
        button.addEventListener('click', () => save({ theme: theme.id }));
        fragment.append(button);
      });
      choices.replaceChildren(fragment);
    }
    const pattern = document.getElementById('appearance-pattern');
    if (pattern) pattern.addEventListener('change', () => save({ pattern: pattern.checked }));
    const dim = document.getElementById('appearance-dim');
    if (dim) dim.addEventListener('change', () => save({ dimText: dim.checked }));
    const strength = document.getElementById('appearance-glass-strength');
    if (strength) strength.addEventListener('input', () => save({ glassStrength: Number(strength.value) }));
    syncControls();
  }

  window.addEventListener('storage', event => {
    if (event.key !== storageKey && event.key !== null) return;
    try {
      if (event.storageArea && event.storageArea !== window.localStorage) return;
    } catch { /* Storage may be disabled; applying the fallback still works. */ }
    settings = read();
    apply();
    syncControls();
    announce('Darstellung mit den Einstellungen dieses Browsers abgeglichen.');
  });

  apply();
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initializeControls, { once: true });
  } else {
    initializeControls();
  }
})();
