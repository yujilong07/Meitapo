// A highlight that slides to the chosen row (the sidebar's place, the open task) instead of
// jumping: one element moved by transform, so it stays one layer and WebKitGTK keeps no
// stale copies behind.

/** Move `hl` over `row` (both inside the same positioned container); hide it when there is
 * no row to show. `instant`: no slide, for the first placing. */
export function place(hl: HTMLElement | undefined, row: Element | null | undefined, instant = false): void {
  if (!hl) return;
  if (!(row instanceof HTMLElement) || row.offsetParent === null) {
    hl.style.opacity = "0";
    return;
  }
  if (instant) hl.style.transition = "none";
  hl.style.opacity = "1";
  hl.style.transform = `translateY(${row.offsetTop}px)`;
  hl.style.height = `${row.offsetHeight}px`;
  if (instant) {
    void hl.offsetHeight; // apply the place before the slide comes back
    hl.style.transition = "";
  }
}
