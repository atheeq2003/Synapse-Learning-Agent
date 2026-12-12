import AxeBuilder from "@axe-core/playwright";
import type { Page } from "@playwright/test";

// Shared checks for the accessibility specs: WCAG 2.1 AA with axe, 44px touch targets, reflow without
// sideways scroll, and the colour scheme a test runs in. The theme is set before the page loads, through
// the same storage key the theme menu writes.

export const WCAG_AA = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"];
export const DESKTOP = { width: 1440, height: 900 };
export const PHONE = { width: 390, height: 844 };

export type Scheme = "light" | "dark";

export async function useScheme(page: Page, scheme: Scheme): Promise<void> {
  await page.addInitScript((value) => window.localStorage.setItem("synapse-theme", value), scheme);
}

/** The WCAG 2.1 AA violations on the page, or inside `include` when given, as "rule: selectors". */
export async function axeViolations(page: Page, include?: string): Promise<string[]> {
  const builder = new AxeBuilder({ page }).withTags(WCAG_AA);
  const results = await (include ? builder.include(include) : builder).analyze();
  return results.violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target.join(" ")).join(", ")}`);
}

/** Visible, focusable controls under 44px in either direction. Visually hidden text is skipped. */
export async function smallTargets(page: Page): Promise<string[]> {
  return page.evaluate(() => {
    const selector =
      "a[href], button, input, select, textarea, [role='button'], [role='link'], [role='tab'], [role='switch'], [role='checkbox'], [role='radio'], [role='menuitem']";
    const small: string[] = [];
    for (const el of document.querySelectorAll<HTMLElement>(selector)) {
      const style = getComputedStyle(el);
      if (style.visibility === "hidden" || style.display === "none") continue;
      if (el instanceof HTMLInputElement && el.type === "hidden") continue;
      if (el.closest(".react-flow")) continue;
      const box = el.getBoundingClientRect();
      if (box.width <= 1 || box.height <= 1) continue;
      if (box.width < 44 || box.height < 44) {
        const label = (el.getAttribute("aria-label") ?? el.textContent ?? "").trim().slice(0, 40);
        small.push(`${el.tagName.toLowerCase()} "${label}" ${Math.round(box.width)}x${Math.round(box.height)}`);
      }
    }
    return small;
  });
}

/** How far the page is wider than the window; 0 means nothing scrolls sideways. */
export async function sidewaysScroll(page: Page): Promise<number> {
  return page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  );
}
