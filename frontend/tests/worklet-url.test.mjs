import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import { fileURLToPath, URL } from 'node:url'
import { loadConfigFromFile } from 'vite'

test('Vite fingerprints the deployed worklet bytes for returning browsers', async () => {
  const file = new URL('../vite.config.ts', import.meta.url)
  const loaded = await loadConfigFromFile({ command: 'build', mode: 'production' }, fileURLToPath(file))
  const worklet = readFileSync(new URL('../public/vylkor-audio.js', import.meta.url))
  const version = createHash('sha256').update(worklet).digest('hex').slice(0, 16)
  const url = JSON.parse(loaded.config.define.__VYLKOR_WORKLET_URL__)
  assert.equal(url, '/vylkor-audio.js?v=' + version)
})
