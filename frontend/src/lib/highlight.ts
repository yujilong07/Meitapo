// Code highlighting, shared by the answers and the diffs. highlight.js escapes the text it colours; what
// reaches the page still goes through DOMPurify, as everything that may hold the model's words does.

import DOMPurify from "dompurify";
import hljs from "highlight.js/lib/core";
import bash from "highlight.js/lib/languages/bash";
import c from "highlight.js/lib/languages/c";
import cpp from "highlight.js/lib/languages/cpp";
import css from "highlight.js/lib/languages/css";
import diff from "highlight.js/lib/languages/diff";
import go from "highlight.js/lib/languages/go";
import java from "highlight.js/lib/languages/java";
import javascript from "highlight.js/lib/languages/javascript";
import json from "highlight.js/lib/languages/json";
import markdown from "highlight.js/lib/languages/markdown";
import python from "highlight.js/lib/languages/python";
import rust from "highlight.js/lib/languages/rust";
import sql from "highlight.js/lib/languages/sql";
import typescript from "highlight.js/lib/languages/typescript";
import xml from "highlight.js/lib/languages/xml";
import yaml from "highlight.js/lib/languages/yaml";

const languages = { bash, c, cpp, css, diff, go, java, javascript, json, markdown, python, rust, sql, typescript, xml, yaml };
for (const [name, language] of Object.entries(languages)) hljs.registerLanguage(name, language);
hljs.registerAliases(["sh", "shell", "zsh"], { languageName: "bash" });
hljs.registerAliases(["js", "jsx"], { languageName: "javascript" });
hljs.registerAliases(["ts", "tsx"], { languageName: "typescript" });
hljs.registerAliases(["py"], { languageName: "python" });
hljs.registerAliases(["html", "svg"], { languageName: "xml" });
hljs.registerAliases(["yml"], { languageName: "yaml" });

export default hljs;

export function escape(text: string): string {
  return text.replace(/[&<>"']/g, (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[ch]!);
}

// A file's language by the end of its name, where one of those above fits.
const BY_ENDING: Record<string, string> = {
  py: "python", pyi: "python", js: "javascript", mjs: "javascript", cjs: "javascript", jsx: "javascript",
  ts: "typescript", tsx: "typescript", html: "xml", htm: "xml", svg: "xml", xml: "xml", vue: "xml", svelte: "xml",
  c: "c", h: "c", cc: "cpp", cpp: "cpp", cxx: "cpp", hpp: "cpp", rs: "rust", go: "go", java: "java",
  css: "css", scss: "css", json: "json", md: "markdown", sql: "sql", sh: "bash", bash: "bash", zsh: "bash",
  yml: "yaml", yaml: "yaml",
};

export function languageOf(path: string): string | null {
  const name = path.slice(path.lastIndexOf("/") + 1);
  return BY_ENDING[name.slice(name.lastIndexOf(".") + 1).toLowerCase()] ?? null;
}

/** Lines of one text as safe HTML, one string each. Coloured together, so a string or a comment that runs
 * over lines reads as one. */
export function highlightLines(lines: string[], language: string | null): string[] {
  if (!lines.length) return [];
  // the HTML parser reads a lone carriage return as a newline, which would move every line after it
  const source = lines.map((line) => line.replace(/\r$/, "").replace(/\r/g, "␍")).join("\n");
  const html = DOMPurify.sanitize(language ? hljs.highlight(source, { language, ignoreIllegals: true }).value : escape(source));
  // cut at the newlines: a span open across one is closed there and opened again
  const out: string[] = [];
  const open: string[] = [];
  let line = "";
  for (const part of html.split(/(<[^>]*>|\n)/)) {
    if (part === "\n") {
      out.push(line + "</span>".repeat(open.length));
      line = open.join("");
      continue;
    }
    if (part.startsWith("</")) open.pop();
    else if (part.startsWith("<")) open.push(part);
    line += part;
  }
  out.push(line + "</span>".repeat(open.length));
  return out;
}
