import { Fragment, useMemo, type ReactNode } from 'react';
import { parseMarkdownBlocks, type InlineNode, type MarkdownBlock } from './markdownParser';

function renderInlineNodes(nodes: InlineNode[], prefix: string): ReactNode[] {
  return nodes.map((node, idx) => {
    const key = `${prefix}-${idx}`;
    switch (node.type) {
      case 'text':
        return <Fragment key={key}>{node.text}</Fragment>;
      case 'code':
        return <code key={key}>{node.text}</code>;
      case 'strong':
        return <strong key={key}>{renderInlineNodes(node.children, key)}</strong>;
      case 'em':
        return <em key={key}>{renderInlineNodes(node.children, key)}</em>;
      case 'del':
        return <del key={key}>{renderInlineNodes(node.children, key)}</del>;
      case 'link':
        return (
          <a key={key} href={node.href} target="_blank" rel="noopener noreferrer">
            {node.text}
          </a>
        );
    }
  });
}

function renderBlock(block: MarkdownBlock, idx: number): ReactNode {
  const key = `b-${idx}`;
  switch (block.type) {
    case 'heading': {
      const children = renderInlineNodes(block.children, key);
      if (block.level === 1) return <h1 key={key}>{children}</h1>;
      if (block.level === 2) return <h2 key={key}>{children}</h2>;
      if (block.level === 3) return <h3 key={key}>{children}</h3>;
      return <h4 key={key}>{children}</h4>;
    }
    case 'paragraph':
      return <p key={key}>{renderInlineNodes(block.children, key)}</p>;
    case 'hr':
      return <hr key={key} />;
    case 'code':
      return (
        <pre key={key}>
          <code>{block.code}</code>
        </pre>
      );
    case 'blockquote':
      return (
        <blockquote key={key}>
          {block.paragraphs.map((p, pi) => (
            <p key={`${key}-q-${pi}`}>{renderInlineNodes(p, `${key}-q-${pi}`)}</p>
          ))}
        </blockquote>
      );
    case 'list': {
      const Tag = block.ordered ? 'ol' : 'ul';
      return (
        <Tag key={key}>
          {block.items.map((item, li) => (
            <li key={`${key}-li-${li}`}>{renderInlineNodes(item, `${key}-li-${li}`)}</li>
          ))}
        </Tag>
      );
    }
    case 'table':
      return (
        <div key={key} className="admin-md-table-wrap">
          <table>
            <thead>
              <tr>
                {block.headers.map((h, hi) => (
                  <th key={`${key}-th-${hi}`}>{renderInlineNodes(h, `${key}-th-${hi}`)}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {block.rows.map((row, ri) => (
                <tr key={`${key}-tr-${ri}`}>
                  {row.map((cell, ci) => (
                    <td key={`${key}-td-${ri}-${ci}`}>{renderInlineNodes(cell, `${key}-td-${ri}-${ci}`)}</td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      );
  }
}

export function MarkdownBody({ content }: { content?: string }) {
  const blocks = useMemo(() => parseMarkdownBlocks(content), [content]);
  if (blocks.length === 0) {
    return <p className="admin-sub-val">暂无正文</p>;
  }
  return <div className="admin-md-body">{blocks.map(renderBlock)}</div>;
}
