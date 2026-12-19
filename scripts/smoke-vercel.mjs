import assert from 'node:assert/strict'

const { DEPLOY_URL, PROTECTION_BYPASS } = process.env
assert.match(DEPLOY_URL, /^https:\/\/[a-z0-9-]+\.vercel\.app$/i)

async function probe(path, status, type, message) {
  const headers = {}
  if (PROTECTION_BYPASS) headers['x-vercel-protection-bypass'] = PROTECTION_BYPASS
  if (message) headers['content-type'] = 'application/json'
  const response = await fetch(DEPLOY_URL + path, {
    headers,
    method: message ? 'POST' : 'GET',
    body: message && JSON.stringify({ message }),
    redirect: 'error',
    signal: AbortSignal.timeout(30000),
  })
  assert.equal(response.status, status, `${path} returned HTTP ${response.status}`)
  assert.equal(response.headers.get('content-type')?.split(';')[0], type, path)
  return type === 'text/html' ? response.text() : response.json()
}

assert.match(await probe('/', 200, 'text/html'), /id=["']root["']/)
assert.equal((await probe('/health', 200, 'application/json')).status, 'healthy')
const models = await probe('/chat/models', 200, 'application/json')
assert.ok(Array.isArray(models) && models.length && models.every(model => model.id))
await probe('/chat', 401, 'application/json', 'smoke')
console.log('Staged Vercel smoke checks passed')
