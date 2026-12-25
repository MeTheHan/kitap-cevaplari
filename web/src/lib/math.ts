import katex from 'katex';

function escapeHtml(text: string): string {
  return text
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

/**
 * Metin içindeki $$...$$ (blok) ve $...$ (satır içi) LaTeX formüllerini
 * derleme anında (build-time, 0 KB istemci JS) güvenli KaTeX HTML'e çevirir.
 */
export function renderRichText(input: string | undefined | null): string {
  const raw = String(input ?? '');
  if (!raw) return '';
  if (!raw.includes('$')) {
    return escapeHtml(raw).replace(/\n/g, '<br />');
  }

  // $$...$$ veya $...$ parçalarını ayır (boş olmayan, para birimi olmayan formüller)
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

    // Basit para birimi ($50, $0 gibi) formül olarak algılanmasın
    if (!isDisplay && /^\d+(?:[.,]\d+)?$/.test(expr)) {
      result += escapeHtml(full);
    } else {
      try {
        result += katex.renderToString(expr, {
          displayMode: isDisplay,
          throwOnError: false,
          strict: false,
          output: 'htmlAndMathml',
        });
      } catch {
        result += escapeHtml(full);
      }
    }

    lastIndex = tokenRegex.lastIndex;
  }

  if (lastIndex < raw.length) {
    result += escapeHtml(raw.slice(lastIndex)).replace(/\n/g, '<br />');
  }

  return result;
}
