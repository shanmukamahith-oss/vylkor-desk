#!/usr/bin/env node
/* Run from the repo root with Playwright and its Chromium browser installed.
 * node infra/verify_acoustics.cjs ORIGIN STATE FIXTURE_DIR OUT_DIR [hinglish|tanglish]
 * One real Start call per language. Only use an authorized signed-in acceptance account.
 */
'use strict'
const fs = require('node:fs')
const path = require('node:path')
const assert = require('node:assert/strict')
const {chromium} = require('playwright')
const [base, stateFile, fixtureDir, outDir, selected] = process.argv.slice(2)
const origin = new URL(base).origin
const host = new URL(origin).hostname
assert(['localhost','127.0.0.1','vylkor-desk-491565698054.us-central1.run.app','vylkor-desk-491565698054.asia-south1.run.app'].includes(host))
assert(host === 'localhost' || host === '127.0.0.1' || new URL(origin).protocol === 'https:')
assert((fs.statSync(stateFile).mode & 0o077) === 0, 'Use a private (0600) signed-in state file')
const identity = JSON.parse(fs.readFileSync(stateFile))
assert(identity.cookies.some(c => c.name === '__Host-vylkor-session' && c.domain === host && c.secure && c.httpOnly))
const conditions = JSON.parse(fs.readFileSync(path.join(fixtureDir, 'conditions.json')))
const languages = selected ? [selected] : ['hinglish','tanglish']
assert(languages.every(l => l === 'hinglish' || l === 'tanglish'))
fs.mkdirSync(outDir, {recursive:true, mode:0o700})

async function setup(page, language) {
  const source = name => fs.readFileSync(path.join(fixtureDir, language+'-'+name+'.wav')).toString('base64')
  await page.evaluate(({ambient, mixed}) => {
    const q = window.acousticQA = {
      controls:[], callerPCM:0, ends:[], assistantStarts:0, measuredCutoffs:[], serverInterrupts:[], clientInterrupts:0, rendered:[], firstResponseOutput:null,
    }
    q.playout = []
    q.insideOpening = () => {
      const now = q.context.currentTime
      const first = q.playout.find(f=>f.generation===1)
      if (!first || now-first.at < .30) return false
      // Require already scheduled opening speech spanning the upcoming virtual mic
      // latency; a queued audio notification is insufficient.
      let active = 0, quiet = 0
      for (let dt=0; dt<=.6; dt+=.02) {
        const t=now+dt, f=q.playout.findLast(x=>x.generation===1 && x.at<=t && x.end>t)
        if (!f) return false
        const a=f.pcm.getChannelData(0), i=Math.floor((t-f.at)*24000)
        let energy=0
        for (let j=i; j<Math.min(i+120,a.length); j++) energy+=a[j]*a[j]
        if (energy/120>1e-5) {active++; quiet=0} else if (++quiet>4) return false
      }
      return active>=22
    }
    const resume = AudioContext.prototype.resume
    AudioContext.prototype.resume = function(...args) {
      q.context = this
      return resume.apply(this,args)
    }
    const WorkletNode = window.AudioWorkletNode
    window.AudioWorkletNode = class extends WorkletNode {
      constructor(context, name, ...args) {
        super(context, name, ...args)
        if (name === 'vylkor-pcm-playback') {
          const post = this.port.postMessage.bind(this.port)
          let until = 0
          this.port.postMessage = (event, ...rest) => {
            if (event.flush) until = context.currentTime
            if (event.pcm && event.rate === 24000) {
              const input = new Int16Array(event.pcm)
              const sample = context.createBuffer(1, input.length, event.rate)
              sample.getChannelData(0).set(Float32Array.from(input, x => x / 32768))
              const at = Math.max(until, context.currentTime)
              until = at + sample.duration
              q.playout.push({at, end: until, pcm: sample, generation: q.assistantStarts})
            }
            return post(event, ...rest)
          }
        }
        if (name === 'vylkor-cutoff-meter') {
          this.port.addEventListener('message', e => {
            if (Number.isFinite(e.data?.cutoffMs)) { q.measuredCutoffs.push(e.data.cutoffMs); q.silencedAt = e.data.quietAt }
          })
          this.port.start()
          const meter = context.createAnalyser()
          meter.fftSize = 256
          this.connect(meter)
          const bins = new Float32Array(meter.fftSize)
          const timer = setInterval(() => {
            if (context.state === 'closed') {clearInterval(timer); return}
            meter.getFloatTimeDomainData(bins)
            const peak = bins.reduce((v,x) => Math.max(v,Math.abs(x)),0)
            if (peak > .003) {
              if (q.speechEnd && q.replyStarted && context.currentTime > q.speechEnd && !q.firstResponseOutput) {
                q.firstResponseOutput = context.currentTime
              }
              q.rendered.push({t:context.currentTime, peak})
            }
          },4)
        }
      }
    }
    const send = WebSocket.prototype.send
    WebSocket.prototype.send = function(data) {
      if (typeof data === 'string') {
        const event = JSON.parse(data)
        if (event.type === 'auth' && this.url.endsWith('/ws/voice')) {
          q.sessionId = event.sessionId
          this.addEventListener('message', e => {
            if (typeof e.data !== 'string') return
            const m = JSON.parse(e.data)
            q.controls.push({type:m.type, voice:m.voice, source:m.source, ms:m.ms, name:m.name, turn:m.turn, t:q.context.currentTime})
            if (m.type === 'clear' && m.source === 'gemini-interrupted') q.serverInterrupts.push(q.context.currentTime)
            if (m.type === 'audio_start') {
              q.assistantStarts++
              if (q.speechEnd && q.context.currentTime >= q.speechEnd) q.replyStarted = true
            }
            if ((m.type === 'audio_start' || m.type === 'audio_end') && m.text) q.ends.push(m.text)
          })
        }
        if (event.type === 'interrupt') q.clientInterrupts++
      } else if (data.byteLength === 640) q.callerPCM++
      return send.call(this,data)
    }
    Object.defineProperty(MediaDevices.prototype,'getUserMedia', {configurable:true,value:async () => {
      const ac = q.context, destination = ac.createMediaStreamDestination()
      const decode = src => ac.decodeAudioData(Uint8Array.from(atob(src), c=>c.charCodeAt(0)).buffer)
      const noise = await decode(ambient), utterance = await decode(mixed)
      const bg = ac.createBufferSource()
      bg.buffer = noise
      bg.loop = true
      bg.connect(destination)
      bg.start()
      q.say = (startSec,endSec) => {
        const at = ac.currentTime+.05
        bg.stop(at)
        const wav = ac.createBufferSource()
        wav.buffer = utterance
        wav.connect(destination)
        wav.start(at)
        const tail = ac.createBufferSource()
        tail.buffer = noise
        tail.loop = true
        tail.connect(destination)
        tail.start(at+utterance.duration)
        q.speechStart = at+startSec
        q.speechEnd = at+endSec
      }
      return destination.stream
    }})
  }, {ambient:source('ambient'), mixed:source('mix')})
}

