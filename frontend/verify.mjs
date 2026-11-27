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
  'src/api/agent.ts',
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
  'src/pages/AgentChat.tsx',
  'src/pages/AdminUsers.tsx',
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
for (const route of ['/login', 'dashboard', 'requests', 'requests/:id', 'agent', 'users']) {
  assert.ok(routerSrc.includes(route), `Route ${route} missing in AppRouter.tsx`)
}

console.log('All frontend self-check assertions passed.')
