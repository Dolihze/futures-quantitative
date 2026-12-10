// 打包 Python 后端（PyInstaller onedir）-> src-tauri/backend-dist/
// 打包定义见 packaging/python-backend.spec；中间产物放在 .build/ 下（已 gitignore），不污染项目根目录。
import { spawnSync } from 'node:child_process'
import { existsSync, rmSync, renameSync, mkdirSync, writeFileSync, readdirSync } from 'node:fs'
import { join, dirname } from 'node:path'
import { fileURLToPath } from 'node:url'
import { resolvePython } from './python-path.mjs'

const root = join(dirname(fileURLToPath(import.meta.url)), '..')
const spec = join(root, 'packaging', 'python-backend.spec')
const workDir = join(root, '.build', 'pyinstaller')
const distTmp = join(root, '.build', 'dist')
const out = join(root, 'src-tauri', 'backend-dist')

// 被 git 跟踪的占位文件：Tauri 编译期要求 resources 目录存在，全新克隆也要能通过检查。
// 清理输出目录时必须保留它——整目录删除再补写，会让它在整个构建期间（几分钟）在 git 里显示为已删除，
// 构建中途失败还会直接丢失，之后又被重新生成，提交记录里就会反复出现删除 / 新增 .gitkeep。
const KEEP = '.gitkeep'

// 只清空目录里的产物，保留 KEEP；目录不存在则创建
function cleanKeepingPlaceholder(dir) {
  mkdirSync(dir, { recursive: true })
  for (const name of readdirSync(dir)) {
    if (name === KEEP) continue
    rmSync(join(dir, name), { recursive: true, force: true })
  }
  // 极端情况（占位文件被误删）：补回，保证它始终在
  const keep = join(dir, KEEP)
  if (!existsSync(keep)) writeFileSync(keep, '')
}

for (const dir of [workDir, distTmp]) rmSync(dir, { recursive: true, force: true })
cleanKeepingPlaceholder(out)

const py = resolvePython(root)
console.log(`[backend:build] 使用 Python：${py.exe}（来源：${py.source}）`)

const r = spawnSync(
  py.exe,
  ['-m', 'PyInstaller', '--noconfirm', '--workpath', workDir, '--distpath', distTmp, spec],
  { cwd: root, stdio: 'inherit' }
)
if (r.error) {
  console.error(`[backend:build] 无法启动 Python：${py.exe}（${r.error.message}）`)
  process.exit(1)
}
if (r.status !== 0) {
  console.error(`[backend:build] PyInstaller 失败（退出码 ${r.status}）`)
  process.exit(r.status ?? 1)
}

// COLLECT 输出为 <distpath>/python-backend/，整体移到 src-tauri/backend-dist/
const built = join(distTmp, 'python-backend')
if (!existsSync(built)) {
  console.error(`[backend:build] 未找到输出目录：${built}`)
  process.exit(1)
}
// Windows 上刚生成的几千个文件会被杀毒软件（Defender 实时防护）、索引服务短暂占用，rename 目录时会偶发 EPERM / EBUSY，
// 过几百毫秒就好（已遇到两次，手动再移动一次都成功）。所以重试几次，而不是让整个构建在最后一步失败。
function renameWithRetry(from, to, attempts = 8, delayMs = 750) {
  for (let i = 1; ; i++) {
    try {
      renameSync(from, to)
      return
    } catch (e) {
      const transient = e && (e.code === 'EPERM' || e.code === 'EBUSY' || e.code === 'EACCES')
      if (!transient || i >= attempts) throw e
      console.warn(`[backend:build] 移动输出目录被占用（${e.code}），${delayMs}ms 后重试 ${i}/${attempts - 1}…`)
      Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, delayMs)   // 同步 sleep，不引入依赖
    }
  }
}
// out 目录（含被跟踪的 .gitkeep）始终保留，只把产物逐项移进去；顶层通常只有 exe 和 _internal 两项，
// 移动的是整个子目录，仍然是同盘 rename，速度不变
for (const name of readdirSync(built)) {
  if (name === KEEP) continue
  renameWithRetry(join(built, name), join(out, name))
}
rmSync(join(root, '.build'), { recursive: true, force: true })
console.log(`[backend:build] 完成：${out}`)
