window.BelocitoLanguage = (() => {
  const key = "belocito.language";
  const supported = value => value === "es" || value === "en";
  const preferred = (navigator.languages || [navigator.language])
    .map(value => value.toLowerCase().split("-")[0]).find(supported);
  let selected = preferred || "en";
  try {
    const stored = localStorage.getItem(key);
    if (supported(stored)) selected = stored;
  } catch {}
  return {
    get: () => selected,
    set(value) {
      if (!supported(value)) return;
      selected = value;
      try {
        localStorage.setItem(key, value);
      } catch {}
    },
  };
})();
