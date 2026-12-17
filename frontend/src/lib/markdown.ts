// Model output -> safe HTML. Everything passes through DOMPurify: model text
// is untrusted, and this window can talk to a core that will edit files.

import DOMPurify from "dompurify";
import { Marked, type Tokens } from "marked";
import hljs, { escape } from "./highlight";
import { t } from "./i18n";

const marked = new Marked({
  gfm: true,
  breaks: true,
  renderer: {
    code({ text, lang }: Tokens.Code): string {
      const language = (lang ?? "").trim().split(/\s+/)[0].toLowerCase();
      const known = language && hljs.getLanguage(language);
      const body = known ? hljs.highlight(text, { language }).value : escape(text);
      const label = escape(language || "text");
      return (
        `<div class="code-block"><div class="code-head"><span>${label}</span>` +
        `<button type="button" class="copy-code" data-copy>${escape(t("message.copy"))}</button></div>` +
        `<pre><code class="hljs">${body}</code></pre></div>`
      );
    },
  },
});

/** A code block's Copy button, as the renderer above draws it, copies its code. */
export function copyCode(event: MouseEvent): void {
  const button = (event.target as HTMLElement).closest<HTMLButtonElement>("[data-copy]");
  const code = button?.closest(".code-block")?.querySelector("code");
  if (!button || !code) return;
  navigator.clipboard.writeText(code.textContent ?? "");
  button.textContent = t("message.copied");
  setTimeout(() => (button.textContent = t("message.copy")), 1500);
}

DOMPurify.addHook("afterSanitizeAttributes", (node) => {
  if (node.tagName === "A") {
    node.setAttribute("target", "_blank");
    node.setAttribute("rel", "noopener noreferrer");
  }
});

function clean(html: string): string {
  return DOMPurify.sanitize(html, { USE_PROFILES: { html: true }, ADD_ATTR: ["data-copy"] });
}

export function renderMarkdown(text: string): string {
  return clean(marked.parse(text, { async: false }));
}

// An answer still being written, as the html of its top-level blocks. A block that is written keeps its html,
// and so its place in the page: only the last one is drawn again as text arrives. Drawing the whole answer each
// time froze the window for up to 170 ms on a long one. A finished answer is drawn whole (renderMarkdown).
export function blockRenderer(): (text: string) => string[] {
  const written = new Map<string, string>(); // a block's source -> its html
  return (text) => {
    const blocks = marked.lexer(text);
    return blocks.map((block, i) => {
      let html = written.get(block.raw);
      if (html === undefined) {
        html = clean(marked.parser([block]));
        // the last block still grows: its versions are not kept
        if (i < blocks.length - 1) written.set(block.raw, html);
      }
      return html;
    });
  };
}
