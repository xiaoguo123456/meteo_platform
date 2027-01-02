/**
 * 轻量级无头浏览器 UI 布局冒烟检查（零外部依赖，直接基于 Node 22 原生 WebSocket + Chrome DevTools Protocol）。
 *
 * 用法：
 *   npm run build && npm run smoke:ui
 *
 * 巡检范围（桌面 1280x800 + 窄屏 820x900）：
 *   - #station（站点预测 + 四模型融合与电价联动 + 悬停稳定性）
 *   - #price（单省行情 / 日前预测与储能 / DART 价差分析）
 *   - #outlook（全国新能源态势）
 *   - #vpp（储能虚拟电厂体验沙盒）
 *
 * 门禁检查项：
 *   1. 零未捕获 JS 异常、零 React ErrorBoundary 崩溃；
 *   2. 页面无横向溢出（scrollWidth <= innerWidth + 2）；
 *   3. 图表容器无内部溢出（scrollHeight <= clientHeight + 2）；
 *   4. 所有 <svg viewBox="0 0 100 100"> 严格约束在其父容器内且高度合理（杜绝 1:1 纵横比撑高）；
 *   5. 卡片内部相邻块级兄弟元素无垂直重叠，且卡片头部与下一区块间距 >= 8px；
 *   6. 鼠标悬停 StationTradingCard 图表时图框零垂直跳动。
 */
import { execFileSync, spawn } from 'node:child_process';
import { existsSync, mkdirSync, readFileSync, rmSync, statSync, writeFileSync } from 'node:fs';
import http from 'node:http';
import { tmpdir } from 'node:os';
import { dirname, extname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { resolveMockApi } from './ui-smoke-fixtures.mjs';

const __dirname = dirname(fileURLToPath(import.meta.url));
const FRONTEND_ROOT = resolve(__dirname, '..');
const DIST_DIR = join(FRONTEND_ROOT, 'dist');
const ARTIFACT_DIR = join(FRONTEND_ROOT, '.smoke-artifacts');

const MIME = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'application/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.png': 'image/png',
  '.jpg': 'image/jpeg',
  '.webp': 'image/webp',
  '.json': 'application/json; charset=utf-8',
  '.woff2': 'font/woff2',
  '.woff': 'font/woff',
};

