/**
 * Desktop mascot supervisor.
 *
 * The mascot is a small transparent, always-on-top WPF window hosted by
 * Windows PowerShell (`pet/desktop_pet.ps1`). It reads `runtime/status.json`
 * directly, so the visual state follows the voice assistant with a short poll
 * delay. This module only starts/supervises the helper process.
 */

import { spawn as nodeSpawn } from 'node:child_process'
import fs from 'node:fs'
import path from 'node:path'

/**
 * Map the plugin status document to one of the mascot's visual states.
 * Kept in sync with `Get-VisualState` in `pet/desktop_pet.ps1`.
 * @param {Record<string, any> | null | undefined} status Parsed runtime/status.json.
 * @returns {'idle' | 'waiting' | 'working' | 'replying' | 'starting' | 'error' | 'paused'}
 */
export function mapStatusToPetVisual(status) {
  if (!status || typeof status !== 'object') return 'starting'
  switch (status.state) {
    case 'listening': return 'idle'
    case 'active': return 'waiting'
    case 'processing': return 'working'
    case 'speaking': return 'replying'
    case 'starting': return 'starting'
    case 'fatal': return 'error'
    case 'stopped': return 'paused'
    case 'muted': return 'paused'
    default: return status.processing === true ? 'working' : 'idle'
  }
}

/**
 * Build PowerShell argv for the mascot process.
 * @param {Record<string, any>} config Normalized config.
 * @param {object} paths Resolved paths.
 * @returns {string[]}
 */
export function buildPetArgs(config, { scriptPath, statusPath, positionFile, logFile, parentPid }) {
  const args = [
    '-NoProfile',
    '-ExecutionPolicy', 'Bypass',
    '-STA',
    '-WindowStyle', 'Hidden',
    '-File', scriptPath,
    '-StatusPath', statusPath,
    '-PositionFile', positionFile,
    '-LogFile', logFile,
    '-ParentPid', String(parentPid),
    '-Scale', String(config.petScale ?? 1),
  ]
  if (Number.isFinite(config.petX) && Number.isFinite(config.petY)) {
    args.push('-X', String(config.petX), '-Y', String(config.petY))
  }
  return args
}

/** Default Windows PowerShell 5.1 executable (present on every supported Windows install). */
export function defaultPowerShellPath() {
  const root = process.env.SystemRoot || process.env.windir
  if (root) return path.join(root, 'System32', 'WindowsPowerShell', 'v1.0', 'powershell.exe')
  return 'powershell.exe'
}

/**
 * Supervises the desktop-pet PowerShell process. It is deliberately small:
 * start, listen for pet lifecycle lines, and restart a bounded number of times
 * if the window process exits unexpectedly. `dispose()` closes the mascot.
 */
export class DesktopPet {
  /**
   * @param {object} options Options (mostly injectable for tests).
   * @param {Record<string, any>} options.config Normalized plugin config.
   * @param {{ info?: Function, warn?: Function, debug?: Function, error?: Function }} [options.logger] Logger.
   * @param {string} options.packageDir Bundle directory.
   * @param {string} [options.powershellPath] PowerShell executable.
   * @param {Function} [options.spawnImpl] Child-process spawner (tests).
   * @param {string} [options.platform] Platform override (tests).
   * @param {Function} [options.existsImpl] File existence checker (tests).
   * @param {number} [options.parentPid] Parent pid check in the WPF script.
   * @param {number} [options.restartDelayMs] Delay before restarting an exited pet.
   * @param {number} [options.maxRestarts] Maximum automatic restarts.
   */
  constructor({
    config,
    logger = {},
    packageDir,
    powershellPath = defaultPowerShellPath(),
    spawnImpl = nodeSpawn,
    platform = process.platform,
    existsImpl = fs.existsSync,
    parentPid = process.pid,
    restartDelayMs = 1200,
    maxRestarts = 5,
  } = {}) {
    this.config = config ?? {}
    this.logger = logger
    this.packageDir = packageDir
    this.powershellPath = powershellPath
    this.spawnImpl = spawnImpl
    this.platform = platform
    this.existsImpl = existsImpl
    this.parentPid = parentPid
    this.restartDelayMs = restartDelayMs
    this.maxRestarts = maxRestarts
    this.runtimeDir = this.config.runtimeDir || path.join(packageDir || process.cwd(), 'runtime')
    this.scriptPath = path.join(packageDir || process.cwd(), 'pet', 'desktop_pet.ps1')
    this.statusPath = path.join(this.runtimeDir, 'status.json')
    this.positionFile = path.join(this.runtimeDir, 'pet-position.json')
    this.logFile = path.join(this.runtimeDir, 'pet.log')
    this.child = null
    this.started = false
    this.disposed = false
    this.restarts = 0
    this.restartTimer = null
    this.ready = false
    this.lastVisual = null
  }

