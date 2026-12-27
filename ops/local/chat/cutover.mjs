// Node 24+ with built-in WebSocket and type stripping for the pinned web client.
import assert from 'node:assert/strict'
import { spawn, execFileSync } from 'node:child_process'
import { once } from 'node:events'
import { createHmac } from 'node:crypto'
import { resolve } from 'node:path'
import { pathToFileURL } from 'node:url'
import { setTimeout as sleep } from 'node:timers/promises'

const [identity, gateway, academic, go, rust, web] = process.argv.slice(2)
const { applyChatEvent, mergeMessages, chatWebSocketUrl } = await import(pathToFileURL(resolve(web)))
const pg = process.env.KEL_FIXTURE_PG_PORT
assert.match(pg, /^\d+$/)
const secret = 'isolated-parity-fixture'
const credential = 'isolated-fixture'
const host = 'http://127.0.0.1:18000'
const chat = 'http://127.0.0.1:18083'
const root = '/api/v1/chat'
const inbox = root + '/conversations'
const user = '00000000-0000-4000-8000-000000000010'
const parent = '00000000-0000-4000-8000-000000000011'
const tenant = '00000000-0000-4000-8000-000000000001'
const member = '00000000-0000-4000-8000-000000000041'
const role = '00000000-0000-4000-8000-000000000020'
const running = new Set()

function sql(db, statement) {
  return execFileSync('psql', ['-X', '-qAt', '-v', 'ON_ERROR_STOP=1', '-h', '127.0.0.1',
    '-p', pg, '-U', 'postgres', '-d', db, '-c', statement], { encoding: 'utf8' }).trim()
}

function jwt(claims) {
  const encode = value => Buffer.from(JSON.stringify(value)).toString('base64url')
  const iat = Math.floor(Date.now() / 1000)
  const token = encode({ alg: 'HS256', typ: 'JWT' }) + '.' + encode({ ...claims, iat, exp: iat + 3600 })
  return token + '.' + createHmac('sha256', secret).update(token).digest('base64url')
}
const staff = jwt({ user_id: user, tenant_id: tenant, member_id: member, role_id: role })
const guardian = jwt({ user_id: parent, is_parent: true })

async function start(binary, name, port) {
  const env = {
    PATH: process.env.PATH, JWT_SECRET: secret, INTERNAL_SERVICE_CREDENTIAL: credential,
    PLATFORM_FACTOR_KEY: 'a'.repeat(64), DB_HOST: '127.0.0.1', DB_PORT: pg, DB_USER: 'postgres',
    DB_PASSWORD: process.env.PGPASSWORD || '', DB_NAME: name, DB_SSLMODE: 'disable',
    APP_URL: 'http://127.0.0.1:3000', IDENTITY_GRPC_HOST: '127.0.0.1:50051',
    IDENTITY_SERVICE_URL: 'http://127.0.0.1:18080', CHAT_SERVICE_URL: chat,
    ACADEMIC_SERVICE_URL: 'http://127.0.0.1:18081', BILLING_SERVICE_URL: 'http://127.0.0.1:18082',
    REDIS_HOST: '127.0.0.1', REDIS_PORT: '16379', PORT: String(port), GIN_MODE: 'release',
    SESSION_GENERATION_WORKER_ENABLED: 'false', SESSION_REMINDER_WORKER_ENABLED: 'false',
    PARENT_NOTIFICATION_WORKER_ENABLED: 'false', PRIVATE_REQUEST_CHAT_WORKER_ENABLED: 'false',
    RATE_LIMIT_PROTECTED_REQUESTS: '1000', SERVER_SHUTDOWN_TIMEOUT_SECONDS: '45',
  }
  const processHandle = spawn(resolve(binary), [], { env, stdio: ['ignore', 'ignore', 'ignore'] })
  running.add(processHandle)
  for (let i = 0; i < 100; i++) {
    assert.equal(processHandle.exitCode, null, name + ' exited during startup')
    try {
      const health = await fetch('http://127.0.0.1:' + port + '/health', { signal: AbortSignal.timeout(500) })
      if (health.ok) return processHandle
    } catch {}
    await sleep(50)
  }
  throw Error(name + ' listener unavailable')
}

async function stop(processHandle) {
  if (processHandle.exitCode === null) {
    const stopped = once(processHandle, 'exit', { signal: AbortSignal.timeout(15000) })
    processHandle.kill('SIGTERM')
    const [status] = await stopped
    assert.equal(status, 0)
  }
  running.delete(processHandle)
}

async function call(path, actor, body, expected = 200) {
  const internal = path.startsWith('/internal/')
  const response = await fetch((internal ? chat : host) + path, {
    method: body === undefined ? 'GET' : 'POST',
    headers: { 'Content-Type': 'application/json', ...(internal
      ? { 'X-Internal-Service-Credential': credential } : { Authorization: 'Bearer ' + actor }) },
    body: JSON.stringify(body), signal: AbortSignal.timeout(8000),
  })
  const payload = await response.json()
  assert.equal(response.status, expected, path.split('?')[0] + ' ' + payload.message)
  return payload.data
}

