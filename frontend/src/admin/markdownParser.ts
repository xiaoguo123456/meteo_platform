export type InlineNode =
  | { type: 'text'; text: string }
  | { type: 'strong'; children: InlineNode[] }
  | { type: 'em'; children: InlineNode[] }
  | { type: 'del'; children: InlineNode[] }
  | { type: 'code'; text: string }
  | { type: 'link'; text: string; href: string };

export type MarkdownBlock =
  | { type: 'heading'; level: 1 | 2 | 3 | 4; children: InlineNode[] }
  | { type: 'paragraph'; children: InlineNode[] }
  | { type: 'blockquote'; paragraphs: InlineNode[][] }
  | { type: 'list'; ordered: boolean; items: InlineNode[][] }
  | { type: 'table'; headers: InlineNode[][]; rows: InlineNode[][][] }
  | { type: 'code'; lang: string; code: string }
  | { type: 'hr' };

export function isSafeHttpUrl(raw: string): boolean {
  const s = (raw || '').trim();
  return /^https?:\/\/[^\s<>"]+$/i.test(s);
}

/** 清理网页/公众号抓取正文里常见的失效外链图和纯菜单导航链接行，同时完整保留 Markdown 排版语法。 */
export function cleanMarkdownSource(raw?: string): string {
  if (!raw) return '';
  const noImgs = raw
    .replace(/\[!\[[^\]]*\]\([^)]+\)\]\([^)]+\)/g, '')
    .replace(/!\[[^\]]*\]\([^)]+\)/g, '');

  const out: string[] = [];
  let inFence = false;

  for (const rawLine of noImgs.split(/\r?\n/)) {
    const trimmed = rawLine.trim();
    if (/^```/.test(trimmed)) {
      inFence = !inFence;
      out.push(trimmed);
      continue;
    }
    if (inFence) {
      out.push(rawLine);
      continue;
    }
    if (!trimmed) {
      if (out.length > 0 && out[out.length - 1] !== '') out.push('');
      continue;
    }
    // 跳过纯粹由短导航链接拼成的菜单行（例如 "[首页](...) | [产品](...) | [登录](...)"）
    const links = [...trimmed.matchAll(/\[([^\]]{1,40})\]\([^)]+\)/g)];
    if (links.length > 0 && !trimmed.startsWith('|')) {
      const rest = trimmed
        .replace(/\[[^\]]*\]\([^)]+\)/g, '')
        .replace(/[\s*\-+|｜/·•>]+/g, '');
      if (!rest && (links.length >= 2 || (links[0]?.[1]?.length ?? 0) <= 12)) {
        continue;
      }
    }
    out.push(rawLine.replace(/[ \t]+$/g, ''));
  }
  return out.join('\n').trim();
}

export function parseInline(text: string): InlineNode[] {
  const nodes: InlineNode[] = [];
  const tokenRe =
    /`([^`\n]+)`|\[([^\]]+)\]\(([^)\s]+)\)|\*\*\*([^*\n]+)\*\*\*|\*\*([^*\n]+)\*\*|__([^_\n]+)__|~~([^~\n]+)~~|\*([^*\n]+)\*/g;

  let lastIdx = 0;
  for (const m of text.matchAll(tokenRe)) {
    const idx = m.index ?? 0;
    if (idx > lastIdx) {
      nodes.push({ type: 'text', text: text.slice(lastIdx, idx) });
    }
    if (m[1] !== undefined) {
      nodes.push({ type: 'code', text: m[1] });
    } else if (m[2] !== undefined && m[3] !== undefined) {
      const label = m[2].trim();
      const href = m[3].trim();
      if (isSafeHttpUrl(href)) {
        nodes.push({ type: 'link', text: label, href });
      } else {
        nodes.push({ type: 'text', text: label });
      }
    } else if (m[4] !== undefined) {
      nodes.push({ type: 'strong', children: [{ type: 'em', children: parseInline(m[4]) }] });
    } else if (m[5] !== undefined) {
      nodes.push({ type: 'strong', children: parseInline(m[5]) });
    } else if (m[6] !== undefined) {
      nodes.push({ type: 'strong', children: parseInline(m[6]) });
    } else if (m[7] !== undefined) {
      nodes.push({ type: 'del', children: parseInline(m[7]) });
    } else if (m[8] !== undefined) {
      nodes.push({ type: 'em', children: parseInline(m[8]) });
    }
    lastIdx = idx + m[0].length;
  }

  if (lastIdx < text.length) {
    nodes.push({ type: 'text', text: text.slice(lastIdx) });
  }
  return nodes.length > 0 ? nodes : [{ type: 'text', text }];
}

function splitTableRow(line: string): string[] {
  const trimmed = line.trim().replace(/^\|/, '').replace(/\|$/, '');
  return trimmed.split('|').map((cell) => cell.trim());
}

function isTableSeparator(line: string): boolean {
  const trimmed = line.trim();
  if (!trimmed.includes('|') || !trimmed.includes('-')) return false;
  const cells = splitTableRow(trimmed);
  return cells.length > 0 && cells.every((c) => /^:?-{2,}:?$/.test(c));
}

function isBlockStart(lines: string[], idx: number): boolean {
  const line = lines[idx]?.trim() ?? '';
  if (!line) return true;
  if (/^```/.test(line)) return true;
  if (/^#{1,6}\s+/.test(line)) return true;
  if (/^(?:[-*_]\s*){3,}$/.test(line)) return true;
  if (/^>\s?/.test(line)) return true;
  if (/^(?:[-*+•]\s+|\d+[.)]\s+)/.test(line)) return true;
  if (line.includes('|') && idx + 1 < lines.length && isTableSeparator(lines[idx + 1])) return true;
  return false;
}

export function parseMarkdownBlocks(raw?: string): MarkdownBlock[] {
  const cleaned = cleanMarkdownSource(raw);
  if (!cleaned) return [];

  const lines = cleaned.split('\n');
  const blocks: MarkdownBlock[] = [];
  let i = 0;

  while (i < lines.length) {
    const trimmed = lines[i].trim();
    if (!trimmed) {
      i += 1;
      continue;
    }

    // 1. Fenced code block
    const fenceMatch = /^```([a-zA-Z0-9_-]*)\s*$/.exec(trimmed);
    if (fenceMatch) {
      const lang = fenceMatch[1] || '';
      i += 1;
      const codeLines: string[] = [];
      while (i < lines.length && !/^```\s*$/.test(lines[i].trim())) {
        codeLines.push(lines[i]);
        i += 1;
      }
      if (i < lines.length) i += 1;
      blocks.push({ type: 'code', lang, code: codeLines.join('\n') });
      continue;
    }

    // 2. ATX Heading (# ~ ######)
    const headingMatch = /^(#{1,6})\s+(.+?)\s*#*$/.exec(trimmed);
    if (headingMatch) {
      const rawLevel = headingMatch[1].length;
      const level = (rawLevel <= 1 ? 1 : rawLevel === 2 ? 2 : rawLevel === 3 ? 3 : 4) as 1 | 2 | 3 | 4;
      blocks.push({ type: 'heading', level, children: parseInline(headingMatch[2].trim()) });
      i += 1;
      continue;
    }

    // 3. Horizontal rule
    if (/^(?:[-*_]\s*){3,}$/.test(trimmed)) {
      blocks.push({ type: 'hr' });
      i += 1;
      continue;
    }

    // 4. Pipe Table
    if (trimmed.includes('|') && i + 1 < lines.length && isTableSeparator(lines[i + 1])) {
      const headerCells = splitTableRow(trimmed).map((c) => parseInline(c));
      i += 2;
      const rows: InlineNode[][][] = [];
      while (i < lines.length) {
        const rowLine = lines[i].trim();
        if (!rowLine || !rowLine.includes('|')) break;
        const cells = splitTableRow(rowLine);
        while (cells.length < headerCells.length) cells.push('');
        rows.push(cells.slice(0, headerCells.length).map((c) => parseInline(c)));
        i += 1;
      }
      blocks.push({ type: 'table', headers: headerCells, rows });
      continue;
    }

    // 5. Blockquote
    if (/^>\s?/.test(trimmed)) {
      const quoteLines: string[] = [];
      while (i < lines.length && /^>\s?/.test(lines[i].trim())) {
        quoteLines.push(lines[i].trim().replace(/^>\s?/, ''));
        i += 1;
      }
      const paragraphs = quoteLines
        .join('\n')
        .split(/\n{2,}/)
        .map((p) => p.replace(/\n+/g, ' ').trim())
        .filter(Boolean)
        .map((p) => parseInline(p));
      if (paragraphs.length > 0) {
        blocks.push({ type: 'blockquote', paragraphs });
      }
      continue;
    }

    // 6. Unordered / Ordered List
    const ulMatch = /^[-*+•]\s+(.+)$/.exec(trimmed);
    const olMatch = /^\d+[.)]\s+(.+)$/.exec(trimmed);
    if (ulMatch || olMatch) {
      const ordered = Boolean(olMatch);
      const itemRe = ordered ? /^\d+[.)]\s+(.+)$/ : /^[-*+•]\s+(.+)$/;
      const items: InlineNode[][] = [];
      while (i < lines.length) {
        const cur = lines[i].trim();
        const m = itemRe.exec(cur);
        if (!m) break;
        items.push(parseInline(m[1].trim()));
        i += 1;
      }
      blocks.push({ type: 'list', ordered, items });
      continue;
    }

    // 7. Paragraph (consume consecutive plain lines)
    const paraLines: string[] = [trimmed];
    i += 1;
    while (i < lines.length && !isBlockStart(lines, i)) {
      paraLines.push(lines[i].trim());
      i += 1;
    }
    const text = paraLines.join(' ').replace(/\s+/g, ' ').trim();
    if (text) {
      blocks.push({ type: 'paragraph', children: parseInline(text) });
    }
  }

  return blocks;
}