function findChromeBinary() {
  const candidates = [
    process.env.CHROME_BIN,
    'google-chrome',
    'google-chrome-stable',
    'chromium',
    'chromium-browser',
    '/usr/bin/google-chrome',
    '/usr/bin/chromium',
    '/usr/bin/chromium-browser',
  ].filter(Boolean);

  for (const bin of candidates) {
    if (bin.startsWith('/')) {
      if (existsSync(bin)) return bin;
      continue;
    }
    try {
      const resolved = execFileSync('which', [bin], { encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'] }).trim();
      if (resolved) return resolved;
    } catch {
      // continue
    }
  }
  throw new Error('未找到可用的 Chrome/Chromium 可执行文件，请设置环境变量 CHROME_BIN 或安装 google-chrome/chromium。');
}

function startStaticAndMockServer() {
  if (!existsSync(join(DIST_DIR, 'index.html'))) {
    throw new Error(`未找到构建产物 ${DIST_DIR}/index.html，请先运行 npm run build。`);
  }
  return new Promise((resolveServer, reject) => {
    const server = http.createServer((req, res) => {
      const rawUrl = req.url || '/';
      const urlPath = rawUrl.split('?')[0];
      if (urlPath.startsWith('/api/')) {
        const mock = resolveMockApi(rawUrl);
        if (mock.binary) {
          res.writeHead(mock.status ?? 200, {
            'Content-Type': mock.contentType || 'application/octet-stream',
            'Cache-Control': 'no-store',
            ...(mock.headers || {}),
          });
          res.end(mock.binary);
          return;
        }
        res.writeHead(mock.status ?? 200, {
          'Content-Type': 'application/json; charset=utf-8',
          'Cache-Control': 'no-store',
          ...(mock.headers || {}),
        });
        res.end(JSON.stringify(mock.json ?? {}));
        return;
      }

      const rel = urlPath === '/' ? 'index.html' : urlPath.replace(/^\/+/, '');
      let filePath = join(DIST_DIR, rel);
      if (!existsSync(filePath) || statSync(filePath).isDirectory()) {
        filePath = join(DIST_DIR, 'index.html');
      }
      const ext = extname(filePath);
      res.writeHead(200, {
        'Content-Type': MIME[ext] || 'application/octet-stream',
        'Cache-Control': 'no-store',
      });
      res.end(readFileSync(filePath));
    });
    server.on('error', reject);
    server.listen(0, '127.0.0.1', () => {
      const addr = server.address();
      resolveServer({ server, origin: `http://127.0.0.1:${addr.port}` });
    });
  });
}

class CdpClient {
  constructor(wsUrl) {
    this.wsUrl = wsUrl;
    this.nextId = 1;
    this.pending = new Map();
    this.listeners = new Map();
    this.ws = null;
  }

  async connect() {
    await new Promise((resolveConn, rejectConn) => {
      const ws = new WebSocket(this.wsUrl);
      this.ws = ws;
      ws.addEventListener('open', () => resolveConn());
      ws.addEventListener('error', (err) => rejectConn(err));
      ws.addEventListener('message', (event) => {
        const msg = JSON.parse(String(event.data));
        if (msg.id != null) {
          const entry = this.pending.get(msg.id);
          if (!entry) return;
          this.pending.delete(msg.id);
          if (msg.error) entry.reject(new Error(`CDP ${entry.method} failed: ${msg.error.message}`));
          else entry.resolve(msg.result);
        } else if (msg.method) {
          const fns = this.listeners.get(msg.method);
          if (fns) {
            for (const fn of fns) fn(msg.params);
          }
        }
      });
    });
  }

  on(method, fn) {
    if (!this.listeners.has(method)) this.listeners.set(method, []);
    this.listeners.get(method).push(fn);
  }

  send(method, params = {}) {
    const id = this.nextId++;
    return new Promise((resolveCmd, rejectCmd) => {
      this.pending.set(id, { resolve: resolveCmd, reject: rejectCmd, method });
      this.ws.send(JSON.stringify({ id, method, params }));
    });
  }

  async eval(expression) {
    const res = await this.send('Runtime.evaluate', {
      expression,
      returnByValue: true,
      awaitPromise: true,
    });
    if (res.exceptionDetails) {
      throw new Error(`Page eval error: ${res.exceptionDetails.text || JSON.stringify(res.exceptionDetails)}`);
    }
    return res.result?.value;
  }

  close() {
    try {
      this.ws?.close();
    } catch {
      // ignore
    }
  }
}

async function launchChrome(chromeBin) {
  const userDataDir = join(tmpdir(), `qc-ui-smoke-${process.pid}-${Date.now()}`);
  mkdirSync(userDataDir, { recursive: true });

  const proc = spawn(
    chromeBin,
    [
      '--headless=new',
      '--disable-gpu',
      '--no-sandbox',
      '--disable-dev-shm-usage',
      '--disable-background-networking',
      '--disable-default-apps',
      '--disable-extensions',
      '--mute-audio',
      '--remote-debugging-port=0',
      `--user-data-dir=${userDataDir}`,
      'about:blank',
    ],
    { stdio: ['ignore', 'pipe', 'pipe'] },
  );

  const wsUrl = await new Promise((resolveWs, rejectWs) => {
    let stderrBuf = '';
    const timer = setTimeout(() => {
      rejectWs(new Error(`启动 Chrome 超时。stderr:\n${stderrBuf}`));
    }, 15000);

    const onData = (chunk) => {
      stderrBuf += chunk.toString('utf8');
      const match = stderrBuf.match(/DevTools listening on (ws:\/\/[^\s]+)/);
      if (match) {
        clearTimeout(timer);
        resolveWs(match[1]);
      }
    };
    proc.stderr.on('data', onData);
    proc.on('exit', (code) => {
      clearTimeout(timer);
      rejectWs(new Error(`Chrome 提前退出 (code=${code})。stderr:\n${stderrBuf}`));
    });
  });

  const baseHttp = wsUrl.replace(/^ws:\/\//, 'http://').replace(/\/devtools\/browser\/.*$/, '');
  const listRes = await fetch(`${baseHttp}/json/list`);
  const targets = await listRes.json();
  const pageTarget = targets.find((t) => t.type === 'page' && t.webSocketDebuggerUrl);
  if (!pageTarget) {
    proc.kill('SIGKILL');
    throw new Error('未能获取 Chrome 页面调试目标。');
  }

  return {
    wsUrl: pageTarget.webSocketDebuggerUrl,
    cleanup() {
      try {
        proc.kill('SIGKILL');
      } catch {
        // ignore
      }
      try {
        rmSync(userDataDir, { recursive: true, force: true });
      } catch {
        // ignore
      }
    },
  };
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function waitForSelector(cdp, selector, timeoutMs = 12000) {
  const start = Date.now();
  while (Date.now() - start < timeoutMs) {
    const ok = await cdp.eval(`Boolean(document.querySelector(${JSON.stringify(selector)}))`);
    if (ok) return;
    await sleep(120);
  }
  const snippet = await cdp.eval(`(document.body?.innerText || '').slice(0, 300)`);
  throw new Error(`等待选择器 "${selector}" 超时 (${timeoutMs}ms)。当前页面文本片段：${JSON.stringify(snippet)}`);
}

async function runLayoutAudit(cdp, routeLabel) {
  return cdp.eval(`(() => {
    const issues = [];
    const describeEl = (el) => {
      const tag = el.tagName.toLowerCase();
      const cls = typeof el.className === 'string' && el.className.trim()
        ? '.' + el.className.trim().split(/\\s+/).slice(0, 3).join('.')
        : '';
      return tag + cls;
    };
    const isVisible = (el) => {
      const st = getComputedStyle(el);
      if (st.display === 'none' || st.visibility === 'hidden' || Number(st.opacity) === 0) return false;
      const r = el.getBoundingClientRect();
      return r.width > 0.5 && r.height > 0.5;
    };

    // 1. 检测 React ErrorBoundary（通过类名或实际渲染的降级提示文案）
    const errBoundary = document.querySelector('.error-boundary, [data-error-boundary="true"]');
    const bodyText = document.body?.innerText || '';
    if (
      (errBoundary && isVisible(errBoundary)) ||
      bodyText.includes('当前模块渲染遇到意外异常') ||
      bodyText.includes('页面版本已更新，需要刷新')
    ) {
      issues.push('触发了 ErrorBoundary 降级页');
    }

    // 2. 整页横向溢出检查
    const docSw = document.documentElement.scrollWidth;
    const winW = window.innerWidth;
    if (docSw > winW + 2) {
      issues.push(\`整页横向溢出: scrollWidth=\${docSw} > innerWidth=\${winW}\`);
    }

    // 3. 固定高度图表容器内部溢出检查（scrollHeight > clientHeight）
    const chartShells = document.querySelectorAll(
      '.qc-chart-grid, .qc-chart-plot, .price-chart, .vpp-chart, .nexus-plot-box'
    );
    for (const el of chartShells) {
      if (!isVisible(el)) continue;
      if (el.scrollHeight > el.clientHeight + 2) {
        issues.push(\`图表容器垂直溢出 \${describeEl(el)}: scrollHeight=\${el.scrollHeight} > clientHeight=\${el.clientHeight}\`);
      }
      if (el.scrollWidth > el.clientWidth + 2) {
        issues.push(\`图表容器横向溢出 \${describeEl(el)}: scrollWidth=\${el.scrollWidth} > clientWidth=\${el.clientWidth}\`);
      }
    }

    // 3b. API 文档路径栏不允许被挤压出横向滚动条
    const epPaths = document.querySelectorAll('.oa-endpoint-path');
    for (const el of epPaths) {
      if (!isVisible(el)) continue;
      if (el.scrollWidth > el.clientWidth + 2) {
        issues.push(\`文档接口路径栏横向溢出 \${describeEl(el)}: scrollWidth=\${el.scrollWidth} > clientWidth=\${el.clientWidth}\`);
      }
    }

    // 4. 所有 100x100 SVG 必须在父容器内且高度合理（防 1:1 纵横比撑高爆炸）
    const svgs = document.querySelectorAll('svg[viewBox="0 0 100 100"]');
    for (const svg of svgs) {
      if (!isVisible(svg)) continue;
      const sr = svg.getBoundingClientRect();
      if (sr.height > 460) {
        issues.push(\`SVG 高度异常膨胀 (\${sr.height.toFixed(1)}px) in \${describeEl(svg.parentElement || svg)}\`);
      }
      const parent = svg.parentElement;
      if (parent && isVisible(parent)) {
        const pr = parent.getBoundingClientRect();
        if (sr.bottom > pr.bottom + 2 || sr.top < pr.top - 2 || sr.right > pr.right + 2 || sr.left < pr.left - 2) {
          issues.push(\`SVG 越出父容器 \${describeEl(parent)}: svg=[\${sr.top.toFixed(1)}..\${sr.bottom.toFixed(1)}] parent=[\${pr.top.toFixed(1)}..\${pr.bottom.toFixed(1)}]\`);
        }
      }
    }

    // 5. 卡片内部相邻块级兄弟元素重叠检测 + 卡片头部最小留白检测
    const cards = document.querySelectorAll(
      '.station-card, .price-card, .outlook-card, .vpp-card, .pf-chart-box, .gd-chart-card'
    );
    for (const card of cards) {
      if (!isVisible(card)) continue;
      const cardStyle = getComputedStyle(card);
      const isRowFlex = cardStyle.display.includes('flex') && !cardStyle.flexDirection.startsWith('column');
      const isGrid = cardStyle.display.includes('grid');
      if (isRowFlex || isGrid) continue;

      const children = Array.from(card.children).filter((child) => {
        if (!isVisible(child)) return false;
        const cs = getComputedStyle(child);
        return cs.position === 'static' || cs.position === 'relative';
      });
      for (let i = 0; i < children.length - 1; i++) {
        const a = children[i];
        const b = children[i + 1];
        const ra = a.getBoundingClientRect();
        const rb = b.getBoundingClientRect();
        const overlap = ra.bottom - rb.top;
        if (overlap > 1) {
          issues.push(\`卡片兄弟区块垂直重叠 (\${overlap.toFixed(1)}px) in \${describeEl(card)}: \${describeEl(a)} vs \${describeEl(b)}\`);
        }
        const isCardHeader =
          a.classList.contains('qc-card-head') ||
          a.classList.contains('station-card-head') ||
          a.classList.contains('outlook-card-head') ||
          a.classList.contains('price-card-toolbar') ||
          a.classList.contains('price-section-head') ||
          a.classList.contains('dart-toolbar');
        if (isCardHeader) {
          const gap = rb.top - ra.bottom;
          if (gap < 8) {
            issues.push(\`卡片头部与下方内容间距过窄 (\${gap.toFixed(1)}px < 8px) in \${describeEl(card)}: \${describeEl(a)} -> \${describeEl(b)}\`);
          }
        }
      }
    }

    return {
      route: ${JSON.stringify(routeLabel)},
      svgCount: svgs.length,
      cardCount: cards.length,
      issues,
    };
  })()`);
}

async function checkHoverStability(cdp, plotSelector, gridSelector) {
  const rect = await cdp.eval(`(() => {
    const el = document.querySelector(${JSON.stringify(plotSelector)});
    if (!el) return null;
    el.scrollIntoView({ block: 'center', behavior: 'instant' });
    const r = el.getBoundingClientRect();
    return { x: r.left + r.width / 2, y: r.top + r.height / 2 };
  })()`);
  if (!rect) return `未找到悬停目标 ${plotSelector}`;

  const beforeTop = await cdp.eval(`document.querySelector(${JSON.stringify(gridSelector)})?.getBoundingClientRect().top ?? null`);
  await cdp.send('Input.dispatchMouseEvent', { type: 'mouseMoved', x: rect.x, y: rect.y });
  await sleep(120);
  const afterTop = await cdp.eval(`document.querySelector(${JSON.stringify(gridSelector)})?.getBoundingClientRect().top ?? null`);
  if (beforeTop == null || afterTop == null) return `未找到图表网格 ${gridSelector}`;
  const dy = Math.abs(afterTop - beforeTop);
  if (dy > 1) return `悬停 ${plotSelector} 时图框垂直跳动 ${dy.toFixed(1)}px`;
  return null;
}

const ROUTES = [
  {
    name: 'station',
    hash: '#station',
    waitSelector: '.station-trading-card .qc-chart-plot svg',
    postCheck: async (cdp) => {
      const hoverErr = await checkHoverStability(cdp, '.station-trading-card .qc-chart-plot', '.station-trading-card .qc-chart-grid');
      if (hoverErr) return hoverErr;
      return cdp.eval(`(() => {
        const days = document.querySelector('.station-days-card');
        const power = document.querySelector('.station-power-card');
        if (!days || !power) return '单站页缺少近14天日期切换卡或功率曲线卡';
        if (days.getBoundingClientRect().bottom > power.getBoundingClientRect().top + 1) {
          return '近 14 天日期切换卡未位于功率曲线卡上方';
        }
        return null;
      })()`);
    },
  },
  {
    name: 'price-nexus',
    hash: '#price',
    waitSelector: '.nexus-plot-box svg',
  },
  {
    name: 'price-forecast',
    hash: '#price',
    waitSelector: '.price-mode-tabs button',
    beforeAudit: async (cdp) => {
      await cdp.eval(`(() => {
        const btn = Array.from(document.querySelectorAll('.price-mode-tabs button')).find((b) => b.textContent?.includes('日前预测与储能'));
        if (btn) btn.click();
      })()`);
      await waitForSelector(cdp, '.pf-chart-box .qc-chart-plot svg');
    },
  },
  {
    name: 'price-dart',
    hash: '#price',
    waitSelector: '.price-mode-tabs button',
    beforeAudit: async (cdp) => {
      await cdp.eval(`(() => {
        const btn = Array.from(document.querySelectorAll('.price-mode-tabs button')).find((b) => b.textContent?.includes('DART'));
        if (btn) btn.click();
      })()`);
      await waitForSelector(cdp, '.dart-bars-grid');
    },
  },
  {
    name: 'price-verification',
    hash: '#price',
    waitSelector: '.price-mode-tabs button',
    beforeAudit: async (cdp) => {
      await cdp.eval(`(() => {
        const btn = Array.from(document.querySelectorAll('.price-mode-tabs button')).find((b) => b.textContent?.includes('日前复盘'));
        if (btn) btn.click();
      })()`);
      await waitForSelector(cdp, '.gd-ver-table-wrap');
    },
    postCheck: async (cdp) =>
      cdp.eval(`(() => {
        if (document.querySelector('.gd-refresh-btn')) {
          return '日前复盘卡片仍包含冗余手动刷新按钮';
        }
        const wrap = document.querySelector('.gd-ver-table-wrap');
        const moreBtn = document.querySelector('.gd-ver-table-block .gd-basin-more-btn');
        if (!wrap || !moreBtn) return '日前复盘省级榜单缺少下方展开按钮';
        if (moreBtn.getBoundingClientRect().top < wrap.getBoundingClientRect().bottom - 1) {
          return '日前复盘展开按钮未位于滚动表格下方';
        }
        return null;
      })()`),
  },
  {
    name: 'outlook',
    hash: '#outlook',
    waitSelector: '.outlook-map-card',
    postCheck: async (cdp) =>
      cdp.eval(`(() => {
        if (document.querySelector('.outlook-dispatch-ribbon')) {
          return '概览页仍渲染了重复的 72h 联合出清入口条';
        }
        const scopeLabels = Array.from(document.querySelectorAll('.outlook-scope-btn')).map((b) => b.textContent?.trim() || '');
        if (scopeLabels.length !== 2 || scopeLabels.includes('仅分布式光伏')) {
          return \`概览页口径切换应仅保留全国全口径/仅集中式场站，实际为: \${scopeLabels.join(', ')}\`;
        }
        if (document.querySelector('.outlook-region-pills')) {
          return '右侧区域速览仍渲染平铺大区胶囊栏，未替换为下拉框';
        }
        if (!document.querySelector('.outlook-rail-head .qc-select-trigger')) {
          return '右侧区域速览缺少大区下拉选择器';
        }
        return null;
      })()`),
  },
  {
    name: 'outlook-dispatch',
    hash: '#outlook',
    waitSelector: '.outlook-module-tabs button',
    beforeAudit: async (cdp) => {
      await cdp.eval(`(() => {
        const btn = Array.from(document.querySelectorAll('.outlook-module-tabs button')).find((b) => b.textContent?.includes('消纳与调度'));
        if (btn) btn.click();
      })()`);
      await waitForSelector(cdp, '.gd-control-card');
    },
    postCheck: async (cdp) =>
      cdp.eval(`(() => {
        const labels = Array.from(document.querySelectorAll('.gd-control-actions button')).map((b) => b.textContent?.trim() || '');
        if (labels.includes('交易晨报') || labels.includes('刷新')) {
          return '消纳与调度控制栏仍包含已移除的交易晨报或手动刷新按钮';
        }
        if (document.querySelector('.gd-region-pills')) {
          return '消纳与调度仍渲染平铺区域胶囊栏，未替换为筛选下拉框';
        }
        if (!document.querySelector('.gd-region-trigger')) {
          return '消纳与调度缺少同步电网筛选下拉框';
        }
        const alertGrid = document.querySelector('.gd-alert-grid');
        const alertMore = document.querySelector('.gd-alerts-card .gd-basin-more-btn');
        if (!alertGrid || !alertMore) return '未来 72h 预警超过 6 条时缺少预警网格下方展开按钮';
        if (alertMore.getBoundingClientRect().top < alertGrid.getBoundingClientRect().bottom - 1) {
          return '未来 72h 预警展开按钮未位于预警网格下方';
        }
        return null;
      })()`),
  },
  {
    name: 'outlook-hydro',
    hash: '#outlook',
    waitSelector: '.outlook-module-tabs button',
    beforeAudit: async (cdp) => {
      await cdp.eval(`(() => {
        const btn = Array.from(document.querySelectorAll('.outlook-module-tabs button')).find((b) => b.textContent?.includes('水电与核电'));
        if (btn) btn.click();
      })()`);
      await waitForSelector(cdp, '.gd-basin-grid');
    },
    postCheck: async (cdp) =>
      cdp.eval(`(() => {
        const cards = document.querySelectorAll('.gd-hn-card');
        if (cards.length !== 1) return \`水电与核电应收拢为单卡切换视图，实际渲染 \${cards.length} 张卡片\`;
        const txt = document.body?.innerText || '';
        if (txt.includes('下钻电网') || txt.includes('高程分布') || txt.includes('高程带分布') || txt.includes('雨雪强迫')) {
          return '水电与核电仍残留已移除的下钻电网、高程分布或雨雪强迫文案';
        }
        const tabLabels = Array.from(document.querySelectorAll('.gd-dem-tabs button')).map((b) => b.textContent?.trim() || '');
        if (!tabLabels.some((t) => t.includes('72h 降水量')) || !tabLabels.some((t) => t.includes('水情预警'))) {
          return \`流域地图图层切换缺少 72h 降水量 或 水情预警: \${tabLabels.join(', ')}\`;
        }
        const grid = document.querySelector('.gd-basin-grid');
        const moreBtn = document.querySelector('.gd-basin-more-btn');
        if (!moreBtn) return '超过 9 个流域时缺少流域网格下方的展开按钮';
        if (moreBtn.getBoundingClientRect().top < grid.getBoundingClientRect().bottom - 1) {
          return '流域展开按钮未位于流域网格下方';
        }
        return null;
      })()`),
  },
  {
    name: 'outlook-nuclear',
    hash: '#outlook',
    waitSelector: '.outlook-module-tabs button',
    beforeAudit: async (cdp) => {
      await cdp.eval(`(() => {
        const btn = Array.from(document.querySelectorAll('.outlook-module-tabs button')).find((b) => b.textContent?.includes('水电与核电'));
        if (btn) btn.click();
      })()`);
      await waitForSelector(cdp, '.gd-hn-head-actions button');
      await cdp.eval(`(() => {
        const btn = Array.from(document.querySelectorAll('.gd-hn-head-actions button')).find((b) => b.textContent?.includes('沿海核电'));
        if (btn) btn.click();
      })()`);
      await waitForSelector(cdp, '.gd-nuc-grid');
    },
    postCheck: async (cdp) =>
      cdp.eval(`(() => {
        const cards = document.querySelectorAll('.gd-hn-card');
        if (cards.length !== 1) return \`沿海核电视图应在同一卡片内切换，实际渲染 \${cards.length} 张卡片\`;
        if (!document.querySelector('.gd-nuc-grid')) return '沿海核电省份网格未渲染';
        return null;
      })()`),
  },
  {
    name: 'outlook-distributed',
    hash: '#outlook',
    waitSelector: '.outlook-module-tabs button',
    beforeAudit: async (cdp) => {
      await cdp.eval(`(() => {
        const btn = Array.from(document.querySelectorAll('.outlook-module-tabs button')).find((b) => b.textContent?.includes('分布式光伏'));
        if (btn) btn.click();
      })()`);
      await waitForSelector(cdp, '.dpv-table tbody tr');
      await cdp.eval(`(() => {
        const row = document.querySelector('.dpv-table tbody tr');
        if (row) row.click();
      })()`);
      await waitForSelector(cdp, '.dpv-drill-panel .dpv-drill-actions .qc-select-trigger');
    },
    postCheck: async (cdp) =>
      cdp.eval(`(() => {
        if (document.querySelector('.dpv-region-tabs') || document.querySelector('.dpv-city-pills')) {
          return '分布式光伏仍存在平铺区域或地市胶囊栏';
        }
        const provWrap = document.querySelector('.dpv-card > .dpv-table-wrap');
        const expandBar = document.querySelector('.dpv-card > .dpv-expand-bar');
        const drillPanel = document.querySelector('.dpv-drill-panel');
        if (!provWrap || !expandBar || !drillPanel) {
          return '分布式光伏缺少省表、省表展开条或区县下钻面板';
        }
        if (expandBar.getBoundingClientRect().top < provWrap.getBoundingClientRect().bottom - 1) {
          return '分布式光伏省表展开条未位于省级表格下方';
        }
        if (expandBar.getBoundingClientRect().bottom > drillPanel.getBoundingClientRect().top + 1) {
          return '分布式光伏省表展开条被区县下钻面板推到了页面底部';
        }
        return null;
      })()`),
  },
  {
    name: 'vpp-rank',
    hash: '#vpp',
    waitSelector: '.vpp-page .price-card',
  },
  {
    name: 'vpp-tomorrow',
    hash: '#vpp',
    waitSelector: '.vpp-demo-bar-head .vpp-switch button',
    beforeAudit: async (cdp) => {
      await cdp.eval(`(() => {
        const btn = Array.from(document.querySelectorAll('.vpp-demo-bar-head .vpp-switch button')).find((b) => b.textContent?.includes('明日预测实战计划'));
        if (btn) btn.click();
      })()`);
      await waitForSelector(cdp, '.storage-param-grid.is-tomorrow');
      await waitForSelector(cdp, '.pf-chart-box .qc-chart-plot svg');
    },
    postCheck: async (cdp) =>
      cdp.eval(`(() => {
        const labels = Array.from(document.querySelectorAll('.vpp-demo-bar .vpp-demo-label')).map((el) => el.textContent?.trim() || '');
        if (labels.includes('统计窗口') || labels.includes('结算基准')) {
          return '明日预测模式仍显示对预测无效的统计窗口或结算基准控件';
        }
        const inputs = document.querySelectorAll('.storage-param-grid.is-tomorrow label');
        if (inputs.length !== 4) {
          return \`明日预测模式应仅保留 4 个有效储能参数输入框，实际为 \${inputs.length}\`;
        }
        return null;
      })()`),
  },
  {
    name: 'vpp-demo',
    hash: '#vpp',
    waitSelector: '.vpp-mode-tabs button',
    beforeAudit: async (cdp) => {
      await cdp.eval(`(() => {
        const btn = Array.from(document.querySelectorAll('.vpp-mode-tabs button')).find((b) => b.textContent?.includes('江苏'));
        if (btn) btn.click();
      })()`);
      await waitForSelector(cdp, '.vpp-chart svg');
      await waitForSelector(cdp, '.pf-vpp-live-card .qc-select-trigger');
    },
    postCheck: async (cdp) =>
      cdp.eval(`(() => {
        if (document.querySelector('.pf-vpp-live-card .vpp-switch')) {
          return 'VPP 实盘联动卡片仍使用平铺省份按钮，未替换为搜索下拉框';
        }
        if (!document.querySelector('.pf-vpp-live-card .qc-select-trigger')) {
          return 'VPP 实盘联动卡片缺少省份搜索下拉框';
        }
        return null;
      })()`),
  },
  {
    name: 'rules',
    hash: '#rules',
    waitSelector: '.rules-select-trigger',
  },
  {
    name: 'rules-docs-national',
    hash: '#rules?view=docs&doc=ndrc-136',
    waitSelector: '.rules-orig-paper',
  },
  {
    name: 'rules-docs-prov',
    hash: '#rules?view=docs&doc=prov-shandong',
    waitSelector: '.rules-ref-list',
  },
  {
    name: 'api-docs',
    hash: '#api-docs',
    waitSelector: '.oa-product-grid',
  },
  {
    name: 'api-docs-tiles',
    hash: '#api-docs?doc=tiles-xyz',
    waitSelector: '.oa-endpoint-bar',
  },
  {
    name: 'api-docs-grid',
    hash: '#api-docs?doc=grid-raw',
    waitSelector: '.oa-endpoint-bar',
  },
  {
    name: 'api-demo',
    hash: '#api-demo',
    waitSelector: '.oa-demo-viewport canvas',
  },
  {
    name: 'api-console',
    hash: '#api-console',
    waitSelector: '.oa-console-wrap',
  },
];

const VIEWPORTS = [
  { label: 'desktop', width: 1280, height: 800 },
  { label: 'tablet', width: 820, height: 900 },
];

async function main() {
  rmSync(ARTIFACT_DIR, { recursive: true, force: true });
  const chromeBin = findChromeBinary();
  const { server, origin } = await startStaticAndMockServer();
  const chrome = await launchChrome(chromeBin);
  const cdp = new CdpClient(chrome.wsUrl);

  const failures = [];
  const runtimeErrors = [];

  try {
    await cdp.connect();
    await cdp.send('Page.enable');
    await cdp.send('Runtime.enable');
    await cdp.send('Network.enable');
    // 拦截外部地图瓦片与第三方域名，确保离线 CI 极速且零网络抖动
    await cdp.send('Network.setBlockedURLs', {
      urls: ['*://server.arcgisonline.com/*', '*://fonts.googleapis.com/*', '*://fonts.gstatic.com/*'],
    });

    cdp.on('Runtime.exceptionThrown', (params) => {
      const desc = params?.exceptionDetails?.exception?.description || params?.exceptionDetails?.text || 'Unknown JS error';
      runtimeErrors.push(desc);
    });

    for (const vp of VIEWPORTS) {
      await cdp.send('Emulation.setDeviceMetricsOverride', {
        width: vp.width,
        height: vp.height,
        deviceScaleFactor: 1,
        mobile: false,
      });

      for (const route of ROUTES) {
        runtimeErrors.length = 0;
        const label = `${route.name}@${vp.label}(${vp.width}x${vp.height})`;
        const url = `${origin}/${route.hash}`;
        await cdp.send('Page.navigate', { url: 'about:blank' });
        await sleep(60);
        await cdp.send('Page.navigate', { url });
        await waitForSelector(cdp, route.waitSelector, 15000);
        if (route.beforeAudit) {
          await route.beforeAudit(cdp);
        }
        await sleep(220);

        const audit = await runLayoutAudit(cdp, label);
        const routeIssues = [...audit.issues];
        if (runtimeErrors.length > 0) {
          routeIssues.push(...runtimeErrors.map((e) => `未捕获 JS 异常: ${e}`));
        }
        if (route.postCheck && vp.label === 'desktop') {
          const postErr = await route.postCheck(cdp);
          if (postErr) routeIssues.push(postErr);
        }

        if (routeIssues.length > 0) {
          mkdirSync(ARTIFACT_DIR, { recursive: true });
          const shot = await cdp.send('Page.captureScreenshot', { format: 'png' });
          const shotPath = join(ARTIFACT_DIR, `${route.name}-${vp.label}.png`);
          writeFileSync(shotPath, Buffer.from(shot.data, 'base64'));
          failures.push({ label, issues: routeIssues, shotPath });
          console.error(`✗ ${label} (${routeIssues.length} 项异常)`);
          for (const msg of routeIssues) console.error(`    - ${msg}`);
        } else {
          console.log(`✓ ${label} (cards=${audit.cardCount}, svgs=${audit.svgCount})`);
        }
      }
    }
  } finally {
    cdp.close();
    chrome.cleanup();
    await new Promise((r) => server.close(r));
  }

  if (failures.length > 0) {
    console.error(`\nUI 布局冒烟巡检失败：共 ${failures.length} 个视图存在异常，失败截图已保存至 ${ARTIFACT_DIR}`);
    process.exit(1);
  }
  console.log(`\n全部 ${ROUTES.length * VIEWPORTS.length} 组路由×视口无头浏览器布局冒烟检查通过`);
}

main().catch((err) => {
  console.error('UI 冒烟检查执行失败:', err);
  process.exit(1);
});