async function trial(browser, language) {
  const ctx=await browser.newContext({storageState:stateFile})
  const page=await ctx.newPage()
  const report = {origin, language, condition:conditions[language], measuredAt:new Date().toISOString()}
  const outfile = path.join(outDir,language+'.json')
  fs.writeFileSync(outfile, JSON.stringify(report),{flag:'wx',mode:0o600})
  try {
    await page.goto(origin)
    const start = page.getByRole('button',{name:'Start call', exact:true})
    await start.waitFor()
    await page.getByRole('combobox',{name:'Call language'}).selectOption(({hinglish:'HINDI',tanglish:'TAMIL'})[language])
    await setup(page,language)
    await page.bringToFront()
    await start.click()
    // Verify a real recently rendered opening and interrupt DURING its actual playout.
    await page.waitForFunction(() => {
      const q=window.acousticQA
      return q.assistantStarts>=1 && q.insideOpening() &&
        q.rendered.length && q.context.currentTime - q.rendered.at(-1).t < .035
    },undefined,{timeout:45000})
    await page.evaluate(c => {
      const q=window.acousticQA
      if (q.serverInterrupts.length || q.clientInterrupts) throw new Error('False interruption from the ambient track before speech')
      if (q.context.currentTime - q.rendered.at(-1).t > .09) throw new Error('No active assistant audio at interruption')
      q.openingProof = q.insideOpening()
      if (!q.openingProof) throw new Error('Sustained opening speech ended before injection')
      q.say(c.speechOnsetSec,c.speechEndSec)
    },conditions[language])
    await page.waitForFunction(() => {
      const q=window.acousticQA
      const lines=[...document.querySelectorAll('.conversation .utterance')];const i=lines.findLastIndex(l=>l.classList.contains('caller'))
      return q.measuredCutoffs.length && q.firstResponseOutput && i>=0 && lines.slice(i+1).some(l=>l.classList.contains('agent'))
    },undefined,{timeout:40000})
  } catch (e) {report.failure=String(e.message).split('\n')[0]}
  finally {
    Object.assign(report, await page.evaluate(() => {
      const q=window.acousticQA
      const texts=[...document.querySelectorAll('.conversation .utterance')].map(e=>({speaker:e.classList.contains('caller')?'caller':'agent',text:e.querySelector('p')?.textContent||''}))
      const i=texts.findLastIndex(l=>l.speaker==='caller')
      const release=q?.controls.find(e=>e.type==='audio_start' && e.t>=q.speechEnd)
      const firstAudio=q?.controls.find(e=>e.type==='model_audio_latency' && e.turn>0 && e.t>=q.speechEnd)
      return {sustainedOpeningVerified:!!q?.openingProof, sessionId:q?.sessionId, voice:q?.controls.find(e=>e.type==='ready')?.voice,
        caller:texts[i]?.text, reply:i>=0?texts.slice(i+1).find(l=>l.speaker==='agent')?.text:null,
        fixtureOnsetToCutoffMs:Number.isFinite(q?.silencedAt) ? Math.round((q.silencedAt-q.speechStart)*1000) : null,
        applicationCutoffMs:q?.measuredCutoffs, interruptions:q?.serverInterrupts.length || 0, clientInterrupts:q?.clientInterrupts,
        fixtureOnsetToGeminiClearMs:q?.serverInterrupts.length ? Math.round((q.serverInterrupts[0]-q.speechStart)*1000) : null, micFrames:q?.callerPCM,
        modelFirstAudioMs:firstAudio?.ms??null,
        fixtureEndToModelNoticeMs:firstAudio ? Math.round((firstAudio.t-q.speechEnd)*1000) : null,
        firstRenderedReplyMs:q?.firstResponseOutput?Math.round((q.firstResponseOutput-q.speechEnd)*1000):null,
        replyNative:release?.source==='gemini-native' && release?.voice==='Kore',
        tools:q?.controls.filter(e=>e.type==='tool_started').map(e=>e.name), controls:q?.controls.map(e=>e.type),
        audibleBeforeInterruption:!!q?.rendered.some(e=>e.t<q.speechStart&&q.speechStart-e.t<.1)}
    }).catch(()=>({})))
    const end=page.getByRole('button',{name:'End call',exact:true})
    if(await end.count()) await end.click().catch(()=>{})
    await ctx.close()
  }
  const heard=(report.caller||'').normalize('NFC')
  const said=(report.reply||'').normalize('NFC')
  const asset=/(ए.?सी|ஏ.?சி|ஏர்|air.condition|\bAC\b|a\.c\.)/iu
  const timeRequest=/(कल|நாளை|nalai|naal|tomorrow|\bkal\b)/iu
  const atTen=/(१०|10|दस|பத்து|paththu|pattu|\bten\b|\bdas\b)/iu
  const fault=/(cool|कूल|ठंड|கூல|குளி|கூள)/iu
  const repairResponse=/(पावर|लाई?ट|एरर|डिस्प्ले|कोड|கோட|லைட்|டிஸ்ப|பவர்|கூல்|குளி|power|mode|airflow|filter|display|error|light)/iu
  const localLanguage=language==='hinglish'?/[\u0900-\u097f]|\b(hai|kya|raha|aap)\b/iu:/[\u0b80-\u0bff]|\b(irukka|enna|kaatru|unga)\b/iu
  report.intent = {appliance:asset.test(heard),cooling:fault.test(heard),tomorrow:timeRequest.test(heard),ten:atTen.test(heard),repairReply:repairResponse.test(said),languageMatched:localLanguage.test(said)}
  report.passed=!report.failure && report.voice==='Kore' && report.replyNative && report.sustainedOpeningVerified && report.audibleBeforeInterruption &&
    report.interruptions===1 && report.clientInterrupts===0 && report.fixtureOnsetToGeminiClearMs>=0 && report.applicationCutoffMs.length===1 && Number.isFinite(report.fixtureOnsetToCutoffMs) &&
    report.firstRenderedReplyMs>0 && Number.isFinite(report.modelFirstAudioMs) && report.modelFirstAudioMs>=0 && Object.values(report.intent).every(Boolean) &&
    (report.tools||[]).every(t=>['diagnose_or_reset_appliance','search_sop','get_ticket_status','book_service_visit'].includes(t))
  fs.writeFileSync(outfile,JSON.stringify(report,null,2)+'\n',{mode:0o600})
  console.log(JSON.stringify({language,passed:report.passed,cutoff:report.applicationCutoffMs,intent:report.intent,firstAudio:report.modelFirstAudioMs,failure:report.failure}))
  return report.passed
}

;(async()=>{
  const browser=await chromium.launch({channel:process.env.VYLKOR_BROWSER_CHANNEL || 'chrome',
    args:['--disable-background-timer-throttling','--disable-renderer-backgrounding','--disable-backgrounding-occluded-windows']})
  try {
    for (const lang of languages) if(!await trial(browser,lang)) process.exitCode=1
  } finally {await browser.close()}
})().catch(e=>{console.error(e.message);process.exitCode=1})
