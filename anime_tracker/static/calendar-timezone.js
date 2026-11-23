(() => {
  const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  if (!/^[A-Za-z0-9_+/-]{1,64}$/.test(zone || "")) return;

  const entry = `afime_timezone=${zone}`;
  const isCurrent = () => document.cookie.split("; ").includes(entry);
  if (isCurrent()) return;

  document.cookie = `${entry}; Path=/; SameSite=Lax; Max-Age=31536000`;
  if (document.currentScript.hasAttribute("data-refresh") && isCurrent()) location.reload();
})();
