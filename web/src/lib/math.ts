function escapeHtml(text: string): string {
  return text
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

const LATEX_SYMBOLS: Array<[RegExp, string]> = [
  [/\\rightarrow|\\to\b/g, '→'],
  [/\\leftarrow\b/g, '←'],
  [/\\leftrightarrow|\\rightleftharpoons\b/g, '⇌'],
  [/\\Rightarrow\b/g, '⇒'],
  [/\\leq|\\le\b/g, '≤'],
  [/\\geq|\\ge\b/g, '≥'],
  [/\\neq|\\ne\b/g, '≠'],
  [/\\approx\b/g, '≈'],
  [/\\pm\b/g, '±'],
  [/\\times\b/g, '×'],
  [/\\cdot\b/g, '·'],
  [/\\div\b/g, '÷'],
  [/\\infty\b/g, '∞'],
  [/\\pi\b/g, 'π'],
  [/\\alpha\b/g, 'α'],
  [/\\beta\b/g, 'β'],
  [/\\gamma\b/g, 'γ'],
  [/\\theta\b/g, 'θ'],
  [/\\Delta\b/g, 'Δ'],
  [/\\Omega\b/g, 'Ω'],
  [/\\mu\b/g, 'μ'],
  [/\\degree|\^\{\\circ\}|\^\\circ/g, '°'],
];

function cleanLatexExpr(expr: string): string {
  let s = expr.trim();
  // \text{...} / \mathrm{...} -> iç metin
  s = s.replace(/\\(?:text|mathrm|mathbf)\{([^{}]+)\}/g, '$1');
  // \frac{a}{b} -> (a)/(b) veya a/b
  s = s.replace(/\\frac\{([^{}]+)\}\{([^{}]+)\}/g, (_, a: string, b: string) => {
    const cleanA = a.trim().includes(' ') || /[+-]/.test(a) ? `(${a.trim()})` : a.trim();
    const cleanB = b.trim().includes(' ') || /[+-]/.test(b) ? `(${b.trim()})` : b.trim();
    return `${cleanA}/${cleanB}`;
  });
  // \sqrt{x} -> √(x) veya √x
  s = s.replace(/\\sqrt\{([^{}]+)\}/g, (_, x: string) =>
    x.trim().length <= 2 ? `√${x.trim()}` : `√(${x.trim()})`
  );
  for (const [re, sym] of LATEX_SYMBOLS) {
    s = s.replace(re, sym);
  }
  // Güvenli HTML escape sonrası <sup> / <sub>
  s = escapeHtml(s);
  s = s.replace(/\^\{([^{}]+)\}/g, '<sup>$1</sup>');
  s = s.replace(/\^([0-9n+-])/g, '<sup>$1</sup>');
  s = s.replace(/_\{([^{}]+)\}/g, '<sub>$1</sub>');
  s = s.replace(/_([0-9a-zA-Z])/g, '<sub>$1</sub>');
  return `<span class="math-inline">${s}</span>`;
}

/**
 * KaTeX'in sırıtan serif fontu olmadan: temiz Unicode + yerleşik Plus Jakarta Sans tipografisiyle
 * varsa ham $...$ / $$...$$ ifadelerini de şık <sup>/<sub> + Unicode'a çevirir.
 */
export function renderRichText(input: string | undefined | null): string {
  const raw = String(input ?? '');
  if (!raw) return '';
  if (!raw.includes('$') && !raw.includes('\\')) {
    return escapeHtml(raw).replace(/\n/g, '<br />');
  }

  const tokenRegex = /(\$\$[\s\S]+?\$\$|\$(?!\s)([^\$\n]+?)(?<!\s)\$)/g;
  let result = '';
  let lastIndex = 0;
  let match: RegExpExecArray | null;

  while ((match = tokenRegex.exec(raw)) !== null) {
    if (match.index > lastIndex) {
      result += escapeHtml(raw.slice(lastIndex, match.index)).replace(/\n/g, '<br />');
    }
    const full = match[0];
    const isDisplay = full.startsWith('$$') && full.endsWith('$$');
    const expr = isDisplay ? full.slice(2, -2).trim() : full.slice(1, -1).trim();

    if (!isDisplay && /^\d+(?:[.,]\d+)?$/.test(expr)) {
      result += escapeHtml(full);
    } else {
      result += cleanLatexExpr(expr);
    }
    lastIndex = tokenRegex.lastIndex;
  }

  if (lastIndex < raw.length) {
    result += escapeHtml(raw.slice(lastIndex)).replace(/\n/g, '<br />');
  }

  return result;
}
