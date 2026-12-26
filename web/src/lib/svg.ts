import { normalizePlainText } from './math';

/**
 * Sanitizes an LLM-generated SVG and adapts its hardcoded light-theme colors
 * to CSS custom properties so it blends natively into both Light and Dark themes.
 */
export function prepareThemedSvg(rawSvg: string): string {
  if (!rawSvg || typeof rawSvg !== 'string') return '';

  let s = rawSvg
    .trim()
    .replace(/^```(?:svg|xml|html)?\s*/i, '')
    .replace(/\s*```$/, '');

  const match = s.match(/<svg\b[\s\S]*?<\/svg>/i);
  if (!match) return '';
  let svg = match[0];

  // 1. Strip dangerous tags & event handlers
  svg = svg
    .replace(/<\s*(script|foreignObject|iframe|object|embed|style|link)[^>]*>[\s\S]*?<\s*\/\s*\1\s*>/gi, '')
    .replace(/<\s*(script|foreignObject|iframe|object|embed|style|link)[^>]*\/?\s*>/gi, '')
    .replace(/\son[a-z]+\s*=\s*("[^"]*"|'[^']*'|[^\s>]+)/gi, '')
    .replace(/javascript\s*:/gi, '');

  // 2. Strip full-canvas white background <rect> tags (including typos like width='100% ' or '100%H')
  svg = svg.replace(/<rect\b[^>]*\/?\s*>/gi, (tag) => {
    const isWhiteFill = /\bfill\s*=\s*["']\s*(?:#fff|#ffffff|white)\s*["']/i.test(tag);
    if (!isWhiteFill) return tag;
    const isFullWidth = /\bwidth\s*=\s*["']\s*(?:100%[^"']*|[4-9]\d\d(?:\.\d+)?(?:px)?)\s*["']/i.test(tag);
    const isFullHeight = /\bheight\s*=\s*["']\s*(?:100%[^"']*|[2-9]\d\d(?:\.\d+)?(?:px)?)\s*["']/i.test(tag);
    const hasSmallOffset =
      !/\bx\s*=\s*["']\s*[1-9]/i.test(tag) && !/\by\s*=\s*["']\s*[1-9]/i.test(tag);
    const hasNoStroke =
      !/\bstroke\s*=\s*["'](?!none)[^"']+["']/i.test(tag);
    if (isFullWidth && isFullHeight && hasSmallOffset && hasNoStroke) {
      return '';
    }
    return tag;
  });

  // 3. Remap neutral / pastel colors to theme-aware CSS variables
  const fillMap: Record<string, string> = {
    '#000': 'var(--svg-ink)',
    '#000000': 'var(--svg-ink)',
    'black': 'var(--svg-ink)',
    '#0f172a': 'var(--svg-ink)',
    '#111': 'var(--svg-ink)',
    '#111827': 'var(--svg-ink)',
    '#1e293b': 'var(--svg-ink)',
    '#334155': 'var(--svg-ink)',
    '#374151': 'var(--svg-ink)',
    '#475569': 'var(--svg-muted)',
    '#64748b': 'var(--svg-muted)',
    '#6b7280': 'var(--svg-muted)',
    '#71717a': 'var(--svg-muted)',
    'gray': 'var(--svg-muted)',
    'grey': 'var(--svg-muted)',
    '#94a3b8': 'var(--svg-muted)',
    '#cbd5e1': 'var(--svg-border)',
    '#d1d5db': 'var(--svg-border)',
    '#e2e8f0': 'var(--svg-panel)',
    '#e5e7eb': 'var(--svg-panel)',
    '#f1f5f9': 'var(--svg-surface)',
    '#f3f4f6': 'var(--svg-surface)',
    '#f8fafc': 'var(--svg-surface)',
    '#f9fafb': 'var(--svg-surface)',
    '#fafafa': 'var(--svg-surface)',
    // Soft pastels -> adaptive tints so dark ink stays high-contrast in both themes
    '#fca5a5': 'var(--svg-tint-red)',
    '#fecaca': 'var(--svg-tint-red)',
    '#fee2e2': 'var(--svg-tint-red)',
    '#86efac': 'var(--svg-tint-green)',
    '#bbf7d0': 'var(--svg-tint-green)',
    '#dcfce7': 'var(--svg-tint-green)',
    '#93c5fd': 'var(--svg-tint-blue)',
    '#bfdbfe': 'var(--svg-tint-blue)',
    '#dbeafe': 'var(--svg-tint-blue)',
    '#fed7aa': 'var(--svg-tint-amber)',
    '#fde68a': 'var(--svg-tint-amber)',
    '#fde047': 'var(--svg-tint-amber)',
    '#fef3c7': 'var(--svg-tint-amber)',
    '#e9d5ff': 'var(--svg-tint-purple)',
    '#ddd6fe': 'var(--svg-tint-purple)',
  };

  const strokeMap: Record<string, string> = {
    '#000': 'var(--svg-ink)',
    '#000000': 'var(--svg-ink)',
    'black': 'var(--svg-ink)',
    '#0f172a': 'var(--svg-ink)',
    '#111827': 'var(--svg-ink)',
    '#1e293b': 'var(--svg-ink)',
    '#334155': 'var(--svg-ink)',
    '#475569': 'var(--svg-muted)',
    '#64748b': 'var(--svg-muted)',
    '#94a3b8': 'var(--svg-border-strong)',
    '#cbd5e1': 'var(--svg-border)',
    '#e2e8f0': 'var(--svg-border)',
    '#2563eb': 'var(--svg-blue)',
    '#3b82f6': 'var(--svg-blue)',
    '#dc2626': 'var(--svg-red)',
    '#ef4444': 'var(--svg-red)',
    '#16a34a': 'var(--svg-green)',
    '#22c55e': 'var(--svg-green)',
  };

  svg = svg.replace(/\bfill\s*=\s*(["'])([^"']+)\1/gi, (full, q, val) => {
    const mapped = fillMap[val.trim().toLowerCase()];
    return mapped ? `fill=${q}${mapped}${q}` : full;
  });

  svg = svg.replace(/\bstroke\s*=\s*(["'])([^"']+)\1/gi, (full, q, val) => {
    const mapped = strokeMap[val.trim().toLowerCase()];
    return mapped ? `stroke=${q}${mapped}${q}` : full;
  });

  // 4. Normalize font-family attributes to app font
  svg = svg.replace(
    /\bfont-family\s*=\s*(["'])[^"']+\1/gi,
    'font-family="Plus Jakarta Sans, system-ui, sans-serif"'
  );

  // 5. Clean any stray raw LaTeX inside <text>...</text> (preserving XML entities like &alpha;)
  svg = svg.replace(/(<text\b[^>]*>)([\s\S]*?)(<\/text>)/gi, (_m, open, inner, close) => {
    if (!inner.includes('\\') && !inner.includes('$')) return `${open}${inner}${close}`;
    // Skip nested tags if present
    if (inner.includes('<')) return `${open}${inner}${close}`;
    return `${open}${normalizePlainText(inner)}${close}`;
  });

  // 6. Ensure responsive root attributes & crisp rendering
  svg = svg.replace(/<svg\b([^>]*)>/i, (_m, attrs: string) => {
    let cleaned = attrs
      .replace(/\bwidth\s*=\s*["'][^"']*["']/gi, '')
      .replace(/\bheight\s*=\s*["'][^"']*["']/gi, '');
    if (!/\brole\s*=/i.test(cleaned)) {
      cleaned += ' role="img"';
    }
    if (!/\bshape-rendering\s*=/i.test(cleaned)) {
      cleaned += ' shape-rendering="geometricPrecision"';
    }
    return `<svg${cleaned}>`;
  });

  return svg.trim();
}
