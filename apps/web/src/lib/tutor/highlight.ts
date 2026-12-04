// Shiki, bundled: the grammars and themes are imported from the package (no CDN, no fetch).
// Only the languages listed here are loaded; any other fence shows as plain text.
import type { HighlighterCore } from "shiki/core";

const LANGS: Readonly<Record<string, () => Promise<unknown>>> = {
  python: () => import("shiki/langs/python.mjs"),
  typescript: () => import("shiki/langs/typescript.mjs"),
  javascript: () => import("shiki/langs/javascript.mjs"),
  tsx: () => import("shiki/langs/tsx.mjs"),
  json: () => import("shiki/langs/json.mjs"),
  bash: () => import("shiki/langs/bash.mjs"),
  sql: () => import("shiki/langs/sql.mjs"),
  yaml: () => import("shiki/langs/yaml.mjs"),
  html: () => import("shiki/langs/html.mjs"),
  css: () => import("shiki/langs/css.mjs"),
  rust: () => import("shiki/langs/rust.mjs"),
  go: () => import("shiki/langs/go.mjs"),
  java: () => import("shiki/langs/java.mjs"),
  c: () => import("shiki/langs/c.mjs"),
  cpp: () => import("shiki/langs/cpp.mjs"),
};

const ALIASES: Readonly<Record<string, string>> = {
  py: "python",
  ts: "typescript",
  js: "javascript",
  sh: "bash",
  shell: "bash",
  zsh: "bash",
  yml: "yaml",
  "c++": "cpp",
};

/** The grammar a fence's language names, or null when it has none here. */
export function languageOf(fence: string | undefined): string | null {
  const name = (fence ?? "").toLowerCase();
  const canonical = ALIASES[name] ?? name;
  return canonical in LANGS ? canonical : null;
}

let highlighter: Promise<HighlighterCore> | undefined;

function load(): Promise<HighlighterCore> {
  highlighter ??= (async () => {
    const [{ createHighlighterCore }, { createJavaScriptRegexEngine }, light, dark] = await Promise.all([
      import("shiki/core"),
      import("shiki/engine/javascript"),
      import("shiki/themes/github-light.mjs"),
      import("shiki/themes/github-dark.mjs"),
    ]);
    return createHighlighterCore({
      themes: [light.default, dark.default],
      langs: [],
      engine: createJavaScriptRegexEngine(),
    });
  })();
  return highlighter;
}

/** HTML for the code, coloured with CSS variables for the light and dark themes. Shiki escapes the code. */
export async function highlight(code: string, language: string): Promise<string> {
  const core = await load();
  if (!core.getLoadedLanguages().includes(language)) {
    const grammar = LANGS[language];
    if (grammar === undefined) throw new Error("unknown language");
    const loaded = (await grammar()) as { default: Parameters<HighlighterCore["loadLanguage"]>[0] };
    await core.loadLanguage(loaded.default);
  }
  return core.codeToHtml(code, {
    lang: language,
    themes: { light: "github-light", dark: "github-dark" },
    defaultColor: false,
  });
}
