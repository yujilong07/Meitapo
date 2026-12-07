// A field that opens in place of a text (renaming): it takes the focus and selects its
// text when it appears. `autofocus` is not enough: Svelte applies it only when nothing has
// the focus, and the composer or the menu button usually has it.

/** Svelte action: focus the field and select its text once it is in the page. */
export function focusSelect(node: HTMLInputElement): void {
  queueMicrotask(() => {
    node.focus();
    node.select();
  });
}

/** Enter that only picks a candidate of an input method (CJK, ...) is not "done". */
export function composing(event: KeyboardEvent): boolean {
  return event.isComposing || event.keyCode === 229;
}