  /**
   * Start the mascot if enabled for this platform.
   * @returns {boolean} Whether a child process was spawned.
   */
  start() {
    if (this.started || this.disposed) return false
    this.started = true
    return this.#spawn()
  }

  #spawn() {
    if (this.disposed) return false
    if (this.config.desktopPet === false) {
      this.logger.info?.('[pet] desktopPet=false，不启动桌面小人')
      return false
    }
    if (this.platform !== 'win32') {
      this.logger.info?.(`[pet] 桌面小人目前仅支持 Windows（platform=${this.platform}），已跳过`)
      return false
    }
    if (!this.existsImpl(this.scriptPath)) {
      this.logger.warn?.(`[pet] 找不到桌面小人脚本: ${this.scriptPath}，跳过`)
      return false
    }
    let child
    try {
      const args = buildPetArgs(this.config, {
        scriptPath: this.scriptPath,
        statusPath: this.statusPath,
        positionFile: this.positionFile,
        logFile: this.logFile,
        parentPid: this.parentPid,
      })
      child = this.spawnImpl(this.powershellPath, args, {
        cwd: this.packageDir,
        env: { ...process.env },
        stdio: ['ignore', 'pipe', 'pipe'],
        windowsHide: true,
      })
    } catch (error) {
      this.logger.warn?.(`[pet] 启动桌面小人失败: ${error instanceof Error ? error.message : String(error)}`)
      return false
    }
    this.child = child
    this.ready = false
    this.logger.info?.(`[pet] 启动桌面小人 pid=${child?.pid ?? '(pending)'} status=${this.statusPath}`)

    let settled = false
    const finish = (code, signal, error) => {
      if (settled) return
      settled = true
      if (this.child !== child) return
      this.child = null
      this.ready = false
      if (error) this.logger.warn?.(`[pet] 桌面小人进程错误: ${error.message}`)
      if (this.disposed) return
      this.logger.warn?.(`[pet] 桌面小人意外退出（code=${code ?? '-'} signal=${signal ?? '-'}），准备重启`)
      this.#scheduleRestart()
    }

    let outBuffer = ''
    try {
      child?.stdout?.setEncoding?.('utf8')
      child?.stdout?.on?.('data', (chunk) => {
        outBuffer += String(chunk)
        let index
        while ((index = outBuffer.indexOf('\n')) >= 0) {
          const line = outBuffer.slice(0, index).trim()
          outBuffer = outBuffer.slice(index + 1)
          if (!line) continue
          try {
            const message = JSON.parse(line)
            if (message?.type !== 'pet') continue
            if (message.event === 'ready') {
              this.ready = true
              this.lastVisual = message.state ?? null
              this.logger.info?.(`[pet] 桌面小人已就绪 state=${message.state ?? '-'}`)
            } else if (message.event === 'state') {
              this.lastVisual = message.state ?? null
              this.logger.debug?.(`[pet] 视觉状态 -> ${message.state ?? '-'}`)
            }
          } catch {
            this.logger.debug?.(`[pet] ${line}`)
          }
        }
      })
      child?.stderr?.setEncoding?.('utf8')
      child?.stderr?.on?.('data', (chunk) => {
        const text = String(chunk).trim()
        if (text) this.logger.warn?.(`[pet] ${text.slice(0, 600)}`)
      })
      child?.once?.('error', (error) => finish(null, null, error))
      child?.once?.('exit', (code, signal) => finish(code, signal, null))
    } catch (error) {
      this.logger.warn?.(`[pet] 挂接桌面小人进程失败: ${error instanceof Error ? error.message : String(error)}`)
    }
    return true
  }

  #scheduleRestart() {
    if (this.disposed) return
    if (this.restarts >= this.maxRestarts) {
      this.logger.warn?.(`[pet] 桌面小人已连续退出 ${this.restarts} 次，停止自动重启`)
      return
    }
    this.restarts += 1
    if (this.restartTimer) clearTimeout(this.restartTimer)
    this.restartTimer = setTimeout(() => {
      this.restartTimer = null
      if (!this.disposed) this.#spawn()
    }, this.restartDelayMs)
    this.restartTimer.unref?.()
  }

  /**
   * Close the mascot window process. Idempotent and bounded.
   * @returns {Promise<void>}
   */
  dispose() {
    this.disposed = true
    if (this.restartTimer) {
      clearTimeout(this.restartTimer)
      this.restartTimer = null
    }
    const child = this.child
    if (!child) return Promise.resolve()
    return new Promise((resolve) => {
      let done = false
      const finish = () => {
        if (done) return
        done = true
        if (this.child === child) this.child = null
        this.ready = false
        resolve()
      }
      try { child.once?.('exit', finish) } catch { /* ignore */ }
      try {
        if (typeof child.kill === 'function') child.kill()
      } catch { /* ignore */ }
      const timer = setTimeout(finish, 2000)
      timer.unref?.()
    })
  }
}
