// Exercise the actual processor at physical speaker rates with uneven packet boundaries.
import assert from 'node:assert/strict'
import {test} from 'node:test'
import {URL} from 'node:url'
import {readFileSync} from 'node:fs'
import {runInNewContext} from 'node:vm'
const source = readFileSync(new URL('../public/vylkor-audio.js', import.meta.url), 'utf8')

function renderer(inputRate, rate = 48000) {
  const classes = {}, messages = []
  const realm = {
    ArrayBuffer, Int16Array, Float32Array, sampleRate: rate, currentFrame: 0, currentTime: 0,
    AudioWorkletProcessor: class { port = {postMessage: x => messages.push(x)} },
    registerProcessor: (name, implementation) => { classes[name] = implementation },
  }
  runInNewContext(source, realm)
  const processor = new classes['vylkor-pcm-playback']()
  function render() {
    const samples = new Float32Array(128)
    processor.process([], [[samples]])
    realm.currentFrame += 128
    realm.currentTime = realm.currentFrame / rate
    return samples
  }
  function push(ms, amplitude = 8192) {
    const pcm = new Int16Array(Math.round(inputRate * ms / 1000)).fill(amplitude)
    processor.port.onmessage({data: {pcm: pcm.buffer, rate: inputRate}})
  }
  return {processor, render, push, messages}
}
for (const rate of [24000, 16000]) {
  test('100ms startup reserve and immediate rendered mute at ' + rate + ' Hz', () => {
    const r = renderer(rate)
    r.push(19)
    r.push(28)
    assert.ok(r.render().every(x => x === 0))
    r.push(25)
    for (let n = 0; n < 35; n++) assert.ok(r.render().every(x => x === 0))
    r.push(32)
    assert.ok(r.render().every(x => x === .25))
    r.push(500)
    r.processor.port.onmessage({data: {flush: 73}})
    assert.ok(r.render().every(x => x === 0))
    assert.deepEqual(r.messages.map(x => x.flushed), [73])
    for (let n = 0; n < 55; n++) assert.ok(r.render().every(x => x === 0))
  })
}
test('a short standalone packet preserves the initial jitter reserve', () => {
  const r = renderer(24000, 44100)
  r.push(23)
  let first = -1, audible = 0
  for (let n = 0; n < 65; n++) {
    const block = r.render()
    if (block.some(x => x)) { if (first < 0) first = n * 128 / 44100; audible += block.filter(x => x).length }
  }
  assert.ok(first >= .14 && first < .144)
  assert.ok(Math.abs(audible / 44100 - .023) < .0001)
})

test('cutoff probe measures actual render silence only after the server interrupt', () => {
  let meter
  const messages = []
  const realm = {sampleRate: 48000, currentFrame: 0, currentTime: 0,
    AudioWorkletProcessor: class { port = {postMessage: x => messages.push(x)} },
    registerProcessor(name, Type) { if (name === 'vylkor-cutoff-meter') meter = new Type() }}
  runInNewContext(source, realm)
  const out = new Float32Array(128), tone = new Float32Array(128).fill(.25)
  meter.process([[tone]], [[out]])
  assert.ok(out.every(s => s === .25))
  assert.equal(messages.filter(m => m.cutoffMs !== undefined).length, 0)
  realm.currentTime = 128 / 48000
  realm.currentFrame = 128
  meter.port.onmessage({data: {onset: realm.currentTime, cut: realm.currentTime + .003}})
  realm.currentTime = .016
  realm.currentFrame = 768
  meter.process([[new Float32Array(128)]], [[out]])
  assert.ok(out.every(s => s === 0))
  assert.ok(Number.isFinite(messages.at(-1).cutoffMs))
})

test('gaps inside a generation report an underrun and raise priming; inter-turn silence never counts', () => {
  const r = renderer(24000)
  const control = data => r.processor.port.onmessage({data})
  control({start:true})
  r.push(100)
  for(let i=0;i<85;i++) r.render()
  assert.equal(r.messages.filter(m=>m.underrunMs).length,0)
  r.push(240)
  for(let i=0;i<8;i++) r.render()
  const event = r.messages.find(m=>m.underrunMs)
  assert.ok(event.underrunMs>10 && event.targetMs>=90 && event.targetMs<=900)
  control({end:true})
  for(let i=0;i<90;i++) r.render()
  control({start:true})
  r.push(90)
  assert.equal(r.messages.filter(m=>m.underrunMs).length,1)
})

test('the opening playout reserve absorbs a later 28ms packet delay', () => {
  const r = renderer(24000)
  r.processor.port.onmessage({data:{start:true}})
  r.push(100)
  for (let n = 0; n < 87; n++) {
    if (n === 48) r.push(110)
    if (n === 82) r.processor.port.onmessage({data:{end:true}})
    const block = r.render()
    if (n > 35 && n < 83) assert.ok(block.every(x => x > 0))
  }
  assert.equal(r.messages.filter(m => m.underrunMs !== undefined).length, 0)
})

test('an immediate end marker preserves the measured gap before a late final packet', () => {
  const r = renderer(24000)
  r.processor.port.onmessage({data:{start:true}})
  r.push(100)
  for (let n = 0; n < 86; n++) r.render()
  r.push(25)
  r.processor.port.onmessage({data:{end:true}})
  r.render()
  assert.ok(r.messages.some(m => m.underrunMs > 10))
})

test('learns the 779ms delivery burst, protects a repeat, and decays after stable audio', () => {
  const r = renderer(24000)
  const control = data => r.processor.port.onmessage({data})
  control({start:true})
  const arrivals = [0,160,320,1099,1099,1099,1099,1259,1419,1579,2358,2358,2358,2358]
  for (let t = 2518; t < 27700; t += 160) arrivals.push(t)
  let next = 0, learned = 0
  for (let frame = 0; frame * 128 / 48 < 27700; frame++) {
    const ms = frame * 128 / 48
    while (next < arrivals.length && arrivals[next] <= ms) {
      r.push(160)
      next++
    }
    r.render()
    if (ms >= 1101 && ms < 1105) learned = r.processor.recoveryReserveMs
  }
  const gaps = r.messages.filter(m => m.underrunMs !== undefined)
  assert.equal(gaps.length, 1, 'the first real underrun is retained; the repeated burst is absorbed')
  assert.ok(learned >= 680 && learned <= 900)
  assert.ok(gaps[0].underrunMs > 400)
  assert.equal(r.processor.recoveryReserveMs, 100)
  control({flush:1})
  assert.ok(r.render().every(x=>x===0))
})

test('only the terminal drain confirms when the last farewell sample has rendered', () => {
  const r = renderer(24000)
  const control = data => r.processor.port.onmessage({data})
  control({end: true})
  assert.equal(r.messages.at(-1).drainedAt, undefined)
  control({start: true})
  r.push(80)
  control({end: true, drain: true})
  assert.ok(r.messages.every(message => message.drainedAt === undefined))
  const output = []
  for (let n = 0; n < 32; n++) output.push(...r.render())
  assert.equal(output.filter(sample => sample > 0).length, 3840)
  assert.deepEqual(r.messages.filter(x => x.drainedAt !== undefined).map(x => x.drainedAt), [.08])
  control({end: true})
  assert.equal(r.messages.at(-1).drainedAt, undefined)
})
