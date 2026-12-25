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
  [/\\angle\b/g, '∠'],
  [/\\perp\b/g, '⊥'],
  [/\\parallel\b/g, '∥'],
  [/\\degree|\^\{\\circ\}|\^\\circ/g, '°'],
];

export function normalizePlainText(input: string | undefined | null): string {
  let s = String(input ?? '');
  if (!s) return '';
  if (!s.includes('\\') && !s.includes('$')) return s;

  s = s.replace(/\$\$([\s\S]+?)\$\$/g, '$1');
  s = s.replace(/\$(?!\d+(?:[.,]\d+)?\b)([^$\n]*?)\$/g, '$1');
  s = s.replace(/(?<=[\w})°])\$/g, '');

  s = s.replace(/\\(?:text|mathrm|mathbf|operatorname)\{([^{}]+)\}/g, '$1');
  s = s.replace(/\\widehat\{([^{}]+)\}/g, '∠$1');
  s = s.replace(/\\overline\{([^{}]+)\}/g, '$1');
  s = s.replace(/\\vec\{([^{}]+)\}/g, '$1⃗');
  s = s.replace(/\\left|\\right/g, '');

  for (const [re, sym] of LATEX_SYMBOLS) {
    s = s.replace(re, sym);
  }

  for (let pass = 0; pass < 4; pass++) {
    const before = s;
    s = s.replace(/\\sqrt\[([^{}]+)\]\{([^{}]+)\}/g, '($2)^(1/$1)');
    s = s.replace(/\\sqrt\{([^{}]+)\}/g, (_, x: string) => {
      const inner = x.trim();
      return inner.length <= 2 ? `√${inner}` : `√(${inner})`;
    });
    s = s.replace(/\\frac\{([^{}]+)\}\{([^{}]+)\}/g, (_, a: string, b: string) => {
      const ca = a.trim();
      const cb = b.trim();
      const na = /[+\-\s]/.test(ca) && !ca.startsWith('(') ? `(${ca})` : ca;
      const nb = /[+\-\s]/.test(cb) && !cb.startsWith('(') ? `(${cb})` : cb;
      return `${na}/${nb}`;
    });
    if (s === before) break;
  }

  return s;
}

/**
 * Tüm metindeki çıplak veya $...$ içindeki LaTeX ifadelerini (\frac, \sqrt, \widehat, \Omega vb.)
 * temiz Unicode + yerel Plus Jakarta Sans <sup>/<sub> formatına çevirir.
 */
export function renderRichText(input: string | undefined | null): string {
  const raw = String(input ?? '');
  if (!raw) return '';
  if (!raw.includes('\\') && !raw.includes('$') && !raw.includes('^') && !raw.includes('_')) {
    return escapeHtml(raw).replace(/\n/g, '<br />');
  }
  const s = normalizePlainText(raw);
  let html = escapeHtml(s);
  html = html.replace(/\^\{([^{}]+)\}/g, '<sup>$1</sup>');
  html = html.replace(/([a-zA-Z0-9)])\^([0-9n+-])/g, '$1<sup>$2</sup>');
  html = html.replace(/_\{([^{}]+)\}/g, '<sub>$1</sub>');
  html = html.replace(/([A-Za-z0-9)])_([0-9])/g, '$1<sub>$2</sub>');
  html = html.replace(/\n/g, '<br />');
  return html;
}
