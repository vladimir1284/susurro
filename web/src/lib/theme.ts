// System / Light / Dark (spec 03). "system" = no saved value.
export type ThemeChoice = "system" | "light" | "dark";
const KEY = "susurro.theme";

export function savedTheme(): ThemeChoice {
  try {
    const v = localStorage.getItem(KEY);
    return v === "light" || v === "dark" ? v : "system";
  } catch {
    return "system";
  }
}

export function resolveTheme(choice: ThemeChoice, prefersDark: boolean): "light" | "dark" {
  return choice === "system" ? (prefersDark ? "dark" : "light") : choice;
}

export function applyTheme(choice: ThemeChoice): void {
  try {
    if (choice === "system") localStorage.removeItem(KEY);
    else localStorage.setItem(KEY, choice);
  } catch {
    /* storage can be blocked; the choice then lasts until reload */
  }
  const dark = matchMedia("(prefers-color-scheme: dark)").matches;
  const theme = resolveTheme(choice, dark);
  document.documentElement.dataset.theme = theme;
  document.querySelector('meta[name="theme-color"]')?.setAttribute("content", theme === "dark" ? "#0f1115" : "#f4f5f9");
}

/** Follow the OS while the choice is "system". Returns an unsubscribe. */
export function followSystem(): () => void {
  const mq = matchMedia("(prefers-color-scheme: dark)");
  const on = () => {
    if (savedTheme() === "system") applyTheme("system");
  };
  mq.addEventListener("change", on);
  return () => mq.removeEventListener("change", on);
}
