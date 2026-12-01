import { lang } from "./i18n";

export function bytes(n: number | null | undefined): string {
  if (n == null) return "—";
  const units = lang === "uk" ? ["Б", "КБ", "МБ", "ГБ", "ТБ"] : ["B", "KB", "MB", "GB", "TB"];
  let value = n;
  let unit = 0;
  while (value >= 1000 && unit < units.length - 1) {
    value /= 1000;
    unit++;
  }
  return `${value.toFixed(value >= 10 || unit === 0 ? 0 : 1)} ${units[unit]}`;
}

/** Memory sizes the way the system shows them (binary units, one decimal). */
export function memory(n: number | null | undefined): string {
  if (n == null) return "—";
  return `${(n / 1024 ** 3).toFixed(1)} ${lang === "uk" ? "ГБ" : "GB"}`;
}

export function tokens(n: number): string {
  return n >= 1000 ? `${(n / 1000).toFixed(n >= 10000 ? 0 : 1)}K` : String(n);
}

export function speed(n: number | null | undefined): string {
  if (n == null) return "—";
  return n >= 10 ? n.toFixed(0) : n.toFixed(1);
}

const relative = new Intl.RelativeTimeFormat(lang, { numeric: "auto" });

export function ago(seconds: number): string {
  const diff = seconds - Date.now() / 1000;
  const abs = Math.abs(diff);
  if (abs < 60) return relative.format(0, "minute");
  if (abs < 3600) return relative.format(Math.round(diff / 60), "minute");
  if (abs < 86400) return relative.format(Math.round(diff / 3600), "hour");
  return relative.format(Math.round(diff / 86400), "day");
}
