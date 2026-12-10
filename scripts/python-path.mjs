// 统一选择构建 / 安装所用的 Python 解释器，避免依赖终端 PATH 的顺序（不同终端 PATH 不同会导致时好时坏）。
// 优先级：环境变量 PYTHON > 项目自己的虚拟环境（.venv / venv）> PATH 里的 python
import { existsSync } from 'node:fs'
import { join } from 'node:path'

export function resolvePython(root) {
  const fromEnv = process.env.PYTHON?.trim()
  if (fromEnv) return { exe: fromEnv, source: '环境变量 PYTHON' }

  const rel = process.platform === 'win32' ? ['Scripts', 'python.exe'] : ['bin', 'python']
  for (const dir of ['.venv', 'venv']) {
    const exe = join(root, dir, ...rel)
    if (existsSync(exe)) return { exe, source: `项目虚拟环境 ${dir}` }
  }

  return { exe: 'python', source: 'PATH 中的 python' }
}
