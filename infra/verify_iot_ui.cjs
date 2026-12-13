#!/usr/bin/env node
// Offline browser acceptance of the production frontend. All APIs, identities and readings are test fixtures.
'use strict'
const fs = require('node:fs')
const http = require('node:http')
const path = require('node:path')
const {randomUUID} = require('node:crypto')
const assert = require('node:assert/strict')
const {chromium} = require('playwright')
const dir = path.resolve(__dirname,'../frontend/dist')
const sample = {voltage_v:231,power_watts:1480,coil_temp_c:9.4,fault_codes:[]}
async function main() {
  const server = http.createServer((req,res) => {
    const url = new URL(req.url,'http://localhost')
    const name = url.pathname.includes('.') ? url.pathname : '/index.html'
    const file = path.resolve(dir,'.' + name)
    if (!file.startsWith(dir + path.sep) || !fs.existsSync(file)) {res.writeHead(404);res.end();return}
    res.setHeader('Content-Type',({'.html':'text/html','.js':'application/javascript','.css':'text/css','.woff2':'font/woff2'})[path.extname(file)] || 'application/octet-stream')
    fs.createReadStream(file).pipe(res)
  })
  await new Promise(resolve => server.listen(0,'127.0.0.1',resolve))
  const base = 'http://127.0.0.1:' + server.address().port
  const browser = await chromium.launch({executablePath:process.env.CHROMIUM_PATH || undefined,headless:true})
  const errors = [], devices = [], records = [], commands = []
  const callStarts = [], keys = []
  const context = await browser.newContext({viewport:{width:1440,height:960}})
  const id = 'IOT-' + randomUUID().replaceAll('-','')
  const profile = {name:'Local operator',phone:'+12025550104',address:{line1:'Test site',street:'Example road',city:'Chennai',state:'Tamil Nadu',pincode:'600001'},location:null}
  await context.route('**/api/**',async route => {
    const r = route.request(), p = new URL(r.url()).pathname, method = r.method()
    const send = (obj,status=200) => route.fulfill({status,json:obj})
    if (p === '/api/me') return send({user:{uid:'qa',name:'Local operator',role:'customer',email:'tester@example.test'},profile,csrfToken:'local-test',nonce:'fixture',clientId:''})
    if (p === '/api/phone') return send({hotline:null})
    if (p === '/api/sessions' && method === 'POST') {callStarts.push(r.postDataJSON());return send({detail:'Offline voice fixture'},409)}
    if (p === '/api/iot/devices' && method === 'GET') return send({devices})
    if (!p.startsWith('/api/iot')) return send({items:[],tickets:[],bookings:[],escalations:[]})
    if (method !== 'GET') assert.equal(r.headers()['x-csrf-token'],'local-test')
    const data = r.postData() ? r.postDataJSON() : {}
    const device = devices[0]
    const newKey = () => {const value = randomUUID();keys.push(value);return value}
    if (p === '/api/iot/devices' && method === 'POST') {
      const device = {id, ...data, online:false,keyActive:true,activeAlert:null,readings:{},capabilities:data.capabilities || ['RUN_DIAGNOSTICS','SOFT_RESET'],lastSeenAt:null,lastPubsubAt:null,bootId:null}
      devices.push(device); return send({device,apiKey:newKey()})
    }
    if (p === '/api/iot/devices/' + id) {
      if (method === 'DELETE') {devices.length=0;return send({removed:true})}
      return send({device,readings:records,commands})
    }
    if (p.endsWith('/rotate-key')) {device.keyActive=true;return send({device,apiKey:newKey()})}
    if (p.endsWith('/revoke')) {device.keyActive=false;device.online=false;return send({device})}
    if (p === '/api/iot/telemetry' || p.endsWith('/ack')) {
      const ts = new Date().toISOString(); device.readings=data.readings;device.bootId=data.bootId;device.online=true;device.lastSeenAt=ts;device.lastPubsubAt=ts
      device.activeAlert = data.readings.fault_codes?.includes('E4') ? {severity:'HIGH_FAULT',diagnosis:'Compressor stall detected.'} : null
      records.unshift({id:randomUUID(),measuredAtMs:data.measuredAtMs,readings:data.readings})
      if (p.endsWith('/ack')) {commands[0].status='EXECUTED';commands[0].roundTripMs=301;return send({command:commands[0]})}
      return send({messageId:randomUUID(),deviceId:id,eventId:data.eventId})
    }
    if (p.endsWith('/commands') && method === 'POST') {commands.unshift({id:randomUUID(),...data,createdAt:new Date().toISOString(),status:'QUEUED'});return send({command:commands[0]})}
    if (p.endsWith('/commands/pending')) {const pending=commands.filter(c=>c.status==='QUEUED');for(const c of pending)c.status='DELIVERED';return send({commands:pending})}
    throw Error('Missing fixture: ' + p)
  })
  try {
    const page = await context.newPage()
    page.on('pageerror',e => errors.push(e.message))
    await page.goto(base+'/device-node')
    await page.getByRole('button',{name:'Pair a test probe'}).click()
    await page.getByLabel('Brand',{exact:true}).fill('LG')
    await page.getByLabel('Model',{exact:true}).fill('Twin QA')
    await page.getByLabel('Room name').fill('Test lab')
    await page.getByLabel('Android IR bridge').check()
    await page.getByLabel(/Enable compatible IR/).check()
    await page.getByRole('button',{name:'Pair device',exact:true}).click()
    await page.getByRole('heading',{name:'Save your device key'}).waitFor()
    assert.equal(await page.getByLabel('Device API key').inputValue(),keys[0])
    await page.getByRole('button',{name:'Done',exact:true}).click()
    assert.equal(await page.getByLabel('Device API key').count(),0)
    await page.getByRole('button',{name:/Send normal AC telemetry/}).click()
    await page.getByText('1480 W',{exact:true}).waitFor()
    await page.locator('.iot-snippets > summary').click()
    await page.getByRole('button',{name:'Android bridge',exact:true}).click()
    const java = await page.locator('.iot-snippets pre').innerText()
    assert(java.includes('ir.transmit(') && java.includes(id) && !java.includes(keys[0]))
    await page.getByRole('button',{name:'cURL',exact:true}).click()
    assert((await page.locator('pre').innerText()).includes('X-Vylkor-Device-Key'))
    await page.locator('.iot-snippets > summary').click()
    await page.locator('.iot-command-form select').selectOption('SOFT_RESET')
    await page.getByRole('button',{name:'Send command'}).click()
    await page.getByText('QUEUED',{exact:true}).waitFor()
    await page.getByRole('button',{name:/Acknowledge pending command/}).click()
    await page.getByText('301 ms round trip').waitFor()
    await page.getByRole('button',{name:/Inject compressor stall/}).click()
    await page.getByText('Compressor stall detected.',{exact:true}).waitFor()
    for(const width of [375,768,1440]) {
      await page.setViewportSize({width,height:900})
      assert(await page.evaluate(()=>document.documentElement.scrollWidth <= innerWidth),'horizontal overflow at '+width)
      if(process.env.PORTAL_SCREENSHOTS){fs.mkdirSync(process.env.PORTAL_SCREENSHOTS,{recursive:true});await page.screenshot({path:path.join(process.env.PORTAL_SCREENSHOTS,'iot-'+width+'.png'),fullPage:true})}
    }
    await page.getByRole('link',{name:/Talk to Vylkor about this alert/}).click()
    await page.getByRole('button',{name:/Talk to Vylkor about this alert/}).waitFor()
    assert.equal(callStarts.length,0,'Opening a fault link consumed a call')
    await page.goto(base+'/device-node');await page.getByText('Device access',{exact:true}).click()
    await page.getByRole('button',{name:'Rotate key',exact:true}).click()
    await page.getByRole('dialog').getByRole('button',{name:'Rotate key',exact:true}).click()
    await page.getByRole('heading',{name:'Save your device key'}).waitFor()
    assert.notEqual(await page.getByLabel('Device API key').inputValue(),keys[0])
    await page.getByRole('button',{name:'Done',exact:true}).click()
    await page.getByRole('button',{name:'Revoke key',exact:true}).click()
    await page.getByRole('dialog').getByRole('button',{name:'Revoke key',exact:true}).click()
    await page.getByText(/Key revoked/).waitFor()
    await page.getByRole('button',{name:'Remove device',exact:true}).click()
    await page.getByRole('dialog').getByRole('button',{name:'Remove device',exact:true}).click()
    await page.getByText('Pair your first appliance',{exact:true}).waitFor()
    assert(!devices.length);assert.deepEqual(errors,[])
    console.log('IoT frontend PASS: pairing, enrolled IR controls, measured packet, simulated fault, immutable credentials, snippets, queued/executed ACK, passive alert deep link, rotation/revocation/removal, responsive widths 375/768/1440; zero real requests or call starts.')
  } finally {await browser.close();await new Promise(resolve=>server.close(resolve))}
}
main().catch(e=>{console.error(e);process.exitCode=1})
