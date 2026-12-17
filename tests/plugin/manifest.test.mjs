import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'

const packageDir = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..')
const packageJson = JSON.parse(fs.readFileSync(path.join(packageDir, 'package.json'), 'utf8'))

test('package.json declares the Host-only bundle manifest required by DSH', () => {
  assert.equal(packageJson.name, '@local/dsh-dafeiyu-voice')
  assert.equal(packageJson.version, '0.4.1')
  assert.equal(packageJson.private, true)
  assert.equal(packageJson.license, 'MIT')
  assert.equal(packageJson.type, 'module')
  assert.equal(packageJson.exports['.'], './index.js')
  assert.equal(packageJson.exports['./locale/*.json'], './locale/*.json')
  assert.equal(packageJson.exports['./icon'], './icon.svg')
  assert.equal(packageJson.exports['./package.json'], './package.json')
  assert.equal(packageJson.engines.dsh, '^0.3.0-rc.2')
  assert.equal(packageJson.dsh.bundle.patch, './cordis.patch.yml')
  for (const entry of ['index.js', 'lib', 'helper', 'cordis.patch.yml', 'locale', 'pet', 'docs', 'icon.svg', 'README.md', 'LICENSE', 'tools', 'tests']) {
    assert.ok(packageJson.files.includes(entry), `files missing ${entry}`)
  }
  assert.equal(packageJson.files.includes('models'), false)
  assert.equal(packageJson.dependencies, undefined)
  assert.equal(packageJson.devDependencies, undefined)
  for (const script of ['preinstall', 'install', 'postinstall', 'prepare']) {
    assert.equal(packageJson.scripts?.[script], undefined, `unexpected install script ${script}`)
  }
  assert.ok(fs.existsSync(path.join(packageDir, 'cordis.patch.yml')))
  assert.ok(fs.existsSync(path.join(packageDir, 'index.js')))
})

test('cordis.patch.yml inserts exactly one Host row with an object config', () => {
  const patch = fs.readFileSync(path.join(packageDir, 'cordis.patch.yml'), 'utf8')
  assert.ok(patch.includes('- insert:'))
  assert.equal((patch.match(/- id: dafeiyu-voice\b/g) ?? []).length, 1)
  assert.ok(patch.includes("name: '@local/dsh-dafeiyu-voice'"))
  assert.ok(patch.includes('config: {}'))
  assert.equal(patch.includes('disabled: true'), false)
})

test('index.js exports apply and the required service injections', async () => {
  const entry = await import(pathToFileURL(path.join(packageDir, 'index.js')).href)
  assert.equal(typeof entry.apply, 'function')
  assert.ok(Array.isArray(entry.inject))
  for (const service of ['sessionController', 'agents', 'sessions', 'workspaceRegistry']) {
    assert.ok(entry.inject.includes(service), `inject missing ${service}`)
  }
  assert.equal(entry.default, undefined)
})

test('enabled:false returns before creating any helper or runtime files', async () => {
  const entry = await import(pathToFileURL(path.join(packageDir, 'index.js')).href)
  const logs = []
  const ctx = {
    logger: {
      debug: (...args) => logs.push(args),
      info: (...args) => logs.push(args),
      warn: (...args) => logs.push(args),
      error: (...args) => logs.push(args),
    },
    effect() { throw new Error('enabled:false must not register effects') },
    on() { throw new Error('enabled:false must not register listeners') },
    get() { throw new Error('enabled:false must not resolve services') },
  }
  entry.apply(ctx, { enabled: false })
  assert.ok(logs.length > 0)
  assert.ok(logs.flat().join(' ').includes('enabled=false'))
})
