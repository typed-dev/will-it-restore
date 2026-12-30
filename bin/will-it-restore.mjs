#!/usr/bin/env node
// Starts the Python script, which does all the work.
import { spawn, spawnSync } from 'node:child_process'
import { constants } from 'node:os'
import { fileURLToPath } from 'node:url'

const script = fileURLToPath(new URL('../skills/will-it-restore/scripts/will_it_restore.py', import.meta.url))
const check = 'import sys; sys.exit(sys.version_info < (3, 9))'
const python = ['python3', 'python'].find((name) => spawnSync(name, ['-c', check], { stdio: 'ignore' }).status === 0)

if (!python) {
  console.error('will-it-restore: UNTESTED\n  Python 3.9 or newer is required and was not found on PATH')
  process.exit(2)
}

// -B keeps Python from writing caches into the installed package.
const child = spawn(python, ['-B', script, ...process.argv.slice(2)], { stdio: 'inherit' })
// Ctrl+C reaches the child on its own; wait for it to remove its container.
process.on('SIGINT', () => {})
for (const signal of ['SIGTERM', 'SIGHUP']) process.on(signal, () => child.kill('SIGTERM'))
child.on('error', (error) => {
  console.error(`will-it-restore: UNTESTED\n  ${error.message}`)
  process.exit(2)
})
child.on('close', (code, signal) => process.exit(code ?? 128 + constants.signals[signal]))