async function ticket(actor) {
  return (await call(root + '/ws-tickets', actor, {})).ticket
}
async function connect(actor) {
  const value = await ticket(actor)
  const ws = new WebSocket(chatWebSocketUrl('ws://127.0.0.1:18000', value))
  const events = []
  ws.onmessage = e => events.push(JSON.parse(e.data))
  await once(ws, 'open', { signal: AbortSignal.timeout(5000) })
  await call(root + '/ws?ticket=' + value, actor, undefined, 401)
  return { ws, events }
}
async function event(socket, kind) {
  for (let i = 0; i < 100; i++) {
    const row = socket.events.find(e => e.type === kind)
    if (row) return row
    await sleep(30)
  }
  throw Error('No ' + kind + ' frame')
}

async function switchOwner(owner, socket, next) {
  const stale = await ticket(staff)
  const closed = once(socket.ws, 'close', { signal: AbortSignal.timeout(15000) })
  await stop(owner)
  const [frame] = await closed
  assert.equal(frame.code, 1000)
  assert.equal(frame.reason, "shutdown")
  const replacement = await start(next, 'chat', 18083)
  await call(root + '/ws?ticket=' + stale, staff, undefined, 401)
  return replacement
}

async function run() {
  assert.equal(sql('chat', 'SELECT count(*) FROM conversations'), '0')
  await start(identity, 'identity', 18080)
  await start(academic, 'academic', 18081)
  await start(gateway, 'gateway', 18000)
  let owner = await start(go, 'chat', 18083)
  const room = await call(inbox, staff, { kind: 'staff' }, 201)
  const messages = inbox + '/' + room.id + '/messages'
  const read = inbox + '/' + room.id + '/read'
  const notification = { tenant_id: tenant, parent_user_id: parent, body: 'Fixture notification',
    idempotency_key: 'academic-notification/fixture' }
  const system = await call('/internal/notifications', null, notification, 201)
  const source = { event_id: '00000000-0000-4000-8000-000000000054',
    request_id: '00000000-0000-4000-8000-000000000053', tenant_id: tenant, parent_id: parent }
  const path = '/internal/private-request-events'
  const parentSocket = await connect(guardian)
  const privateMessage = await call(path, null, source, 201)
  const visible = await event(parentSocket, 'message.created')
  assert.equal(visible.message.id, privateMessage.id)
  assert.equal(visible.message.sender_user_id, parent)
  assert.equal(visible.message.sender_kind, 'parent')
  parentSocket.ws.close()
  const original = await connect(staff)
  const outgoing = { client_message_id: 'cutover-1', body: 'Before cutover' }
  // Discard the HTTP response. Only the frame and persisted history identify the message.
  const lost = await fetch(host + messages, { method: 'POST', headers: {
    Authorization: 'Bearer ' + staff, 'Content-Type': 'application/json' }, body: JSON.stringify(outgoing) })
  assert.equal(lost.status, 201)
  await lost.body.cancel()
  const first = await event(original, 'message.created')
  assert.equal(first.message.sender_user_id, user)
  assert.equal(first.message.client_message_id, outgoing.client_message_id)
  owner = await switchOwner(owner, original, rust)
  assert.equal((await call(messages, staff, outgoing, 201)).id, first.message.id)
  assert.equal((await call('/internal/notifications', null, notification)).id, system.id)
  assert.equal((await call(path, null, source)).id, privateMessage.id)
  const parentInbox = (await call(inbox, guardian)).filter(r => r.kind === 'notification')
  assert.equal(parentInbox[0].last_message.sender_user_id, null)
  assert.equal(parentInbox[0].last_message.sender_kind, 'system')
  assert.equal(parentInbox[0].unread_count, 1)
  const live = await connect(staff)
  const second = { client_message_id: 'cutover-2', body: 'After cutover' }
  const sent = await call(messages, staff, second, 201)
  const frame = await event(live, 'message.created')
  assert.equal(frame.message.id, sent.id)
  assert.equal(applyChatEvent([room], frame, user, null)[0].last_message.id, sent.id)
  await call(read, staff, {})
  const marker = await event(live, 'conversation.read')
  assert.equal(marker.user_id, user)
  assert.equal(marker.conversation_id, room.id)
  assert.ok(Date.parse(marker.read_at))
  owner = await switchOwner(owner, live, go)
  const back = await connect(staff)
  assert.equal((await call(messages, staff, second, 201)).id, sent.id)
  assert.equal((await call('/internal/notifications', null, notification)).id, system.id)
  assert.equal((await call(path, null, source)).id, privateMessage.id)
  assert.equal(sql('chat', "SELECT count(*) FROM messages WHERE source_event_id IS NOT NULL"), '1')
  const history = await call(messages, staff)
  assert.equal(mergeMessages([first.message, frame.message], history).length, 2)
  assert.equal((await call(messages + '?limit=1&before=' + sent.id, staff))[0].id, first.message.id)
  assert.equal((await call(inbox, staff))[0].unread_count, 0)
  assert.equal(sql('chat', 'SELECT count(*) FROM conversations'), '3')
  assert.equal(sql('chat', 'SELECT count(*) FROM messages'), '4')
  assert.equal(sql('chat', 'SELECT count(*) FROM conversation_reads'), '1')
  sql('identity', "UPDATE tenant_members SET is_active=false WHERE id='" + member + "'")
  await call(read, staff, {}, 404)
  back.ws.close()
  console.log('Go → Rust → Go: 3 rooms, 4 messages, 1 read marker, 0 duplicate rows')
}

try {
  await run()
} finally {
  for (const processHandle of [...running].reverse()) await stop(processHandle)
}
