import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'

const root = path.resolve(import.meta.dirname)

const requiredFiles = [
  'package.json',
  'vite.config.ts',
  'tailwind.config.js',
  'src/types/index.ts',
  'src/store/authStore.ts',
  'src/api/client.ts',
  'src/api/auth.ts',
  'src/api/alerts.ts',
  'src/api/requests.ts',
  'src/api/suppliers.ts',
  'src/api/agent.ts',
  'src/api/ingest.ts',
  'src/api/system.ts',
  'src/components/Badge.tsx',
  'src/components/Modal.tsx',
  'src/components/Spinner.tsx',
  'src/components/ForecastChart.tsx',
  'src/components/RegisterModal.tsx',
  'src/components/Toast.tsx',
  'src/components/Navbar.tsx',
  'src/pages/Login.tsx',
  'src/pages/Register.tsx',
  'src/pages/Dashboard.tsx',
  'src/pages/Requests.tsx',
  'src/pages/RequestDetail.tsx',
  'src/pages/Suppliers.tsx',
  'src/pages/SupplierDetail.tsx',
  'src/pages/AgentChat.tsx',
  'src/pages/AdminUsers.tsx',
  'src/pages/StoreConnections.tsx',
  'src/router/AppRouter.tsx',
  'src/App.tsx',
  'src/main.tsx',
  'dist/index.html',
]

for (const rel of requiredFiles) {
  const full = path.join(root, rel)
  assert.ok(fs.existsSync(full), `Missing required file: ${rel}`)
}

const viteCfg = fs.readFileSync(path.join(root, 'vite.config.ts'), 'utf8')
assert.ok(viteCfg.includes("'/api'") && viteCfg.includes('http://localhost:8000'), 'Vite proxy /api -> localhost:8000 missing')

const authStoreSrc = fs.readFileSync(path.join(root, 'src/store/authStore.ts'), 'utf8')
assert.ok(authStoreSrc.includes('procurement_token'), 'authStore must persist procurement_token')

const routerSrc = fs.readFileSync(path.join(root, 'src/router/AppRouter.tsx'), 'utf8')
for (const route of ['/login', 'dashboard', 'requests', 'requests/:id', 'suppliers', 'suppliers/:id', 'agent', 'users', 'stores']) {
  assert.ok(routerSrc.includes(route), `Route ${route} missing in AppRouter.tsx`)
}

const formatSrc = fs.readFileSync(path.join(root, 'src/components/format.ts'), 'utf8')
for (const code of [
  'NO_ACTIVE_CONTRACT',
  'PRICE_ABOVE_CEILING',
  'ON_TIME_BELOW_COMMITMENT',
  'MOQ_MISMATCH',
  'LEAD_TIME_MISMATCH',
  'SKU_NOT_IN_PRICE_TABLE',
  'TERMS_UNCONFIRMED',
  'ON_TIME_NO_DATA',
  'DISCOUNT_TIER_APPLIED',
]) {
  assert.ok(formatSrc.includes(code), `Compliance code ${code} missing in format.ts`)
}

const runSlipSrc = fs.readFileSync(path.join(root, 'src/components/RunSlip.tsx'), 'utf8')
assert.ok(!runSlipSrc.includes('?? 5'), 'RunSlip.tsx must not default tool count to 5')

// Runtime self-check for ToolTimeline classification & lookup labels
const { build } = await import('esbuild')
const built = await build({
  entryPoints: [path.join(root, 'src/components/ToolTimeline.tsx')],
  bundle: true,
  write: false,
  format: 'esm',
  jsx: 'automatic',
  plugins: [
    {
      name: 'stub-ui',
      setup(b) {
        b.onResolve({ filter: /^(react|react\/jsx-runtime|lucide-react)$/ }, (args) => ({
          path: args.path,
          namespace: 'stub',
        }))
        b.onLoad({ filter: /.*/, namespace: 'stub' }, () => ({
          contents: 'export default {}; export const jsx = () => null, jsxs = () => null, AlertCircle = () => null, CheckCircle2 = () => null, Clock = () => null;',
        }))
      },
    },
  ],
})
const modUrl = `data:text/javascript;base64,${Buffer.from(built.outputFiles[0].text).toString('base64')}`
const { TOOL_STEPS, LOOKUP_TOOL_LABELS, getToolLabel, classifyToolCalls } = await import(modUrl)

