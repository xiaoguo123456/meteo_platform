import assert from 'node:assert/strict';
import { cleanMarkdownSource, parseInline, parseMarkdownBlocks } from '../src/admin/markdownParser';

// 1. 清理爬虫残留图片与纯菜单导航行，保留正文与表格
const noisy = [
  '[![logo](https://img.example.com/logo.png)](https://example.com)',
  '[首页](https://example.com) | [产品](https://example.com/p) | [登录](https://example.com/login)',
  '',
  '## 山东现货市场复盘',
  '2026年5月日前均价 **263.82** 元/MWh，详见 [公告原文](https://example.com/doc) 与 [危险链接](javascript:alert(1))。',
  '',
  '> 核心结论：午间光伏大发压低竞价空间。',
  '',
  '- 风电均价：`210.5` 元/MWh',
  '- 光伏均价：~~260~~ *198.2* 元/MWh',
  '',
  '| 省份 | 日前均价 | 单位 |',
  '| --- | --- | --- |',
  '| 山东 | 263.82 | 元/MWh |',
  '| 四川 | 185.00 | 元/MWh |',
  '',
  '```python',
  'spread = da_price - rt_price',
  '```',
  '',
  '---',
].join('\n');

const cleaned = cleanMarkdownSource(noisy);
assert.ok(!cleaned.includes('logo.png'), '应剔除图片标记');
assert.ok(!cleaned.includes('[登录]'), '应剔除纯导航链接行');
assert.ok(cleaned.includes('## 山东现货市场复盘'), '应保留 Markdown 标题');

const blocks = parseMarkdownBlocks(noisy);
assert.equal(blocks.length, 7);
assert.equal(blocks[0].type, 'heading');
assert.equal(blocks[0].type === 'heading' && blocks[0].level, 2);

assert.equal(blocks[1].type, 'paragraph');
if (blocks[1].type === 'paragraph') {
  const linkNodes = blocks[1].children.filter((n) => n.type === 'link');
  assert.equal(linkNodes.length, 1, '仅允许 http/https 安全外链');
  assert.equal(linkNodes[0].type === 'link' && linkNodes[0].href, 'https://example.com/doc');
  assert.ok(
    blocks[1].children.some((n) => n.type === 'text' && n.text.includes('危险链接')),
    'javascript: 协议链接应降级为纯文本',
  );
}

assert.equal(blocks[2].type, 'blockquote');
assert.equal(blocks[3].type, 'list');
assert.equal(blocks[3].type === 'list' && blocks[3].items.length, 2);

assert.equal(blocks[4].type, 'table');
if (blocks[4].type === 'table') {
  assert.equal(blocks[4].headers.length, 3);
  assert.equal(blocks[4].rows.length, 2);
}

assert.equal(blocks[5].type, 'code');
assert.equal(blocks[6].type, 'hr');

// 2. 行内解析校验
const inlines = parseInline('普通 **加粗** 与 `code` 及 *斜体*');
assert.ok(inlines.some((n) => n.type === 'strong'));
assert.ok(inlines.some((n) => n.type === 'code' && n.text === 'code'));
assert.ok(inlines.some((n) => n.type === 'em'));

console.log('markdownParser.test.ts 通过');
