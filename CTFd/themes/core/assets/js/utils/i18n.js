// Flask-Babel renders the catalog in base.html; unknown messages stay in English.
export function gettext(message, values = {}) {
  const translated = window.init?.translations?.[message] ?? message;
  return translated.replace(/%\((\w+)\)s/g, (placeholder, key) =>
    Object.hasOwn(values, key) ? String(values[key]) : placeholder,
  );
}