assert.equal(TOOL_STEPS.length, 5, 'TOOL_STEPS must remain 5 PR-flow steps')
assert.equal(LOOKUP_TOOL_LABELS.search_contract_clauses, 'Tra cứu điều khoản hợp đồng')
assert.equal(LOOKUP_TOOL_LABELS.query_purchase_requests, 'Tra cứu phiếu đề xuất')
assert.equal(LOOKUP_TOOL_LABELS.get_purchase_request_audit, 'Lịch sử kiểm toán phiếu')
assert.equal(LOOKUP_TOOL_LABELS.get_supplier_compliance, 'Tuân thủ hợp đồng của NCC')
assert.equal(getToolLabel('unknown_tool_xyz'), 'unknown_tool_xyz', 'Unknown tools must keep tool_name')

const noneRes = classifyToolCalls([])
assert.equal(noneRes.kind, 'none')
assert.equal(noneRes.totalCalls, 0)

const lookupRes = classifyToolCalls([
  { seq: 1, tool_name: 'query_purchase_requests', duration_ms: 15 },
  { seq: 2, tool_name: 'query_purchase_requests', duration_ms: 20 },
  { seq: 3, tool_name: 'custom_mystery_tool', duration_ms: 5 },
])
assert.equal(lookupRes.kind, 'lookup')
assert.equal(lookupRes.lookupCalls.length, 3, 'Duplicate and unknown lookup calls must not be dropped')

const mixedRes = classifyToolCalls([
  { seq: 1, tool_name: 'get_stock_risk', duration_ms: 10 },
  { seq: 2, tool_name: 'search_contract_clauses', duration_ms: 30 },
])
assert.equal(mixedRes.kind, 'pr_flow')
assert.equal(mixedRes.prStepCount, 1)
assert.equal(mixedRes.lookupCalls.length, 1)

// Runtime self-check for 5B ingest helpers & VN time formatting
const ingestBuilt = await build({
  entryPoints: [path.join(root, 'src/api/ingest.ts')],
  bundle: true,
  write: false,
  format: 'esm',
  plugins: [
    {
      name: 'stub-client',
      setup(b) {
        b.onResolve({ filter: /^\.\/client$/ }, () => ({ path: 'client', namespace: 'stub' }))
        b.onLoad({ filter: /.*/, namespace: 'stub' }, () => ({
          contents: 'export default { get: async () => ({}), post: async () => ({}) };',
        }))
      },
    },
  ],
})
const ingestMod = await import(
  `data:text/javascript;base64,${Buffer.from(ingestBuilt.outputFiles[0].text).toString('base64')}`
)
assert.equal(
  ingestMod.isStoreIngestNotEnabled({ response: { status: 503, data: { code: 'STORE_INGEST_NOT_ENABLED' } } }),
  true
)
assert.equal(ingestMod.isStoreIngestNotEnabled({ response: { status: 403, data: {} } }), false)
assert.equal(ingestMod.sumStepTimingsMs({ refresh_before_ms: 60, forecast_ms: 5300 }), 5360)
assert.equal(ingestMod.sumStepTimingsMs(null), null)
assert.equal(
  ingestMod.resolveStoreDataDate({ last_data_date: null, lag_days: 2 }, '2016-05-24', '2016-05-22'),
  '2016-05-22'
)
assert.equal(
  ingestMod.resolveStoreDataDate({ last_data_date: '2016-05-23', lag_days: 1 }, '2016-05-24', '2016-05-22'),
  '2016-05-23'
)

const fmtBuilt = await build({
  entryPoints: [path.join(root, 'src/components/format.ts')],
  bundle: true,
  write: false,
  format: 'esm',
})
const fmtMod = await import(
  `data:text/javascript;base64,${Buffer.from(fmtBuilt.outputFiles[0].text).toString('base64')}`
)
assert.equal(fmtMod.fmtVnTime('2026-12-15T07:55:10+00:00'), '14:55 · 15/12/2026')
assert.equal(fmtMod.fmtVnShortTime('2026-12-15T07:55:10+00:00'), '14:55 15/12')
assert.equal(fmtMod.fmtVnTime(null), '—')

// Static checks: no new icons in StoreConnections, no localStorage for api_key
const scSrc = fs.readFileSync(path.join(root, 'src/pages/StoreConnections.tsx'), 'utf8')
assert.ok(!scSrc.includes('lucide-react'), 'StoreConnections.tsx must not add new icons')
assert.ok(!scSrc.includes('localStorage'), 'StoreConnections.tsx must never store keys in localStorage')

console.log('All frontend self-check assertions passed.')
