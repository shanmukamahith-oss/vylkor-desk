#!/usr/bin/env node
/* Offline portal acceptance. Build frontend/dist, then run with Playwright and Chromium installed.
 * This fixture serves only ephemeral loopback HTTP; every WebSocket terminates in the test.
 */
'use strict'
const http = require('node:http')
const fs = require('node:fs')
const path = require('node:path')
const assert = require('node:assert/strict')
const {chromium} = require('playwright')

const dist = path.resolve(__dirname, '../frontend/dist')
assert(fs.existsSync(path.join(dist, 'index.html')), 'Build the frontend first')
const roles = ['customer','technician','supervisor','admin']
const fixture = {
  profile: {name: 'Local customer', phone: '+12025550104', address: {line1:'Unit A', street:'Test street',
    landmark:'', city:'Chennai', state:'Tamil Nadu', pincode:'600001'}, location:null},
  chat: [], updates: [], callbacks: [], sessions: 0, answers: 0, menu: [], reads: [], writes: [], closedSocket: false,
  staff: [{email:'technician@example.test',role:'technician'}],
  settings:{refundThreshold:5000, workingStart:'09:00',workingEnd:'18:00'},
  job:{reference:'VISIT-FIXTURE',ticketId:'VKT-FIXTURE',customerName:'Local customer',appliance:'AC',
    mapsUrl:'https://www.google.com/maps/search/?api=1&query=12%2C80',phone:'+12025550104',issue:'Local thermostat check',
    status:'Assigned', technicianEmail:'technician@example.test', completionOtp:'1234'},
  escalation:{ref:'ESC-FIXTURE',sessionId:'session-fixture',route:'Technical Specialist Priority Desk',priority:'urgent',reason:'TECHNICAL_SPECIALIST',status:'waiting',summary:'Thermostat check', updatedAt:'2026-01-01T01:00:00Z'},
  fallback: true, qa: [{kind:'booking',reference:'QA-FIXTURE'}],
}
const listeners = new Set()
const snapshot = () => ({id:'session-fixture',updatedAt:new Date().toISOString(),status:'active',transcript:fixture.chat,actions:[],accessToken:'fixture-token'})
const projections = (endpoint,role) => {
  if (endpoint === '/api/callbacks') return {items:fixture.callbacks.filter(c=>c.owner===role)}
  if (endpoint === '/api/me/jobs') return {items:[fixture.job]}
  if (endpoint === '/api/supervisor/inbox') return {items:[fixture.escalation]}
  if (endpoint.startsWith('/api/supervisor/escalations/')) return {item:fixture.escalation,session:snapshot(),updates:fixture.updates,canEmail:true}
  return snapshot()
}
function broadcast() {
  for (const {res,endpoint,role} of listeners) res.write('data: '+ JSON.stringify(projections(endpoint,role)) +'\n\n')
}
function serverHandler(req, res) {
  const url = new URL(req.url,'http://127.0.0.1'), p = url.pathname
  const role = /(?:^|;\s*)fixture-role=(\w+)/.exec(req.headers.cookie || '')?.[1] || 'anonymous'
  const json = (data,status=200) => {
    res.writeHead(status,{'content-type':'application/json','cache-control':'no-store'});res.end(JSON.stringify(data))
  }
  if (!p.startsWith('/api/')) {
    const file = path.join(dist, p.includes('.') ? p : 'index.html')
    if (!file.startsWith(dist+path.sep) || !fs.existsSync(file)) return json({},404)
    const ext = path.extname(file)
    res.setHeader('content-type',({'.html':'text/html','.js':'application/javascript','.css':'text/css','.svg':'image/svg+xml','.woff2':'font/woff2','.jpg':'image/jpeg'})[ext] || 'application/octet-stream')
    return fs.createReadStream(file).pipe(res)
  }
  if (p === '/api/phone') return json({hotline:'+12182709087',indiaHotline:null,urgentContactAvailable:true,indiaSipUri:null})
  if (p === '/api/me') return json({user:roles.includes(role) ? {uid:role,email:role+'@example.test',
    name:'Local '+role,role} : null, profile:roles.includes(role)?fixture.profile:null,csrfToken:'fixture-csrf',clientId:'offline',nonce:'test'})
  if (!roles.includes(role)) return json({detail:'Sign in'},401)
  fixture.reads.push([role,p])
  if (p.endsWith('/events')) {
    const sub = {res,role,endpoint:p.slice(0,-7)}
    res.writeHead(200, {'content-type':'text/event-stream','cache-control':'no-store'})
    res.write('data: '+ JSON.stringify(projections(sub.endpoint,role)) +'\n\n')
    listeners.add(sub);res.on('close',()=>listeners.delete(sub));return
  }
  if (req.method === 'GET') {
    if (['/api/callbacks','/api/me/jobs','/api/supervisor/inbox'].includes(p)) return json(projections(p,role))
    if (p === '/api/admin/callbacks') return json({items:fixture.callbacks})
    if (p === '/api/me/tickets') return json({tickets:[{ticketId:'VKT-FIXTURE',appliance:'AC',status:'open',staffUpdates:fixture.updates}],bookings:[],escalations:[]})
    if (p === '/api/admin/jobs' || p === '/api/technician/jobs') return json({items:[fixture.job]})
    if (p === '/api/admin/settings') return json({...fixture.settings,staff:fixture.staff,metrics:{calls:8,completed:6,knownOutcomes:4,fixed:3,firstContactFixPct:75,meanLatencyMs:630}})
    if (p === '/api/admin/qa') return json({items:fixture.qa})
    if (p === '/api/iot/devices') return json({devices:[]})
    if (p === '/api/connectors') return json({connectors:[{id:'zendesk',label:'Zendesk',status:fixture.fallback?'fallback':'verified',detail:fixture.fallback?'FIRESTORE NATIVE':'verified'}]})
    if (p.includes('/api/supervisor/escalations/')) return json(projections(p,role))
    if (p.startsWith('/api/supervisor/phone')) return json({items:[],nextCursor:null})
    if (p.startsWith('/api/sessions/')) return json(snapshot())
    return json({detail:'Unknown fixture read'},404)
  }
  if (req.headers['x-csrf-token'] !== 'fixture-csrf') return json({detail:'CSRF token missing'},403)
  let raw='';req.on('data',s=>{raw+=s})
  req.on('end',()=>{
    const body = JSON.parse(raw||'{}');fixture.writes.push([role,p,body])
    if (p === '/api/auth/logout') {
      res.setHeader('set-cookie','fixture-role=; Max-Age=0; Path=/; SameSite=Lax');return json({signedOut:true})
    }
    if (p === '/api/profile/reverse-geocode') return json({address:{},source:'Controlled geolocation fixture'})
    if (p === '/api/profile') {fixture.profile=body;return json(fixture.profile)}
    if (p === '/api/callbacks') {const c={...body,owner:role,id:'callback-fixture',status:'scheduled'};fixture.callbacks=[c];broadcast();return json(c)}
    const cb=fixture.callbacks[0]
    if (p.endsWith('/reschedule')) {cb.slot=body.slot;cb.status='scheduled';broadcast();return json(cb)}
    if (p.endsWith('/ring')) {cb.status='ringing';broadcast();return json(cb)}
    if (p.endsWith('/answer')) {cb.status='answered';fixture.answers++;broadcast();return json(snapshot())}
    if (p === '/api/sessions') {fixture.sessions++;return json(snapshot())}
    if (p === '/api/sessions/session-fixture/message') {
      fixture.chat.push({id:'chat-fixture',speaker:'caller',text:body.text,time:new Date().toISOString()})
      broadcast();return json(snapshot())
    }
    if (p.endsWith('/takeover')) {
      fixture.escalation.status='taken';broadcast();return json(projections(p,role))
    }
    if (p.startsWith('/api/supervisor/escalations/') && p.endsWith('/message')) {
      if(!body.requestId) return json({detail:'Missing idempotency key'},422)
      fixture.updates.push({ticketId:'VKT-FIXTURE',reference:'ESC-FIXTURE',team:role,status:'open',
        message:body.text,createdAt:new Date().toISOString(),emailStatus:'accepted'})
      broadcast();return json(projections(p,role))
    }
    if (p.endsWith('/status')) {
      if (body.status==='Resolved' && body.otp!==fixture.job.completionOtp) return json({detail:'Invalid completion code'},409)
      fixture.job.status=body.status;broadcast();return json(fixture.job)
    }
    if (p === '/api/admin/settings') {fixture.settings=body;return json(body)}
    if (p === '/api/admin/staff') {fixture.staff.push(body);return json(body)}
    if (p === '/api/admin/qa/cleanup') {fixture.qa=[];return json({removed:1})}
    return json({detail:'Unknown fixture mutation'},404)
  })
}
async function main() {
  const server=http.createServer(serverHandler)
  await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve))
  const origin='http://127.0.0.1:'+server.address().port
  const browser=await chromium.launch({executablePath:process.env.CHROMIUM_PATH||undefined,
    headless:true,args:['--use-fake-device-for-media-stream','--use-fake-ui-for-media-stream','--autoplay-policy=no-user-gesture-required']})
  const errors=[],external=[]
  const lifecycle = {sockets:[], auth:[], drained:0, stops:0}
  async function capture(page,name) {
    if (!process.env.PORTAL_SCREENSHOTS) return
    fs.mkdirSync(process.env.PORTAL_SCREENSHOTS,{recursive:true})
    await page.screenshot({path:path.join(process.env.PORTAL_SCREENSHOTS,name+'.png')})
  }
  async function open(role,initial='/',mobile=false,capability='normal') {
    const context=await browser.newContext({viewport:mobile?{width:390,height:844}:{width:1440,height:950},permissions:['microphone']})
    await context.addCookies([{name:'fixture-role',value:role,url:origin}])
    await context.addInitScript(mode=>{
      window.captureAttempts=0
      const acquire=navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices)
      navigator.mediaDevices.getUserMedia=(...args)=>{window.captureAttempts++;return acquire(...args)}
      const query=navigator.permissions.query.bind(navigator.permissions)
      navigator.permissions.query=descriptor=>descriptor.name==='microphone' && mode==='needs-permission'
        ? Promise.resolve({state:'prompt'}) : query(descriptor)
      if(mode==='no-autoplay') Object.defineProperty(AudioContext.prototype,'state',{get:()=> 'suspended'})
      if(mode==='background') Object.defineProperty(document,'visibilityState',{get:()=> 'hidden'})
    },capability)
    await context.addInitScript(()=>{
      window.google={accounts:{id:{initialize(){},disableAutoSelect(){},renderButton(node){
        const el=document.createElement('button');el.textContent='Sign in with Google';node.append(el)
      }}}}
    })
    await context.route('**/*',route=>{
      if (new URL(route.request().url()).origin!==origin) {external.push(route.request().url());return route.abort()}
      return route.continue()
    })
    await context.routeWebSocket('**/ws/**',ws=>{
      assert.equal(new URL(ws.url()).host,new URL(origin).host)
      assert.equal(new URL(ws.url()).pathname,'/ws/voice','only customers open voice sockets')
      if (capability === 'lifecycle') lifecycle.sockets.push(ws)
      ws.onMessage(raw=>{
        if(typeof raw!=='string')return
        const message=JSON.parse(raw)
        const respond=m=>ws.send(JSON.stringify(m))
        if (capability === 'lifecycle') {
          if (message.type === 'auth') lifecycle.auth.push(message)
          if (message.type === 'stop') lifecycle.stops++
          if (message.type === 'playback_drained') {
            lifecycle.drained++
            ws.close({code:1000,reason:'Farewell'})
          }
        }
        if(message.type==='auth') {fixture.customerSocket=ws;respond({type:'setup_complete'})}
        if(message.type==='audio_ready') respond({type:'ready',resumed:true})
        if(message.type==='menu_select') fixture.menu.push(message.option)
        if(message.type==='stop') fixture.closedSocket=true
      })
    })
    const page=await context.newPage()
    page.setDefaultTimeout(8000)
    page.on('pageerror',e=>errors.push(String(e)))
    await page.goto(origin+initial,{waitUntil:'domcontentloaded'})
    return {context,page}
  }
  const heading=(p,text)=>p.getByRole('heading',{name:text,exact:true})
  const button=(p,text)=>p.getByRole('button',{name:text,exact:true})
  async function nav(p,text) {
    const sidebar=p.getByRole('navigation',{name:'Account navigation'})
    const toggle=button(p,'Open account navigation')
    await sidebar.or(toggle).filter({visible:true}).first().waitFor()
    if (!await sidebar.isVisible()) await toggle.click()
    await sidebar.getByRole('button',{name:text,exact:true}).click()
  }
  async function eventually(predicate,label) {
    for(let i=0;i<100;i++){if(predicate()) return;await new Promise(r=>setTimeout(r,40))}
    assert.ok(predicate(),label)
  }
  try {
    const customer=await open('customer','/admin',true), p=customer.page
    await heading(p,'Service desk').waitFor()
    assert.equal(await heading(p,'Admin Control Center').count(),0)
    await nav(p,'My profile')
    await customer.context.grantPermissions(['geolocation','microphone'],{origin})
    await customer.context.setGeolocation({latitude:28.6139,longitude:77.2090})
    await button(p,'Detect my location').click()
    await p.getByRole('button',{name:'Remove location pin'}).waitFor()
    assert.equal(new URL(await p.locator('a[href*="maps/search"]').getAttribute('href')).searchParams.get('query'),'28.6139,77.209')
    await p.getByLabel('Country calling code').selectOption('+91')
    await p.getByRole('textbox',{name:'Mobile phone number'}).fill('8'.repeat(10))
    await button(p,'Save profile').click();await heading(p,'Service desk').waitFor()
    assert.equal(fixture.profile.phone,'+91'+'8'.repeat(10))
    assert.deepEqual(fixture.profile.location,{lat:28.6139,lng:77.209})
    await nav(p,'My profile')
    await p.getByLabel('Country calling code').selectOption('+1')
    await p.getByRole('textbox',{name:'Mobile phone number'}).fill('2025550104')
    await button(p,'Save profile').click();await heading(p,'Service desk').waitFor()
    assert.equal(fixture.profile.phone,'+12025550104')
    await nav(p,'Schedule a call')
    const future = new Date(Date.now()+86400000+330*60000).toISOString().slice(0,16)
    await p.getByLabel('Preferred date and time (IST)').fill(future)
    await p.getByLabel('Appliance',{exact:true}).selectOption('Refrigerators')
    await p.getByLabel('Preferred language').selectOption('Telugu')
    await p.getByLabel('Issue summary').fill('Thermostat fixture')
    await capture(p,'mobile-schedule')
    await button(p,'Schedule callback').click()
    await p.getByText('Callback scheduled for',{exact:false}).waitFor()
    assert.equal(fixture.callbacks[0].slot,future+':00+05:30')
    await nav(p,'My tickets & bookings')
    await button(p,'Reschedule').click()
    const later=new Date(Date.now()+2*86400000+330*60000).toISOString().slice(0,16)
    await p.getByLabel('Preferred date and time (IST)').fill(later);await button(p,'Save new time').click()
    await eventually(()=>fixture.callbacks[0].slot===later+':00+05:30','reschedule')
    await p.getByText('Show my completion OTP').click();await p.getByText('1234',{exact:true}).waitFor()
    const admin=await open('admin','/admin'), a=admin.page
    await heading(a,'Admin Control Center').waitFor();await a.getByText('75%',{exact:true}).waitFor()
    await capture(a,'desktop-admin')
    await a.getByLabel('Escalate refunds above (₹)').fill('5100');await button(a,'Save service policies').click()
    await eventually(()=>fixture.settings.refundThreshold===5100,'refund threshold')
    await a.getByLabel('Staff Google email').fill('other@example.test')
    await button(a,'Update role').click();await eventually(()=>fixture.staff.length===2,'staff update')
    await button(a,'Review cleanup').click();await button(a,'Confirm removal of matching QA records').click()
    await eventually(()=>!fixture.qa.length,'qa confirmation')
    await button(a,'Test Ring Now').click()
    await p.getByRole('dialog').getByRole('button',{name:'Answer',exact:true}).waitFor()
    await p.reload({waitUntil:'domcontentloaded'})
    await p.goto(origin+'/?callback=callback-fixture',{waitUntil:'domcontentloaded'})
    await p.getByRole('dialog').waitFor()
    assert.equal(fixture.answers,0,'passive email navigation must not start a session')
    await capture(p,'mobile-incoming')
    await button(p,'Answer').click()
    await p.getByText('Connected · Listening',{exact:true}).waitFor()
    assert.equal(fixture.answers,1);assert.equal(fixture.sessions,0)
    const labels=['Home Appliances Issue','Track Already Registered Complaint','Book a Technical Visit',
      'Smart Diagnosis & Soft Reset','Urgent technical specialist follow-up','Urgent supervisor follow-up','Repeat the Options Menu']
    for (const [index,label] of labels.entries()) {
      const choose=p.getByRole('button',{name:new RegExp(label+'$')})
      if(!await choose.isVisible()) await button(p,'Menu').click()
      assert.equal(await p.locator('.menu-choices button').count(),7)
      await choose.click()
      await eventually(()=>fixture.menu.at(-1)===String(index+1),'menu option '+(index+1))
    }
    assert.deepEqual(fixture.menu,['1','2','3','4','5','6','7'])
    await p.evaluate(()=>{localStorage.setItem('fixture-auth','cached');sessionStorage.setItem('fixture-token','cached')})
    await p.getByRole('banner').getByRole('button',{name:'Sign out'}).click()
    await heading(p,'Home appliance support.').waitFor()
    assert.equal(new URL(p.url()).pathname,'/');assert.equal(new URL(p.url()).search,'')
    await p.reload({waitUntil:'domcontentloaded'});await button(p,'Sign in with Google').waitFor()
    await capture(p,'mobile-home')
    assert.equal(await p.evaluate(()=>localStorage.length+sessionStorage.length),0)
    assert.ok(fixture.closedSocket,'voice socket was stopped on logout')
    const readyPath='/?callback=callback-fixture&answer=1'
    fixture.callbacks[0].status='ringing'
    for(const mode of ['needs-permission','no-autoplay','background']) {
      const fallback=await open('customer',readyPath,false,mode)
      await fallback.page.getByRole('dialog').waitFor()
      if(mode!=='background') await fallback.page.getByRole('dialog').getByText(/Choose Answer to enable/).waitFor()
      assert.equal(await fallback.page.evaluate(()=>window.captureAttempts),0,mode)
      assert.equal(fixture.answers,1,mode)
      await fallback.context.close()
    }
    const anonymous=await open('anonymous',readyPath)
    await heading(anonymous.page,'Home appliance support.').waitFor()
    assert.equal(fixture.answers,1);await anonymous.context.close()
    const capable=await open('customer',readyPath)
    await capable.page.bringToFront()
    await capable.page.getByText('Connected · Listening',{exact:true}).waitFor()
    assert.equal(fixture.answers,2,'ready-email link answers once on a capable browser')
    assert.equal(await capable.page.evaluate(()=>window.captureAttempts),1)
    assert.equal(new URL(capable.page.url()).search,'')
    await button(capable.page,'End call').click()
    await capable.context.close()
    const tech=await open('technician','/technician',true), t=tech.page
    await heading(t,'Technician portal').waitFor();assert.equal(await t.getByRole('link',{name:'Call customer',exact:true}).getAttribute('href'),'tel:+12025550104')
    assert.match(await t.getByRole('link',{name:'Navigate in Google Maps'}).getAttribute('href'),/^https:\/\/www.google.com\/maps/)
    for (const status of ['En Route','Arrived','Diagnosing']) {
      await button(t,'Mark '+status).click();await eventually(()=>fixture.job.status===status,status)
    }
    await t.getByLabel('Customer completion OTP').fill('4321')
    await button(t,'Resolve visit & issue invoice').click();await t.getByText('Invalid completion code').waitFor()
    await t.getByLabel('Parts cost (₹)').fill('400');await t.getByLabel('Service cost (₹)').fill('100')
    await t.getByLabel('Customer completion OTP').fill('1234');await button(t,'Resolve visit & issue invoice').click()
    await eventually(()=>fixture.job.status==='Resolved','OTP closure')
    await button(t,'Technical specialist queue').click();await button(t,'Review').click()
    await t.getByText('HIGH PRIORITY · URGENT',{exact:true}).first().waitFor()
    assert.equal(await button(t,'Join Live Voice Call').count(),0)
    await button(t,'Accept case').click()
    await t.getByLabel('Customer email message').fill('Local technician update')
    await button(t,'Email customer').click()
    await t.getByText('Local technician update',{exact:true}).waitFor()
    assert.ok(!fixture.reads.some(([who,endpoint])=>who==='technician' && (endpoint.startsWith('/api/admin') || endpoint==='/api/connectors')))
    assert.ok(!fixture.reads.some(([who,endpoint])=>who==='customer' && (endpoint.startsWith('/api/admin') || endpoint.startsWith('/api/supervisor'))))
    assert.equal(await t.evaluate(()=>document.documentElement.scrollWidth <= window.innerWidth),true,'mobile layout')
    const superview=await open('supervisor','/#inbox'), s=superview.page
    await s.getByText('FIRESTORE NATIVE',{exact:true}).first().waitFor()
    await s.getByRole('button',{name:/Technical Specialist.*ESC-FIXTURE/}).click()
    assert.equal(await button(s,'Join Live Voice Call').count(),0)
    await s.getByLabel('Customer email message').fill('Local supervisor update')
    await button(s,'Email customer').click()
    await s.getByText('Local supervisor update',{exact:true}).waitFor()
    const history=await open('customer')
    await nav(history.page,'My tickets & bookings')
    await history.page.getByText('Staff updates (2)',{exact:true}).click()
    for (const message of ['Local technician update','Local supervisor update']) {
      await history.page.getByText(message,{exact:true}).waitFor()
    }
    await history.context.close()
    const voiceTest = await open('customer','/',false,'lifecycle')
    const vp = voiceTest.page
    await button(vp,'Start call').click()
    await vp.getByText('Connected · Listening',{exact:true}).waitFor()
    assert.equal(lifecycle.auth[0].lifecycle,1)
    const first = lifecycle.sockets[0]
    first.send(JSON.stringify({type:'transport_rollover'}))
    first.close({code:1000,reason:'Renew transport'})
    await eventually(()=>lifecycle.auth.length===2,'planned transport renewal')
    await vp.waitForFunction(()=>performance.getEntriesByName('vylkor.ready').length===2)
    for(const key of ['clientId','sessionId','token']) assert.equal(lifecycle.auth[0][key],lifecycle.auth[1][key])
    const second = lifecycle.sockets[1]
    const control = (type, fields={}) => second.send(JSON.stringify({type,...fields}))
    control('audio_start',{source:'gemini-native',voice:'Kore'})
    second.send(Buffer.alloc(24000))
    control('clear',{source:'gemini-interrupted'})
    await vp.waitForFunction(()=>performance.getEntriesByName('vylkor.native-interrupt').length===1)
    control('audio_start',{source:'gemini-native',voice:'Kore'})
    second.send(Buffer.alloc(24000))
    control('audio_end')
    control('ended',{drain:true})
    await button(vp,'Start call').waitFor()
    assert.equal(lifecycle.drained,1);assert.equal(lifecycle.stops,0);assert.equal(lifecycle.sockets.length,2)
    const closure = await vp.evaluate(()=>{
      const at=name=>performance.getEntriesByName('vylkor.'+name).at(-1)
      return {drainMs:at('playback-drained').startTime-at('terminal-drain').startTime, code:at('socket-close').detail.code}
    })
    assert.ok(closure.drainMs>=400,'500 ms tail must play before acknowledgement: '+closure.drainMs)
    assert.equal(closure.code,1000)
    await voiceTest.context.close()
    assert.deepEqual(errors,[]);assert.deepEqual(external,[])
    console.log(JSON.stringify({result:'PASS',browser:browser.version(),origin:'loopback fixture',productionRequests:0,
      coverage:['customer-role navigation','US and India profile normalization','controlled browser GPS detection and map pin persistence','mobile width','IST scheduling','reschedule',
        'Firestore-event projection into ring dialog','email deep link, user-initiated answer, permission/autoplay/hidden/anonymous fallback and automatic ready-email answer','seven menu frames',
        'transport rollover with same call and client','server-triggered interruption and rendered farewell drain with 1000 close','active-call logout and anonymous refresh','ticket OTP display','four technician stages','OTP failure and cost closure',
        'restricted technician inbox','email-only staff replies and customer history','admin settings, staff, QA and ring','Zendesk failover badge']},null,2))
  } catch (e) {
    for(const ctx of browser.contexts()) for(const page of ctx.pages()) {
      console.error('Fixture page:',page.url(),await page.locator('h1,dialog[open] h2,[role="alert"]').allTextContents().catch(()=>[]))
    }
    throw e
  } finally {await browser.close();server.closeAllConnections();server.close()}
}
main().catch(err=>{console.error(err);process.exitCode=1})
