import { execFileSync } from 'node:child_process';
import { mkdirSync, readdirSync, rmSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const root = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const testsDir = join(root, 'tests');
const tmpDir = join(root, '.test-tmp');
const esbuildBin = join(root, 'node_modules', '.bin', process.platform === 'win32' ? 'esbuild.cmd' : 'esbuild');

rmSync(tmpDir, { recursive: true, force: true });
mkdirSync(tmpDir, { recursive: true });

let passed = 0;
try {
  const entries = readdirSync(testsDir).sort();
  for (const name of entries) {
    const src = join(testsDir, name);
    if (name.endsWith('.test.ts')) {
      const out = join(tmpDir, name.replace(/\.ts$/, '.mjs'));
      execFileSync(esbuildBin, [src, '--bundle', '--platform=node', '--format=esm', `--outfile=${out}`], {
        cwd: root,
        stdio: 'inherit',
      });
      execFileSync(process.execPath, [out], { cwd: root, stdio: 'inherit' });
      passed += 1;
    } else if (name === 'workerCache.test.cjs') {
      const workerOut = join(tmpDir, 'wind.worker.cjs');
      execFileSync(
        esbuildBin,
        [join(root, 'src', 'wind.worker.ts'), '--bundle', '--platform=node', '--format=cjs', `--outfile=${workerOut}`],
        { cwd: root, stdio: 'inherit' },
      );
      execFileSync(process.execPath, [src, workerOut], { cwd: root, stdio: 'inherit' });
      passed += 1;
    }
  }
  console.log(`\n全部 ${passed} 个前端单元测试通过`);
} finally {
  rmSync(tmpDir, { recursive: true, force: true });
}
