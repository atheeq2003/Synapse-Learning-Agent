import katex from "katex";

/** MathML for a TeX source (KaTeX's accessible output). Throws on invalid TeX. */
export function mathml(source: string, display: boolean): string {
  return katex.renderToString(source, {
    output: "mathml",
    displayMode: display,
    throwOnError: true,
    trust: false,
    strict: "ignore",
  });
}
